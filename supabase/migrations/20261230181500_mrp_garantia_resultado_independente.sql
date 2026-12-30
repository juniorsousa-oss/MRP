CREATE OR REPLACE FUNCTION public.mrp_avulsa_garantia_resultado_seguro(p_item bigint, p_actor uuid, p_resultado text)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO ''
AS $function$
declare v_registro record;
begin
 if p_resultado is null or p_resultado not in ('AGUARDANDO_RETORNO','UTILIZADO','DEVOLVIDO') then
    raise exception 'RESULTADO_INVALIDO';end if;
 -- Serializa com a confirmação administrativa (pedido primeiro, item depois).
 perform 1 from public.mrp_avulsas_pedidos p
 join public.mrp_solicitacoes_avulsas i on i.pedido_id=p.id
 where i.id=p_item for update of p;
 select i.id,i.pedido_id,p.criado_por,p.finalidade,p.estado,p.entregue_em,
        i.destino_garantia,g.movimento_final_confirmado_em
 into v_registro from public.mrp_solicitacoes_avulsas i
 join public.mrp_avulsas_pedidos p on p.id=i.pedido_id
 left join public.mrp_avulsas_garantia_regularizacoes g on g.item_id=i.id
 where i.id=p_item and i.status='ATENDIDA' for update of i;
 if not found or v_registro.criado_por is distinct from p_actor or
    v_registro.finalidade is distinct from 'GARANTIA' or v_registro.estado is distinct from 'ENTREGUE'
    or v_registro.entregue_em is null then
   raise exception 'ITEM_GARANTIA_NAO_DISPONIVEL';end if;
 if not exists(select 1 from public.user_roles where user_id=p_actor and upper(role)='CONSULTA') then
    raise exception 'CONSULTA_OBRIGATORIA';end if;
 if v_registro.destino_garantia is not distinct from p_resultado then
    return jsonb_build_object('item_id',p_item,'destino_garantia',p_resultado,'alterado',false);end if;
 -- O resultado não confirma a transferência nem movimenta estoque.
 -- A confirmação/baixa/devolução continuam exclusivas de ADMIN e auditadas.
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

revoke all on function public.mrp_avulsa_garantia_resultado_seguro(bigint,uuid,text) from public,anon,authenticated;
grant execute on function public.mrp_avulsa_garantia_resultado_seguro(bigint,uuid,text) to service_role;
