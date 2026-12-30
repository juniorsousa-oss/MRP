\set ON_ERROR_STOP on
begin;
create role anon;
create role authenticated;
create role service_role;
create table public.user_roles(user_id uuid primary key, role text not null);
create table public.mrp_avulsas_pedidos(
 id uuid primary key, estado text not null, finalidade text, criado_por uuid,
 psys text, cr text, aprovador text, separado_por uuid, separado_em timestamptz,
 entregue_por uuid, entregue_em timestamptz, observacao_operador text
);
create table public.mrp_solicitacoes_avulsas(
 id bigint primary key, pedido_id uuid references public.mrp_avulsas_pedidos,
 status text not null, codigo text not null, atendido_por uuid, atendido_em timestamptz,
 recusado_por uuid, recusado_em timestamptz, observacao_atendimento text,
 valor_unitario_ref numeric, destino_garantia text, destino_garantia_em timestamptz, destino_garantia_por uuid
);
create table public.mrp_avulsas_eventos(pedido_id uuid,item_id bigint,evento text,
 autor uuid,observacao text,criado_em timestamptz default now());
create table public.mrp_avulsas_email_eventos(pedido_id uuid,tipo text,primary key(pedido_id,tipo));
create table public.mrp_avulsas_garantia_regularizacoes(
 item_id bigint primary key,pedido_id uuid,astec_documento text,astec_confirmado_por uuid,
 astec_confirmado_em timestamptz default now(),movimento_final_tipo text,movimento_final_documento text,
 movimento_final_confirmado_por uuid,movimento_final_confirmado_em timestamptz);
create table public.mrp_avulsas_conferencias_finais(
 pedido_id uuid primary key,procedimento text,documento_referencia text,confere_materiais boolean,
 confere_movimentacao boolean,confere_documento boolean,observacao text,confirmado_por uuid);
grant select,update,insert on all tables in schema public to service_role;
\i supabase/migrations/20261211144500_mrp_avulsas_entrega_parcial.sql
\i supabase/migrations/20261211145200_mrp_avulsas_retirar_item_separado.sql
\i supabase/migrations/20261230181500_mrp_garantia_resultado_independente.sql
create trigger av_iniciar_garantia after update of estado on public.mrp_avulsas_pedidos
 for each row execute function public.mrp_avulsa_iniciar_garantia_entregue();
insert into public.user_roles values ('00000000-0000-0000-0000-000000000001','OPERADOR'),
 ('00000000-0000-0000-0000-000000000002','ADMIN'),
 ('00000000-0000-0000-0000-000000000003','CONSULTA'),
 ('00000000-0000-0000-0000-000000000004','CONSULTA');
insert into public.mrp_avulsas_pedidos(id,estado,finalidade,psys,criado_por) values
 ('00000000-0000-0000-0000-000000000011','PENDENTE','GARANTIA','OP 0000','00000000-0000-0000-0000-000000000003'),
 ('00000000-0000-0000-0000-000000000022','PENDENTE','TRANSFERENCIA',null,'00000000-0000-0000-0000-000000000003');
insert into public.mrp_solicitacoes_avulsas(id,pedido_id,status,codigo) values
 (1,'00000000-0000-0000-0000-000000000011','ABERTA','A'),
 (2,'00000000-0000-0000-0000-000000000011','ABERTA','B'),
 (3,'00000000-0000-0000-0000-000000000022','ABERTA','C');
insert into public.mrp_avulsas_pedidos(id,estado,finalidade,criado_por,separado_em) values
 ('00000000-0000-0000-0000-000000000033','SEPARADA','TRANSFERENCIA','00000000-0000-0000-0000-000000000003',now()),
 ('00000000-0000-0000-0000-000000000044','SEPARADA','TRANSFERENCIA','00000000-0000-0000-0000-000000000003',now());
insert into public.mrp_solicitacoes_avulsas(id,pedido_id,status,codigo,atendido_em) values
 (4,'00000000-0000-0000-0000-000000000033','ATENDIDA','D',now()),
 (5,'00000000-0000-0000-0000-000000000033','ATENDIDA','E',now()),
 (6,'00000000-0000-0000-0000-000000000044','ATENDIDA','F',now());
set local role service_role;
do $test$
declare
 p uuid:='00000000-0000-0000-0000-000000000011';
 u uuid:='00000000-0000-0000-0000-000000000001';
 a uuid:='00000000-0000-0000-0000-000000000002';
 c uuid:='00000000-0000-0000-0000-000000000003';
 r jsonb;
