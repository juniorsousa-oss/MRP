-- Retirar um item previamente separado, antes da entrega física, sem apagar o histórico.
create function public.mrp_avulsa_retirar_item_separado_seguro(
  p_pedido_id uuid, p_actor uuid, p_itens bigint[], p_motivo text, p_total_separados integer
) returns jsonb language plpgsql security invoker set search_path='' as $$
declare
  v_pedido public.mrp_avulsas_pedidos%rowtype;
  v_motivo text:=btrim(coalesce(p_motivo,''));
  v_contagem integer:=coalesce(cardinality(p_itens),0);
  v_total integer;
  v_validos integer;
  v_estado text;
  v_agora timestamptz:=now();
begin
  if not exists(select 1 from public.user_roles where user_id=p_actor and role='OPERADOR') then
    raise exception 'OPERADOR_OBRIGATORIO'; end if;
  if v_contagem not between 1 and 500 then raise exception 'SELECIONE_OS_ITENS_A_RETIRAR'; end if;
  if length(v_motivo) not between 5 and 1000 then raise exception 'MOTIVO_RECUSA_OBRIGATORIO_5_A_1000_CARACTERES'; end if;
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('mrp_avulsas:reservas'));
  select * into v_pedido from public.mrp_avulsas_pedidos where id=p_pedido_id for update;
  if not found or v_pedido.estado<>'SEPARADA' or v_pedido.entregue_em is not null then
    raise exception 'RETIRADA_PERMITIDA_APENAS_ANTES_DA_ENTREGA'; end if;
  select count(*),count(*) filter(where id=any(p_itens)) into v_total,v_validos
    from public.mrp_solicitacoes_avulsas where pedido_id=p_pedido_id and status='ATENDIDA';
  if p_total_separados is distinct from v_total then raise exception 'LISTA_DESATUALIZADA_RECARREGUE_A_SOLICITACAO'; end if;
  if v_validos<>v_contagem then raise exception 'ITEM_NAO_SEPARADO_OU_FORA_DA_SOLICITACAO'; end if;
  with retirados as (
    update public.mrp_solicitacoes_avulsas
      set status='RECUSADA',recusado_por=p_actor,recusado_em=v_agora,observacao_atendimento=v_motivo
      where pedido_id=p_pedido_id and status='ATENDIDA' and id=any(p_itens)
      returning id
  )
  insert into public.mrp_avulsas_eventos(pedido_id,item_id,evento,autor,observacao)
    select p_pedido_id,id,'RETIRAR_ITEM_SEPARADO',p_actor,v_motivo from retirados;
  v_estado:=case when v_total=v_contagem then 'RECUSADA' else 'SEPARADA' end;
  if v_estado='RECUSADA' then
    update public.mrp_avulsas_pedidos set estado='RECUSADA' where id=p_pedido_id;
  end if;
  return jsonb_build_object('pedido_id',p_pedido_id,'estado',v_estado,
    'quantidade_retirada',v_contagem,'quantidade_separada',v_total-v_contagem);
end;
$$;
revoke all on function public.mrp_avulsa_retirar_item_separado_seguro(uuid,uuid,bigint[],text,integer) from public,anon,authenticated;
grant execute on function public.mrp_avulsa_retirar_item_separado_seguro(uuid,uuid,bigint[],text,integer) to service_role;

-- Conferir a seleção sob a mesma trava antes de registrar a entrega. Clientes
-- antigos continuam válidos só até o pedido ter uma retirada registrada.
create function public.mrp_avulsa_entregar_conferida_seguro(
  p_pedido_id uuid, p_actor uuid, p_psys text, p_cr text, p_aprovador text,
  p_precos jsonb, p_itens bigint[]
) returns jsonb language plpgsql security invoker set search_path='' as $$
declare
  v_pedido public.mrp_avulsas_pedidos%rowtype;
  v_total integer;
  v_validos integer;
begin
  if not exists(select 1 from public.user_roles where user_id=p_actor and role='OPERADOR') then
    raise exception 'OPERADOR_OBRIGATORIO'; end if;
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('mrp_avulsas:reservas'));
  select * into v_pedido from public.mrp_avulsas_pedidos where id=p_pedido_id for update;
  if not found or v_pedido.estado<>'SEPARADA' or v_pedido.entregue_em is not null then
    raise exception 'PEDIDO_AINDA_NAO_SEPARADO'; end if;
  if p_itens is null then
    if exists(select 1 from public.mrp_avulsas_eventos where pedido_id=p_pedido_id and evento='RETIRAR_ITEM_SEPARADO') then
      raise exception 'LISTA_DESATUALIZADA_RECARREGUE_A_SOLICITACAO'; end if;
  else
    select count(*),count(*) filter(where id=any(p_itens)) into v_total,v_validos
      from public.mrp_solicitacoes_avulsas where pedido_id=p_pedido_id and status<>'RECUSADA';
    if v_total=0 or v_total<>cardinality(p_itens) or v_validos<>v_total then
      raise exception 'LISTA_DESATUALIZADA_RECARREGUE_A_SOLICITACAO'; end if;
  end if;
  return public.mrp_avulsa_entregar_com_custos_seguro(p_pedido_id,p_actor,p_psys,p_cr,p_aprovador,p_precos);
end;
$$;
revoke all on function public.mrp_avulsa_entregar_conferida_seguro(uuid,uuid,text,text,text,jsonb,bigint[]) from public,anon,authenticated;
grant execute on function public.mrp_avulsa_entregar_conferida_seguro(uuid,uuid,text,text,text,jsonb,bigint[]) to service_role;
