-- Atendimento parcial: os itens não separados são recusados com motivo, no mesmo protocolo.
-- Sem baixa ou movimentação no Protheus. Mantém a trava de reserva e os e-mails do fluxo existente.
create function public.mrp_avulsa_separar_por_item_seguro(
 p_pedido_id uuid, p_actor uuid, p_itens bigint[], p_motivo text, p_total_abertos integer
) returns jsonb language plpgsql security invoker set search_path='' as $$
declare
 v_pedido public.mrp_avulsas_pedidos%rowtype;
 v_motivo text:=btrim(coalesce(p_motivo,''));
 v_escolhidos integer:=coalesce(cardinality(p_itens),0);
 v_total integer;
 v_validos integer;
 v_agora timestamptz:=now();
begin
 if not exists(select 1 from public.user_roles where user_id=p_actor and role='OPERADOR') then
   raise exception 'OPERADOR_OBRIGATORIO'; end if;
 if v_escolhidos not between 1 and 500 then raise exception 'MARQUE_OS_ITENS_SEPARADOS'; end if;
 if length(v_motivo)>1000 then raise exception 'MOTIVO_MAXIMO_1000_CARACTERES'; end if;
 perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('mrp_avulsas:reservas'));
 select * into v_pedido from public.mrp_avulsas_pedidos where id=p_pedido_id for update;
 if not found or v_pedido.estado<>'PENDENTE' then raise exception 'PEDIDO_JA_TRATADO_OU_INEXISTENTE'; end if;
 select count(*), count(*) filter(where id=any(p_itens))
 into v_total,v_validos from public.mrp_solicitacoes_avulsas where pedido_id=p_pedido_id and status='ABERTA';
 if p_total_abertos is distinct from v_total then raise exception 'LISTA_DESATUALIZADA_RECARREGUE_A_SOLICITACAO'; end if;
 if v_validos<>v_escolhidos then raise exception 'ITENS_INVALIDOS_OU_JA_TRATADOS'; end if;
 if v_total>v_escolhidos and length(v_motivo)<5 then raise exception 'MOTIVO_RECUSA_OBRIGATORIO_5_A_1000_CARACTERES'; end if;

 with tratados as (
   update public.mrp_solicitacoes_avulsas set
     status=case when id=any(p_itens) then 'ATENDIDA' else 'RECUSADA' end,
     atendido_por=case when id=any(p_itens) then p_actor else atendido_por end,
     atendido_em=case when id=any(p_itens) then v_agora else atendido_em end,
     recusado_por=case when not id=any(p_itens) then p_actor else recusado_por end,
     recusado_em=case when not id=any(p_itens) then v_agora else recusado_em end,
     observacao_atendimento=case when not id=any(p_itens) or v_total=v_escolhidos then v_motivo else '' end
   where pedido_id=p_pedido_id and status='ABERTA'
   returning id,status
 )
 insert into public.mrp_avulsas_eventos(pedido_id,item_id,evento,autor,observacao)
 select p_pedido_id,id,case when status='ATENDIDA' then 'SEPARAR_ITEM' else 'RECUSAR_ITEM' end,
   p_actor,case when status='RECUSADA' then v_motivo end from tratados;

 update public.mrp_avulsas_pedidos
   set estado='SEPARADA',separado_por=p_actor,separado_em=v_agora,
       observacao_operador=case when v_total>v_escolhidos then null else nullif(v_motivo,'') end
   where id=p_pedido_id;
 insert into public.mrp_avulsas_eventos(pedido_id,evento,autor,observacao)
 values(p_pedido_id,'SEPARAR',p_actor,case when v_total>v_escolhidos
   then 'Atendimento parcial: '||v_escolhidos||' separado(s), '||(v_total-v_escolhidos)||' recusado(s).'
   else nullif(v_motivo,'') end);
 insert into public.mrp_avulsas_email_eventos(pedido_id,tipo) values(p_pedido_id,'SEPARADA')
   on conflict(pedido_id,tipo) do nothing;
 return jsonb_build_object('pedido_id',p_pedido_id,'estado','SEPARADA',
   'quantidade_itens',v_escolhidos,'quantidade_recusada',v_total-v_escolhidos);
end;
$$;
revoke all on function public.mrp_avulsa_separar_por_item_seguro(uuid,uuid,bigint[],text,integer) from public,anon,authenticated;
grant execute on function public.mrp_avulsa_separar_por_item_seguro(uuid,uuid,bigint[],text,integer) to service_role;