begin
 assert not has_function_privilege('anon','public.mrp_avulsa_separar_por_item_seguro(uuid,uuid,bigint[],text,integer)','EXECUTE');
 assert not has_function_privilege('authenticated','public.mrp_avulsa_separar_por_item_seguro(uuid,uuid,bigint[],text,integer)','EXECUTE');
 begin perform public.mrp_avulsa_separar_por_item_seguro(p,a,array[1]::bigint[],'Sem saldo',2);
   raise exception 'falhou: admin autorizado';
 exception when others then assert sqlerrm='OPERADOR_OBRIGATORIO',sqlerrm; end;
 begin perform public.mrp_avulsa_separar_por_item_seguro(p,u,array[1,3]::bigint[],'Sem saldo',2);
   raise exception 'falhou: item de outro pedido aceito';
 exception when others then assert sqlerrm='ITENS_INVALIDOS_OU_JA_TRATADOS',sqlerrm; end;
 begin perform public.mrp_avulsa_separar_por_item_seguro(p,u,array[1,1]::bigint[],'Sem saldo',2);
   raise exception 'falhou: item duplicado aceito';
 exception when others then assert sqlerrm='ITENS_INVALIDOS_OU_JA_TRATADOS',sqlerrm; end;
 begin perform public.mrp_avulsa_separar_por_item_seguro(p,u,array[1]::bigint[],' ',2);
   raise exception 'falhou: falta de motivo aceita';
 exception when others then assert sqlerrm='MOTIVO_RECUSA_OBRIGATORIO_5_A_1000_CARACTERES',sqlerrm; end;
 begin perform public.mrp_avulsa_separar_por_item_seguro(p,u,array[1]::bigint[],'Sem saldo',1);
   raise exception 'falhou: lista incompleta aceita';
 exception when others then assert sqlerrm='LISTA_DESATUALIZADA_RECARREGUE_A_SOLICITACAO',sqlerrm; end;
 assert (select count(*) from public.mrp_solicitacoes_avulsas where status='ABERTA')=3;
 r:=public.mrp_avulsa_separar_por_item_seguro(p,u,array[1]::bigint[],'Sem saldo no endereço',2);
 assert r->>'estado'='SEPARADA' and r->>'quantidade_recusada'='1';
 assert (select status='ATENDIDA' and atendido_por=u from public.mrp_solicitacoes_avulsas where id=1);
 assert (select status='RECUSADA' and recusado_por=u and observacao_atendimento='Sem saldo no endereço'
         from public.mrp_solicitacoes_avulsas where id=2);
 assert (select status='ABERTA' from public.mrp_solicitacoes_avulsas where id=3);
 assert (select count(*) from public.mrp_avulsas_eventos where pedido_id=p and item_id=2 and evento='RECUSAR_ITEM')=1;
 begin perform public.mrp_avulsa_separar_por_item_seguro(p,u,array[1]::bigint[],'Sem saldo',2);
   raise exception 'falhou: repetiu a operação';
 exception when others then assert sqlerrm='PEDIDO_JA_TRATADO_OU_INEXISTENTE',sqlerrm; end;
 r:=public.mrp_avulsa_entregar_com_custos_seguro(p,u,'','','','{"A":4,"B":20}');
 assert r->>'quantidade_itens'='1';
 assert (select valor_unitario_ref=4 and destino_garantia='AGUARDANDO_RETORNO' from public.mrp_solicitacoes_avulsas where id=1);
 assert (select valor_unitario_ref is null and destino_garantia is null from public.mrp_solicitacoes_avulsas where id=2);
 assert (select count(*) from public.mrp_avulsas_email_eventos where pedido_id=p)=2;
 -- SA entregue, sem confirmação administrativa, solicitante registra a condição física.
 assert not has_function_privilege('anon','public.mrp_avulsa_garantia_resultado_seguro(bigint,uuid,text)','EXECUTE');
 assert not has_function_privilege('authenticated','public.mrp_avulsa_garantia_resultado_seguro(bigint,uuid,text)','EXECUTE');
 begin perform public.mrp_avulsa_garantia_resultado_seguro(1,'00000000-0000-0000-0000-000000000004','UTILIZADO');
   raise exception 'falhou: consulta de terceiro';
 exception when others then assert sqlerrm='ITEM_GARANTIA_NAO_DISPONIVEL',sqlerrm; end;
 r:=public.mrp_avulsa_garantia_resultado_seguro(1,c,'UTILIZADO');
 assert r->>'alterado'='true';
 assert (select destino_garantia='UTILIZADO' and destino_garantia_por=c from public.mrp_solicitacoes_avulsas where id=1);
 assert not exists(select 1 from public.mrp_avulsas_garantia_regularizacoes where pedido_id=p);
 assert not exists(select 1 from public.mrp_avulsas_conferencias_finais where pedido_id=p);
 begin perform public.mrp_avulsa_garantia_movimento_final_seguro(1,a,'');
   raise exception 'falhou: baixa confirmada sem ASTEC';
 exception when others then assert sqlerrm='ENCAMINHAMENTO_ASTEC_NAO_REGISTRADO',sqlerrm; end;
 perform public.mrp_avulsa_garantia_resultado_seguro(1,c,'DEVOLVIDO');
 assert (select destino_garantia='DEVOLVIDO' from public.mrp_solicitacoes_avulsas where id=1);
 r:=public.mrp_avulsa_garantia_ast_ec_seguro(p,a,'');
 assert r->>'itens'='1';
 begin perform public.mrp_avulsa_garantia_resultado_seguro(2,c,'UTILIZADO');
   raise exception 'falhou: garantia indevida em item recusado';
 exception when others then assert sqlerrm='ITEM_GARANTIA_NAO_DISPONIVEL',sqlerrm; end;
 perform public.mrp_avulsa_garantia_resultado_seguro(1,c,'UTILIZADO');
 r:=public.mrp_avulsa_garantia_movimento_final_seguro(1,a,'');
 assert (r->>'conferencia_final_concluida')::boolean;
 begin perform public.mrp_avulsa_garantia_resultado_seguro(1,c,'DEVOLVIDO');
   raise exception 'falhou: resultado alterado após baixa';
 exception when others then assert sqlerrm='RESULTADO_BLOQUEADO_APOS_MOVIMENTACAO_FINAL',sqlerrm; end;
 assert (select count(*) from public.mrp_avulsas_garantia_regularizacoes where pedido_id=p)=1;
end;
$test$;
do $retirada$
declare
 p uuid:='00000000-0000-0000-0000-000000000033';
 pu uuid:='00000000-0000-0000-0000-000000000044';
 u uuid:='00000000-0000-0000-0000-000000000001';
 a uuid:='00000000-0000-0000-0000-000000000002';
 r jsonb;
begin
 assert not has_function_privilege('authenticated','public.mrp_avulsa_retirar_item_separado_seguro(uuid,uuid,bigint[],text,integer)','EXECUTE');
 assert not has_function_privilege('anon','public.mrp_avulsa_entregar_conferida_seguro(uuid,uuid,text,text,text,jsonb,bigint[])','EXECUTE');
 begin perform public.mrp_avulsa_retirar_item_separado_seguro(p,a,array[5]::bigint[],'Material avariado',2);
   raise exception 'falhou: admin autorizado';
 exception when others then assert sqlerrm='OPERADOR_OBRIGATORIO',sqlerrm; end;
 begin perform public.mrp_avulsa_retirar_item_separado_seguro(p,u,array[5]::bigint[],'Não',2);
   raise exception 'falhou: motivo ausente';
 exception when others then assert sqlerrm='MOTIVO_RECUSA_OBRIGATORIO_5_A_1000_CARACTERES',sqlerrm; end;
 begin perform public.mrp_avulsa_retirar_item_separado_seguro(p,u,array[6]::bigint[],'Material avariado',2);
   raise exception 'falhou: item de outro pedido';
 exception when others then assert sqlerrm='ITEM_NAO_SEPARADO_OU_FORA_DA_SOLICITACAO',sqlerrm; end;
 r:=public.mrp_avulsa_retirar_item_separado_seguro(p,u,array[5]::bigint[],'Material avariado',2);
 assert r->>'estado'='SEPARADA' and r->>'quantidade_retirada'='1' and r->>'quantidade_separada'='1';
 assert (select status='RECUSADA' and atendido_em is not null and recusado_em is not null
   and recusado_por=u and observacao_atendimento='Material avariado' from public.mrp_solicitacoes_avulsas where id=5);
 assert (select count(*) from public.mrp_avulsas_eventos where pedido_id=p and item_id=5 and evento='RETIRAR_ITEM_SEPARADO')=1;
 assert (select count(*) from public.mrp_avulsas_email_eventos where pedido_id=p)=0;
 begin perform public.mrp_avulsa_entregar_conferida_seguro(p,u,'','','','{}',array[4,5]::bigint[]);
   raise exception 'falhou: entregou lista desatualizada';
 exception when others then assert sqlerrm='LISTA_DESATUALIZADA_RECARREGUE_A_SOLICITACAO',sqlerrm; end;
 begin perform public.mrp_avulsa_entregar_conferida_seguro(p,u,'','','','{}',null);
   raise exception 'falhou: cliente antigo entregou lista desatualizada';
 exception when others then assert sqlerrm='LISTA_DESATUALIZADA_RECARREGUE_A_SOLICITACAO',sqlerrm; end;
 r:=public.mrp_avulsa_entregar_conferida_seguro(p,u,'','','','{"D":5,"E":50}',array[4]::bigint[]);
 assert r->>'quantidade_itens'='1';
 assert (select valor_unitario_ref is null and status='RECUSADA' from public.mrp_solicitacoes_avulsas where id=5);
 begin perform public.mrp_avulsa_retirar_item_separado_seguro(p,u,array[4]::bigint[],'Material avariado',1);
   raise exception 'falhou: retirou depois da entrega';
 exception when others then assert sqlerrm='RETIRADA_PERMITIDA_APENAS_ANTES_DA_ENTREGA',sqlerrm; end;
 r:=public.mrp_avulsa_retirar_item_separado_seguro(pu,u,array[6]::bigint[],'Material avariado',1);
 assert r->>'estado'='RECUSADA' and r->>'quantidade_separada'='0';
 assert (select separado_em is not null and entregue_em is null from public.mrp_avulsas_pedidos where id=pu);
 begin perform public.mrp_avulsa_entregar_conferida_seguro(pu,u,'','','','{}',array[6]::bigint[]);
   raise exception 'falhou: entregou uma solicitação totalmente recusada';
 exception when others then assert sqlerrm='PEDIDO_AINDA_NAO_SEPARADO',sqlerrm; end;
end;
$retirada$;
rollback;