-- A partir da entrega, as rotinas existentes operam somente nas linhas não recusadas.
CREATE OR REPLACE FUNCTION public.mrp_avulsa_entregar_com_custos_seguro(p_pedido_id uuid, p_actor uuid, p_psys text, p_cr text, p_aprovador text, p_precos jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public'
AS $function$
declare
  v_pedido public.mrp_avulsas_pedidos%rowtype;
  v_psys text;
  v_cr text;
  v_aprovador text;
  v_result jsonb;
begin
  if not exists(select 1 from public.user_roles
                 where user_id=p_actor and role='OPERADOR') then
    raise exception 'OPERADOR_OBRIGATORIO';
  end if;
  perform pg_advisory_xact_lock(hashtext('mrp_avulsas:reservas'));
  select * into v_pedido from public.mrp_avulsas_pedidos
    where id=p_pedido_id for update;
  if not found then raise exception 'PEDIDO_NAO_ENCONTRADO'; end if;
  if v_pedido.estado<>'SEPARADA' then raise exception 'PEDIDO_AINDA_NAO_SEPARADO'; end if;

  v_psys:=coalesce(nullif(trim(coalesce(p_psys,'')),''),v_pedido.psys);
  v_cr:=coalesce(nullif(trim(coalesce(p_cr,'')),''),v_pedido.cr);
  v_aprovador:=coalesce(nullif(trim(coalesce(p_aprovador,'')),''),v_pedido.aprovador);
  if v_pedido.finalidade='GARANTIA' then
    if length(trim(coalesce(v_psys,'')))<2 or length(v_psys)>1000 then
      raise exception 'INFORME_OS_PSYS_ANTES_DA_ENTREGA';
    end if;
  elsif v_pedido.finalidade='ACERTO_GERENCIAL' then
    if length(trim(coalesce(v_cr,'')))<1 or length(v_cr)>150
       or length(trim(coalesce(v_aprovador,'')))<2 or length(v_aprovador)>180 then
      raise exception 'INFORME_CR_E_APROVADOR_ANTES_DA_ENTREGA';
    end if;
  elsif v_pedido.finalidade<>'TRANSFERENCIA' then
    raise exception 'FINALIDADE_NAO_DEFINIDA_PARA_ENTREGA';
  end if;

  update public.mrp_avulsas_pedidos set
    psys=case when finalidade='GARANTIA' then trim(v_psys) else psys end,
    cr=case when finalidade='ACERTO_GERENCIAL' then trim(v_cr) else cr end,
    aprovador=case when finalidade='ACERTO_GERENCIAL' then trim(v_aprovador) else aprovador end
  where id=p_pedido_id;

  -- O mapa de custos é buscado pela Edge Function diretamente do CADASTROS.
  update public.mrp_solicitacoes_avulsas i
     set valor_unitario_ref=case
       when jsonb_typeof(p_precos -> i.codigo)='number'
            and (p_precos ->> i.codigo)::numeric >= 0
       then round((p_precos ->> i.codigo)::numeric,4)
       else 0
     end
   where i.pedido_id=p_pedido_id and i.status<>'RECUSADA' and i.valor_unitario_ref is null;

  v_result:=public.mrp_avulsa_pedido_tratar_seguro(p_pedido_id,p_actor,'ENTREGAR','');
  return v_result;
end;
$function$;

CREATE OR REPLACE FUNCTION public.mrp_avulsa_garantia_ast_ec_seguro(p_pedido_id uuid, p_actor uuid, p_documento text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO ''
AS $function$
declare
 v_pedido public.mrp_avulsas_pedidos%rowtype;
 v_doc text:=btrim(coalesce(p_documento,''));
 v_qtd int;
begin
 if not exists(select 1 from public.user_roles where user_id=p_actor and upper(role)='ADMIN') then
   raise exception 'ADMIN_REQUIRED';end if;
 select * into v_pedido from public.mrp_avulsas_pedidos where id=p_pedido_id for update;
 if not found or v_pedido.finalidade<>'GARANTIA' or v_pedido.estado<>'ENTREGUE'
   or v_pedido.entregue_em is null then raise exception 'GARANTIA_NAO_ENTREGUE';end if;

 if exists(select 1 from public.mrp_avulsas_conferencias_finais where pedido_id=p_pedido_id) then
   raise exception 'CONFERENCIA_FINAL_JA_CONCLUIDA';end if;
 if exists(select 1 from public.mrp_avulsas_garantia_regularizacoes where pedido_id=p_pedido_id) then
   raise exception 'ENCAMINHAMENTO_ASTEC_JA_REGISTRADO';end if;
 select count(*) into v_qtd from public.mrp_solicitacoes_avulsas where pedido_id=p_pedido_id and status<>'RECUSADA';
 if v_qtd=0 then raise exception 'PEDIDO_SEM_MATERIAIS'; end if;
 insert into public.mrp_avulsas_garantia_regularizacoes(
   item_id,pedido_id,astec_documento,astec_confirmado_por)
 select id,pedido_id,null,p_actor from public.mrp_solicitacoes_avulsas
 where pedido_id=p_pedido_id and status<>'RECUSADA';
 insert into public.mrp_avulsas_eventos(pedido_id,evento,autor,observacao)
 values(p_pedido_id,'GARANTIA_ASTEC',p_actor,'Transferência à ASTEC confirmada pelo ADMIN no MRP');
 return jsonb_build_object('pedido_id',p_pedido_id,'itens',v_qtd,'astec_confirmado',true);
end;$function$;

CREATE OR REPLACE FUNCTION public.mrp_avulsa_garantia_movimento_final_seguro(p_item_id bigint, p_actor uuid, p_documento text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO ''
AS $function$
declare
 v_item record;
 v_reg public.mrp_avulsas_garantia_regularizacoes%rowtype;
 v_tipo text;
 v_doc text:=btrim(coalesce(p_documento,''));
 v_qtd_pendente int;
begin
 if not exists(select 1 from public.user_roles where user_id=p_actor and upper(role)='ADMIN') then
   raise exception 'ADMIN_REQUIRED';end if;
 perform 1 from public.mrp_avulsas_pedidos p join public.mrp_solicitacoes_avulsas x on x.pedido_id=p.id where x.id=p_item_id for update of p;
 select i.id,i.pedido_id,i.destino_garantia,p.finalidade,p.estado,p.entregue_em
 into v_item from public.mrp_solicitacoes_avulsas i
 join public.mrp_avulsas_pedidos p on p.id=i.pedido_id
 where i.id=p_item_id and i.status<>'RECUSADA' for update of i;
 if not found or v_item.finalidade<>'GARANTIA' or v_item.estado<>'ENTREGUE'
    or v_item.entregue_em is null then raise exception 'ITEM_GARANTIA_NAO_ENTREGUE';end if;
 if v_item.destino_garantia not in ('UTILIZADO','DEVOLVIDO') or v_item.destino_garantia is null then
   raise exception 'AGUARDANDO_RESULTADO_DA_ASTEC';end if;
 select * into v_reg from public.mrp_avulsas_garantia_regularizacoes
 where item_id=p_item_id and pedido_id=v_item.pedido_id for update;
 if not found then raise exception 'ENCAMINHAMENTO_ASTEC_NAO_REGISTRADO';end if;
 if v_reg.movimento_final_confirmado_em is not null then raise exception 'MOVIMENTACAO_FINAL_JA_CONFIRMADA';end if;
 if exists(select 1 from public.mrp_avulsas_conferencias_finais where pedido_id=v_item.pedido_id) then
   raise exception 'CONFERENCIA_FINAL_JA_CONCLUIDA';end if;

 v_tipo:=case when v_item.destino_garantia='UTILIZADO' then 'BAIXA' else 'TRANSFERENCIA_ESTOQUE' end;
 update public.mrp_avulsas_garantia_regularizacoes set
   movimento_final_tipo=v_tipo,movimento_final_documento=nullif(v_doc,''),
   movimento_final_confirmado_por=p_actor,movimento_final_confirmado_em=now()
 where item_id=p_item_id;
 insert into public.mrp_avulsas_eventos(pedido_id,item_id,evento,autor,observacao)
 values(v_item.pedido_id,p_item_id,'GARANTIA_'||v_tipo,p_actor,'Movimentação confirmada pelo ADMIN no MRP');
 select count(*) into v_qtd_pendente from public.mrp_solicitacoes_avulsas i
 left join public.mrp_avulsas_garantia_regularizacoes g on g.item_id=i.id
 where i.pedido_id=v_item.pedido_id and i.status<>'RECUSADA' and (
   g.astec_confirmado_em is null or g.movimento_final_confirmado_em is null
   or i.destino_garantia not in ('UTILIZADO','DEVOLVIDO')
   or g.movimento_final_tipo is distinct from case
     when i.destino_garantia='UTILIZADO' then 'BAIXA'
     when i.destino_garantia='DEVOLVIDO' then 'TRANSFERENCIA_ESTOQUE' end
 );
 if v_qtd_pendente=0 then
   insert into public.mrp_avulsas_conferencias_finais(
     pedido_id,procedimento,documento_referencia,confere_materiais,
     confere_movimentacao,confere_documento,observacao,confirmado_por)
   values(v_item.pedido_id,'REGULARIZACAO_GARANTIA',null,true,true,true,
     'Encerramento automático após última movimentação de garantia confirmada',p_actor);
   insert into public.mrp_avulsas_eventos(pedido_id,evento,autor,observacao)
   values(v_item.pedido_id,'CONFERENCIA_FINAL',p_actor,
     'Garantia encerrada após última movimentação confirmada');
 end if;
 return jsonb_build_object('item_id',p_item_id,'pedido_id',v_item.pedido_id,
    'movimento_final_tipo',v_tipo,'movimento_final_documento',nullif(v_doc,''),'conferencia_final_concluida',v_qtd_pendente=0);
end;$function$;

CREATE OR REPLACE FUNCTION public.mrp_avulsa_garantia_resultado_seguro(p_item bigint, p_actor uuid, p_resultado text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO ''
AS $function$
declare v_registro record;
begin
 if p_resultado not in ('AGUARDANDO_RETORNO','UTILIZADO','DEVOLVIDO') then
    raise exception 'RESULTADO_INVALIDO';end if;
 select i.id,i.pedido_id,p.criado_por,p.finalidade,p.estado,
        i.destino_garantia,g.item_id as astec_id,g.movimento_final_documento,g.movimento_final_confirmado_em
 into v_registro from public.mrp_solicitacoes_avulsas i
 join public.mrp_avulsas_pedidos p on p.id=i.pedido_id
 left join public.mrp_avulsas_garantia_regularizacoes g on g.item_id=i.id
 where i.id=p_item and i.status<>'RECUSADA' for update of i;
 if not found or v_registro.criado_por<>p_actor or
    v_registro.finalidade<>'GARANTIA' or v_registro.estado<>'ENTREGUE' then
   raise exception 'ITEM_GARANTIA_NAO_DISPONIVEL';end if;
 if not exists(select 1 from public.user_roles where user_id=p_actor and upper(role)='CONSULTA') then
    raise exception 'CONSULTA_OBRIGATORIA';end if;
 if v_registro.destino_garantia is not distinct from p_resultado then
    return jsonb_build_object('item_id',p_item,'destino_garantia',p_resultado,'alterado',false);end if;
 if v_registro.astec_id is null then raise exception 'AGUARDANDO_ENDERECAMENTO_ASTEC';end if;
 if v_registro.movimento_final_confirmado_em is not null then
    raise exception 'RESULTADO_BLOQUEADO_APOS_MOVIMENTACAO_FINAL';end if;
 if exists(select 1 from public.mrp_avulsas_conferencias_finais where pedido_id=v_registro.pedido_id) then
    raise exception 'CONFERENCIA_FINAL_JA_CONCLUIDA';end if;
 update public.mrp_solicitacoes_avulsas set
   destino_garantia=p_resultado,destino_garantia_em=now(),destino_garantia_por=p_actor
 where id=p_item;
 insert into public.mrp_avulsas_eventos(pedido_id,item_id,evento,autor)
 values(v_registro.pedido_id,p_item,'GARANTIA_'||p_resultado,p_actor);
 return jsonb_build_object('item_id',p_item,'destino_garantia',p_resultado,'alterado',true);
end;$function$;

CREATE OR REPLACE FUNCTION public.mrp_avulsa_iniciar_garantia_entregue()
 RETURNS trigger
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public'
AS $function$
begin
  if new.estado='ENTREGUE'
     and old.estado is distinct from new.estado
     and new.finalidade='GARANTIA' then
    update public.mrp_solicitacoes_avulsas
       set destino_garantia='AGUARDANDO_RETORNO'
     where pedido_id=new.id and status<>'RECUSADA' and destino_garantia is null;
  end if;
  return new;
end;
$function$;

CREATE OR REPLACE FUNCTION public.mrp_avulsa_pedido_tratar_seguro(p_pedido_id uuid, p_actor uuid, p_acao text, p_obs text DEFAULT ''::text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public'
AS $function$
declare
  v_pedido public.mrp_avulsas_pedidos%rowtype;
  v_motivo text:=trim(coalesce(p_obs,''));
  v_qtd integer;
begin
  if not exists (select 1 from public.user_roles
                 where user_id=p_actor and role='OPERADOR') then
    raise exception 'OPERADOR_OBRIGATORIO';
  end if;
  perform pg_advisory_xact_lock(hashtext('mrp_avulsas:reservas'));
  select * into v_pedido from public.mrp_avulsas_pedidos
    where id=p_pedido_id for update;
  if not found or v_pedido.estado='LEGADO' then
    raise exception 'PEDIDO_NAO_ENCONTRADO_OU_LEGADO';
  end if;
  if p_acao in ('SEPARAR','RECUSAR') then
    if v_pedido.estado<>'PENDENTE' then raise exception 'PEDIDO_JA_TRATADO'; end if;
    if p_acao='RECUSAR' and (length(v_motivo)<5 or length(v_motivo)>1000) then
      raise exception 'MOTIVO_RECUSA_OBRIGATORIO_5_A_1000_CARACTERES';
    end if;
    if p_acao='SEPARAR' then
      update public.mrp_solicitacoes_avulsas
        set status='ATENDIDA',atendido_por=p_actor,atendido_em=now(),
            observacao_atendimento=v_motivo
        where pedido_id=p_pedido_id and status='ABERTA';
      get diagnostics v_qtd=row_count;
      update public.mrp_avulsas_pedidos
        set estado='SEPARADA',separado_por=p_actor,separado_em=now(),observacao_operador=v_motivo
        where id=p_pedido_id;
      insert into public.mrp_avulsas_email_eventos(pedido_id,tipo) values(p_pedido_id,'SEPARADA')
        on conflict(pedido_id,tipo) do nothing;
    else
      update public.mrp_solicitacoes_avulsas
        set status='RECUSADA',recusado_por=p_actor,recusado_em=now(),
            observacao_atendimento=v_motivo
        where pedido_id=p_pedido_id and status='ABERTA';
      get diagnostics v_qtd=row_count;
      update public.mrp_avulsas_pedidos
        set estado='RECUSADA',observacao_operador=v_motivo where id=p_pedido_id;
    end if;
  elsif p_acao='ENTREGAR' then
    if v_pedido.estado<>'SEPARADA' then raise exception 'PEDIDO_AINDA_NAO_SEPARADO'; end if;
    -- Regra validada: custo nao encontrado ou invalido = R$ 0,00.
    -- A falta de preco deixa de impedir a confirmacao da entrega.
    update public.mrp_solicitacoes_avulsas
       set valor_unitario_ref=0
     where pedido_id=p_pedido_id and status<>'RECUSADA' and valor_unitario_ref is null;
    update public.mrp_avulsas_pedidos
      set estado='ENTREGUE',entregue_por=p_actor,entregue_em=now()
      where id=p_pedido_id;
    select count(*) into v_qtd from public.mrp_solicitacoes_avulsas
      where pedido_id=p_pedido_id and status<>'RECUSADA';
    insert into public.mrp_avulsas_email_eventos(pedido_id,tipo) values(p_pedido_id,'ENTREGUE')
      on conflict(pedido_id,tipo) do nothing;
  else
    raise exception 'ACAO_INVALIDA';
  end if;
  if coalesce(v_qtd,0)<1 then raise exception 'PEDIDO_SEM_ITENS_EM_ESTADO_ESPERADO'; end if;
  insert into public.mrp_avulsas_eventos(pedido_id,evento,autor,observacao)
    values(p_pedido_id,p_acao,p_actor,nullif(v_motivo,''));
  return jsonb_build_object('pedido_id',p_pedido_id,'estado',
    case when p_acao='SEPARAR' then 'SEPARADA'
         when p_acao='RECUSAR' then 'RECUSADA' else 'ENTREGUE' end,
    'quantidade_itens',v_qtd);
end;
$function$;

