import { createClient } from "jsr:@supabase/supabase-js@2";
import { selectMaterial, selectStockMaterial, availableAfterReservations, displayStatus, type MrpMaterial } from "./catalog.ts";
import { notifyTeams, notifyTeamsTest, type TeamsItem } from "./teams.ts";
import { notificarEmail } from "./email.ts";
import { carregarCustos, type CustoCadastro } from "./custos.ts";
const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, apikey, content-type, x-client-info",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { ...cors, "Content-Type": "application/json" } });
const fail = (message: string, status = 400) => json({ ok: false, error: message }, status);

async function unpackMrp(snapshot: Record<string, unknown>, includeReserved=false): Promise<Map<string, MrpMaterial>> {
  let rows: any[] = Array.isArray(snapshot.mrp_geral) ? snapshot.mrp_geral as any[] : [];
  if (typeof snapshot.compressed_payload === "string" && snapshot.compressed_payload) {
    const encoded = snapshot.compressed_payload;
    const binary = atob(encoded);
    const compressed = Uint8Array.from(binary, c => c.charCodeAt(0));
    const inflated = new Response(new Blob([compressed]).stream().pipeThrough(new DecompressionStream("gzip")));
    const payload = JSON.parse(await inflated.text());
    if (!Array.isArray(payload?.mrp_geral)) throw Error("MRP_COMPACTADO_INVALIDO");
    rows = payload.mrp_geral;
  }
  const result = new Map<string, MrpMaterial>();
  for (const row of rows) {
    const material=includeReserved ? selectStockMaterial(row) : selectMaterial(row);
    if (!material) continue;
    if (result.has(material.codigo)) throw Error("MRP_CODIGO_DUPLICADO:" + material.codigo);
    result.set(material.codigo,material);
  }
  return result;
}


/** Carrega o estoque físico da fotografia MRP na API; nunca aceita saldo do cliente. */
async function materialExcecao(admin:any, codigo:string) {
  const {data:latest,error}=await admin.from("mrp_snapshots")
    .select("id,created_at,mrp_geral,compressed_payload")
    .order("created_at",{ascending:false}).order("id",{ascending:false})
    .limit(1).maybeSingle();
  if(error||!latest)throw Error("FOTOGRAFIA_MRP_INDISPONIVEL");
  const material=(await unpackMrp(latest,true)).get(codigo);
  if(!material)throw Error("MATERIAL_SEM_ESTOQUE_FISICO");
  return {snapshot_id:Number(latest.id),material};
}
/** Rejeita identificadores vazios e textos que apenas adiam a informação obrigatória. */
function identificacaoValida(valor: unknown, minimo = 1): boolean {
  const v = String(valor ?? "").trim().toLowerCase()
    .normalize("NFD").replace(/[\u0300-\u036f]/g, "")
    .replace(/\s+/g, " ");
  if (v.length < minimo) return false;
  const indevidos = new Set([
    "n/a","na","n.a.","nao se aplica","s/n","sem dados","sem informacao",
    "nao informado","nao sei","aguardando","pendente","a definir",
    "a preencher","teste","test","xxx","xxxx","xxxxx",
    "preencher depois","preencher na entrega","a preencher na entrega",
    "sera informado","informar depois",
  ]);
  if (indevidos.has(v)) return false;
  if (/^(a preencher|preencher na entrega|preencher depois|a definir|aguardando|pendente de|informar depois|sera informado|nao informado)([\s\W]|$)/.test(v)) return false;
  if (/^[-_./x\s]+$/.test(v)) return false;
  return true;
}

function codigoMaterial(valor:unknown):string {
  const code=String(valor??"").trim().replace(/\.0$/,"");
  if(!/^\d{1,8}$/.test(code))throw Error("CODIGO_INVALIDO");
  return code.padStart(8,"0");
}

type PendingBatchItem = TeamsItem & { limite: number; valor_unitario: number | null };
async function sendBatchTeams(
  admin: any, pedidoId: string, actingUserId: string, actingRole: string,
): Promise<string> {
  const { data: pedido, error: pedidoError } = await admin.from("mrp_avulsas_pedidos")
    .select("id,solicitante,criado_por,teams_status,teams_tentativas")
    .eq("id", pedidoId).maybeSingle();
  if (pedidoError || !pedido) throw Error("PEDIDO_NAO_ENCONTRADO");
  if (pedido.criado_por !== actingUserId && actingRole !== "ADMIN") {
    throw Error("PEDIDO_ACESSO_NEGADO");
  }
  const status = String(pedido.teams_status || "PENDENTE");
  if (status === "ENVIADO" || status === "ENVIANDO") return status;

  const url = String(Deno.env.get("MRP_TEAMS_WORKFLOW_URL") || "").trim();
  if (!url) {
    await admin.from("mrp_avulsas_pedidos").update({
      teams_status: "NAO_CONFIGURADO", teams_erro: "Integração Teams aguardando configuração."
    }).eq("id", pedidoId).neq("teams_status", "ENVIADO");
    return "NAO_CONFIGURADO";
  }
  const attempts = Number(pedido.teams_tentativas || 0);
  const { data: claimed, error: claimError } = await admin.from("mrp_avulsas_pedidos")
    .update({ teams_status: "ENVIANDO", teams_tentativas: attempts + 1, teams_erro: null })
    .eq("id", pedidoId).eq("teams_status", status)
    .eq("teams_tentativas", attempts).select("id").maybeSingle();
  if (claimError) throw Error("NAO_FOI_POSSIVEL_AGENDAR_NOTIFICACAO");
  if (!claimed) return "ENVIANDO";

  const { data: children, error: childrenError } = await admin
    .from("mrp_solicitacoes_avulsas").select("codigo,descricao,quantidade")
    .eq("pedido_id", pedidoId).order("id", { ascending: true });
  let outcome: { ok: boolean; error?: string };
  if (childrenError || !children?.length) {
    outcome = {ok: false, error: "ITENS_DO_PEDIDO_INDISPONIVEIS"};
  } else {
    outcome = await notifyTeams(url, pedidoId, String(pedido.solicitante),
      children.map((r: any) => ({
        codigo: String(r.codigo), descricao: String(r.descricao),
        quantidade: Number(r.quantidade),
      })));
  }
  const update = outcome.ok
    ? { teams_status: "ENVIADO", teams_enviado_em: new Date().toISOString(), teams_erro: null }
    : { teams_status: "FALHA", teams_erro: String(outcome.error || "FALHA_NO_TEAMS").slice(0, 350) };
  const { error: updateError } = await admin.from("mrp_avulsas_pedidos")
    .update(update).eq("id", pedidoId).eq("teams_status", "ENVIANDO");
  if (updateError) return "FALHA";
  return outcome.ok ? "ENVIADO" : "FALHA";
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response(null, { headers: cors });
  if (req.method !== "POST") return fail("METHOD_NOT_ALLOWED", 405);
  try {
    const url = Deno.env.get("SUPABASE_URL");
    const secret = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    if (!url || !secret) return fail("SERVIDOR_NAO_CONFIGURADO", 500);
    const token = (req.headers.get("authorization") || "").replace(/^Bearer\s+/i, "").trim();
    if (!token) return fail("AUTH_REQUIRED", 401);
    const admin = createClient(url, secret, { auth: { persistSession: false, autoRefreshToken: false } });
    const { data: identity, error: identityError } = await admin.auth.getUser(token);
    if (identityError || !identity?.user?.id) return fail("SESSION_INVALID_OR_EXPIRED", 401);
    const userId = identity.user.id;
    const { data: permission, error: roleError } = await admin.from("user_roles")
      .select("role,nome").eq("user_id", userId).maybeSingle();
    if (roleError || !["ADMIN", "CONSULTA", "OPERADOR"].includes(String(permission?.role || "").toUpperCase())) {
      return fail("MRP_ACCESS_DENIED", 403);
    }
    const role = String(permission?.role || "").toUpperCase();
    const body = await req.json();
    const action = String(body?.action || "").trim();
    const input = body?.payload || {};

    // Modalidade excepcional: request -> aprovação ADMIN -> regularização ERP -> S.A.
    // A autorização normal (DIV positivo) permanece isolada desta trilha.
    if (action==="exception_list") {
      let q=admin.from("mrp_avulsas_excecoes").select(
        "id,snapshot_id,criado_por,solicitante,codigo,descricao,quantidade,justificativa,responsavel_autorizacao_informado,finalidade,psys,cr,aprovador,saldo_fisico_referencia,div_referencia,situacao,autoridade_nome,autorizacao_referencia,projeto_op_impactado,administracao_observacao,decidido_em,regularizacao_referencia,regularizado_em,pedido_id,criado_em"
      );
      if(role==="CONSULTA")q=q.eq("criado_por",userId);
      else if(role!=="ADMIN"&&role!=="OPERADOR")return fail("ACCESS_DENIED",403);
      if(role==="OPERADOR")return json({ok:true,data:{solicitacoes:[]}});
      const {data,error}=await q.order("criado_em",{ascending:false}).limit(300);
      if(error)return fail("EXCECOES_INDISPONIVEIS",500);
      return json({ok:true,data:{solicitacoes:data||[]}});
    }
    if(["exception_lookup","exception_submit","exception_decide","exception_regularize"].includes(action)){
      const code=action==="exception_lookup"||action==="exception_submit"
        ? codigoMaterial(input.codigo) : null;
      if(action==="exception_lookup"){
        if(role!=="CONSULTA")return fail("CONSULTA_REQUIRED",403);
        const {snapshot_id,material}=await materialExcecao(admin,code!);
        return json({ok:true,data:{snapshot_id,...material}});
      }
      if(action==="exception_submit"){
        if(role!=="CONSULTA")return fail("CONSULTA_REQUIRED",403);
        const reqId=String(input.id||"");
        if(!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(reqId))return fail("ID_INVALIDO");
        const qty=Number(input.quantidade);
        if(!Number.isFinite(qty)||qty<=0||Math.abs(qty-Math.round(qty*1000)/1000)>1e-8)
          return fail("QUANTIDADE_INVALIDA");
        const {snapshot_id,material}=await materialExcecao(admin,code!);
        if(qty>material.saldo)return fail("QUANTIDADE_SUPERIOR_ESTOQUE_FISICO",409);
        const emailSolicitante=String(input.solicitante||"").trim().toLowerCase();
        const responsavel=String(input.responsavel_autorizacao||"").trim();
        if(!/^[a-z0-9][a-z0-9._%+-]*[.][a-z0-9._%+-]+@gruposetta[.]com$/.test(emailSolicitante)
            || emailSolicitante.length>180)return fail("EMAIL_SOLICITANTE_INVALIDO",400);
        if(responsavel.length<3||responsavel.length>180)
          return fail("RESPONSAVEL_AUTORIZACAO_OBRIGATORIO",400);
        const {data,error}=await admin.rpc("mrp_excecao_solicitar_identificada_seguro",{
          p_id:reqId,p_snapshot_id:snapshot_id,p_actor:userId,
          p_email:emailSolicitante,
          p_responsavel_autorizacao:responsavel,
          p_codigo:code,p_descricao:material.descricao,p_quantidade:qty,
          p_saldo:material.saldo,p_div:material.div,
          p_justificativa:String(input.justificativa||""),
          p_finalidade:String(input.finalidade||""),
          p_psys:String(input.psys||""),p_cr:String(input.cr||""),
          p_aprovador:String(input.aprovador||""),
        });
        if(error)return fail(error.message,409);
        return json({ok:true,data});
      }
      if(role!=="ADMIN")return fail("ADMIN_REQUIRED",403);
      const reqId=String(input.id||"");
      if(!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(reqId))return fail("ID_INVALIDO");
      const {data:ex,error:exError}=await admin.from("mrp_avulsas_excecoes")
        .select("codigo,situacao").eq("id",reqId).maybeSingle();
      if(exError||!ex)return fail("EXCECAO_NAO_ENCONTRADA",404);
      const stock=(action==="exception_decide"&&input.decisao==="RECUSAR")
        ? {snapshot_id:0,material:{saldo:0}}
        : await materialExcecao(admin,String(ex.codigo));
      if(action==="exception_decide"){
        const {data,error}=await admin.rpc("mrp_excecao_decidir_seguro",{
          p_id:reqId,p_actor:userId,p_decisao:String(input.decisao||""),
          p_autorizador:String(input.autorizador||""),
          p_referencia:String(input.referencia||""),
          p_projeto_op:String(input.projeto_op||""),
          p_observacao:String(input.observacao||""),
          p_snapshot_id:stock.snapshot_id,p_saldo:stock.material.saldo,
        });
        if(error)return fail(error.message,409);
        return json({ok:true,data});
      }
      if(input.confirmacao!==true)return fail("CONFIRMACAO_REGULARIZACAO_OBRIGATORIA");
      const {data,error}=await admin.rpc("mrp_excecao_regularizar_e_criar_seguro",{
        p_id:reqId,p_actor:userId,p_referencia:String(input.documento||""),
        p_snapshot_id:stock.snapshot_id,p_saldo:stock.material.saldo,
      });
      if(error)return fail(error.message,409);
      // A S.A. entra na fila existente; só a partir daqui dispara Teams.
      let teamsStatus="PENDENTE";
      try {teamsStatus=await sendBatchTeams(admin,String(data.pedido_id),userId,role);}
      catch {teamsStatus="FALHA";}
      return json({ok:true,data:{...data,teams_status:teamsStatus}});
    }
    if (action === "email_config_status") {
      if (role !== "ADMIN") return fail("ADMIN_REQUIRED", 403);
      // Nunca retornar o endpoint, sua assinatura, queries ou tokens.
      const configured=String(Deno.env.get("MRP_EMAIL_WORKFLOW_URL")||"").trim();
      return json({ok:true,data:{
        status: configured.startsWith("https://") ? "CONFIGURADO" :
          configured ? "URL_INVALIDA" : "NAO_CONFIGURADO",
        observacao: configured.startsWith("https://")
          ? "Endpoint presente. O envio real ainda precisa ser testado no Outlook."
          : "Falta cadastrar MRP_EMAIL_WORKFLOW_URL nas secrets do Supabase.",
      }});
    }
    if (action === "test_teams") {
      // Ação explícita do administrador, sem reserva ou gravação de materiais.
      if (role !== "ADMIN") return fail("ADMIN_REQUIRED", 403);
      const destination = String(Deno.env.get("MRP_TEAMS_WORKFLOW_URL") || "").trim();
      if (!destination) {
        return json({ ok: true, data: {
          status: "NAO_CONFIGURADO",
          message: "Webhook do Teams não encontrado nas variáveis da função.",
        } });
      }
      const { data: last, error: lastError } = await admin.from("mrp_teams_testes")
        .select("criado_em").eq("user_id", userId)
        .order("criado_em", { ascending: false }).limit(1).maybeSingle();
      if (lastError) return fail("NAO_FOI_POSSIVEL_VALIDAR_LIMITE_DE_TESTE", 500);
      if (last?.criado_em &&
          Date.now() - new Date(last.criado_em).getTime() < 60000) {
        return fail("AGUARDE_60_SEGUNDOS_PARA_REPETIR_O_TESTE", 429);
      }
      const { data: attempt, error: insertError } = await admin
        .from("mrp_teams_testes").insert({ user_id: userId, status: "EM_ANDAMENTO" })
        .select("id").single();
      if (insertError || !attempt) return fail("REGISTRO_TESTE_INDISPONIVEL", 500);
      const actor = String(permission?.nome || "Administrador SETTA");
      const response = await notifyTeamsTest(destination, actor);
      const result = response.ok ? "ACEITO" : "FALHA";
      await admin.from("mrp_teams_testes").update({
        status: result, erro: response.ok ? null : (response.error || "ERRO_NAO_IDENTIFICADO"),
      }).eq("id", attempt.id);
      return json({ ok: true, data: {
        status: result,
        // Não expor URL, query ou token do webhook na resposta.
        error: response.ok ? null : (response.error || "ERRO_NAO_IDENTIFICADO"),
        message: response.ok
          ? "Webhook aceitou o teste. Confirme a chegada no chat do Teams."
          : "Falha no envio de teste. Consulte o código do erro.",
      } });
    }
    if (action === "notify_batch") {
      const id = String(input.pedido_id || "");
      if (!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(id)) return fail("PEDIDO_INVALIDO");
      const status = await sendBatchTeams(admin, id, userId, role);
      return json({ ok: true, data: { pedido_id: id, teams_status: status } });
    }
    if (action === "batch_status") {
      const id = String(input.pedido_id || "");
      if (!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(id)) return fail("PEDIDO_INVALIDO");
      const {data: pedido, error} = await admin.from("mrp_avulsas_pedidos")
        .select("id,criado_por,teams_status").eq("id",id).maybeSingle();
      if (error || !pedido || (pedido.criado_por!==userId && role!=="ADMIN"))
        return fail("PEDIDO_NAO_ENCONTRADO",404);
      return json({ok:true,data:{pedido_id:id,teams_status:pedido.teams_status}});
    }
    if (action === "pedido_regularizar") {
      if (role !== "ADMIN" && role !== "CONSULTA")
        return fail("PERFIL_SEM_PERMISSAO_PARA_REGULARIZAR", 403);
      const pedidoId = String(input.pedido_id || "").trim();
      if (!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(pedidoId))
        return fail("PEDIDO_INVALIDO", 400);
      const cr = String(input.cr || "").trim();
      const aprovador = String(input.aprovador || "").trim();
      const psys = String(input.psys || "").trim();
      // A RPC valida o solicitante, a finalidade e o estado em transação única.
      const {data,error}=await admin.rpc("mrp_avulsa_regularizar_identificacao_seguro",{
        p_pedido_id:pedidoId,p_actor:userId,
        p_cr:cr,p_aprovador:aprovador,p_psys:psys,
      });
      if(error)return fail(error.message,409);
      return json({ok:true,data});
    }
    if (action === "pedido_tratar") {
      if (role !== "OPERADOR") return fail("OPERADOR_REQUIRED",403);
      const pedidoId=String(input.pedido_id||"").trim();
      const acao=String(input.acao||"").toUpperCase();
      const observacao=String(input.observacao||"").trim();
      if(!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(pedidoId))
        return fail("PEDIDO_INVALIDO");
      if(!["SEPARAR","RECUSAR","ENTREGAR","RETIRAR_ITENS"].includes(acao))
        return fail("ACAO_INVALIDA");
      const itensIds=input.itens_ids;
      const totalItensAbertos=input.total_itens_abertos;
      const selecionaItens=acao==="SEPARAR"&&itensIds!==undefined;
      const retiraItens=acao==="RETIRAR_ITENS";
      const confereEntrega=acao==="ENTREGAR"&&itensIds!==undefined;
      const totalItensSeparados=input.total_itens_separados;
      if((selecionaItens||retiraItens||confereEntrega) &&
        (!Array.isArray(itensIds)||itensIds.length<1||itensIds.length>500||
         itensIds.some(id=>!Number.isSafeInteger(id)||id<1)||new Set(itensIds).size!==itensIds.length))
        return fail("ITENS_SELECIONADOS_INVALIDOS");
      if(selecionaItens && (!Number.isSafeInteger(totalItensAbertos)||
        totalItensAbertos<itensIds.length||totalItensAbertos>500))return fail("ITENS_SELECIONADOS_INVALIDOS");
      if(retiraItens){
        if(!Number.isSafeInteger(totalItensSeparados)||totalItensSeparados<itensIds.length||
          totalItensSeparados>500)return fail("ITENS_SELECIONADOS_INVALIDOS");
        if(observacao.length<5||observacao.length>1000)return fail("MOTIVO_RECUSA_OBRIGATORIO_5_A_1000_CARACTERES");
        const retirada=await admin.rpc("mrp_avulsa_retirar_item_separado_seguro",{
          p_pedido_id:pedidoId,p_actor:userId,p_itens:itensIds,p_motivo:observacao,
          p_total_separados:totalItensSeparados,
        });
        if(retirada.error)return fail(retirada.error.message,409);
        return json({ok:true,data:retirada.data});
      }
      // Para pedidos antigos, recuperar o preco da coluna M e gravar no item
      // NA MESMA transacao da entrega; para novos, preservar o preco ja registrado.
      let precosEntrega:Record<string,number>={};
      if(acao==="ENTREGAR"){
        const {data:preItens,error:preErro}=await admin.from("mrp_solicitacoes_avulsas")
          .select("codigo").eq("pedido_id",pedidoId).neq("status","RECUSADA");
        if(preErro)return fail("ITENS_DA_ENTREGA_INDISPONIVEIS",500);
        if(!preItens?.length)return fail("PEDIDO_SEM_MATERIAIS",409);
        try{
          const custosEntrega=await carregarCustos(admin);
          precosEntrega=Object.fromEntries(
            preItens.map((item:{codigo:string})=>[
              String(item.codigo),
              custosEntrega.valorPorCodigo.get(String(item.codigo)) ?? 0,
            ])
          );
        }catch{
          // Regra aprovada: CADASTROS indisponivel / preco nao encontrado = zero.
          precosEntrega=Object.fromEntries(
            preItens.map((item:{codigo:string})=>[String(item.codigo),0])
          );
        }
      }
      // A RPC registra dados da finalidade, custos de itens legados e entrega,
      // tudo atomicamente. Separacao/recusa continuam na RPC operacional.
      const {data,error}=acao==="ENTREGAR"
        ? await admin.rpc("mrp_avulsa_entregar_conferida_seguro",{
            p_pedido_id:pedidoId,p_actor:userId,
            p_psys:String(input.psys||"").trim(),
            p_cr:String(input.cr||"").trim(),
            p_aprovador:String(input.aprovador||"").trim(),
            p_precos:precosEntrega,p_itens:confereEntrega?itensIds:null,
          })
        : selecionaItens ? await admin.rpc("mrp_avulsa_separar_por_item_seguro",{
            p_pedido_id:pedidoId,p_actor:userId,p_itens:itensIds,p_motivo:observacao,p_total_abertos:totalItensAbertos,
          })
        : await admin.rpc("mrp_avulsa_pedido_tratar_seguro",{
            p_pedido_id:pedidoId,p_actor:userId,p_acao:acao,p_obs:observacao,
          });
      if(error)return fail(error.message,409);
      let emailStatus:string|null=null;
      if(acao==="SEPARAR"||acao==="ENTREGAR"){
        try{emailStatus=await notificarEmail(admin,pedidoId,
          acao==="SEPARAR"?"SEPARADA":"ENTREGUE");}
        catch {emailStatus="FALHA";}
      }
      return json({ok:true,data:{...data,email_status:emailStatus}});
    }
    if (action === "garantia_astec_confirmar") {
      if (role !== "ADMIN") return fail("ADMIN_REQUIRED",403);
      const pedidoId=String(input.pedido_id||"").trim();
      const documento=String(input.documento_astec||"").trim();
      if(!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(pedidoId))return fail("PEDIDO_INVALIDO");
      // Documento não é exigido: a confirmação guarda ADMIN e horário no banco.
      const {data,error}=await admin.rpc("mrp_avulsa_garantia_ast_ec_seguro",{
        p_pedido_id:pedidoId,p_actor:userId,p_documento:documento,
      });
      if(error)return fail(error.message,409);
      return json({ok:true,data});
    }
    if (action === "garantia_movimento_final_confirmar") {
      if (role !== "ADMIN") return fail("ADMIN_REQUIRED",403);
      const itemId=Number(input.item_id);
      const documento=String(input.documento_movimento||"").trim();
      if(!Number.isSafeInteger(itemId)||itemId<1)return fail("ITEM_INVALIDO");
      // Documento não é exigido: a confirmação guarda ADMIN e horário no banco.
      const {data,error}=await admin.rpc("mrp_avulsa_garantia_movimento_final_seguro",{
        p_item_id:itemId,p_actor:userId,p_documento:documento,
      });
      if(error)return fail(error.message,409);
      return json({ok:true,data});
    }
    if (action === "conferencia_final_confirmar") {
      if (role !== "ADMIN") return fail("ADMIN_REQUIRED",403);
      const pedidoId=String(input.pedido_id||"").trim();
      const procedimento=String(input.procedimento||"").trim().toUpperCase();
      const documento=String(input.documento_referencia||"").trim();
      const observacao=String(input.observacao||"").trim();
      if(!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(pedidoId))
        return fail("PEDIDO_INVALIDO");
      if(!["EMISSAO_NF","BAIXA","TRANSFERENCIA"].includes(procedimento))
        return fail("PROCEDIMENTO_INVALIDO");
      if(documento.length<1||documento.length>120)
        return fail("NUMERO_DOCUMENTO_OBRIGATORIO");
      if(observacao.length>1000)return fail("OBSERVACAO_MAXIMO_1000_CARACTERES");
      // A confirmação do ADMIN não declara que checkboxes individuais foram
      // conferidos. A RPC grava esses indicadores como false e preserva auditoria.
      const {data,error}=await admin.rpc("mrp_avulsa_conferencia_simples_seguro",{
        p_pedido_id:pedidoId,p_actor:userId,p_procedimento:procedimento,
        p_documento:documento,p_observacao:observacao,
      });
      if(error)return fail(error.message,409);
      return json({ok:true,data});
    }
    if (action === "garantia_resultado") {
      if(role!=="CONSULTA")return fail("CONSULTA_REQUIRED",403);
      const itemId=Number(input.id);
      const resultado=String(input.resultado||"");
      if(!Number.isSafeInteger(itemId)||itemId<1 || !["AGUARDANDO_RETORNO","UTILIZADO","DEVOLVIDO"].includes(resultado))
        return fail("DADOS_DA_GARANTIA_INVALIDOS");
      const {data,error}=await admin.rpc("mrp_avulsa_garantia_resultado_seguro",{
        p_item:itemId,p_actor:userId,p_resultado:resultado,
      });
      if(error)return fail(error.message,409);
      return json({ok:true,data});
    }
    if(action==="email_retry"){
      if(role!=="OPERADOR"&&role!=="ADMIN")return fail("OPERADOR_OU_ADMIN_REQUIRED",403);
      const id=String(input.pedido_id||"");
      const tipo=String(input.tipo||"");
      if(!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(id)||
         !["SEPARADA","ENTREGUE"].includes(tipo))return fail("DADOS_NOTIFICACAO_INVALIDOS");
      const status=await notificarEmail(admin,id,tipo as "SEPARADA"|"ENTREGUE");
      return json({ok:true,data:{pedido_id:id,tipo,email_status:status}});
    }
    if (action === "reject") {
      if (role !== "OPERADOR") return fail("OPERADOR_REQUIRED", 403);
      const id = Number(input.id);
      if (!Number.isSafeInteger(id) || id <= 0) return fail("ID_INVALIDO");
      const motivo = String(input.motivo || "").trim();
      if (motivo.length < 5 || motivo.length > 1000)
        return fail("MOTIVO_RECUSA_OBRIGATORIO_5_A_1000_CARACTERES");
      const { data, error } = await admin.rpc("mrp_avulsa_recusar_seguro", {
        p_id: id, p_actor: userId, p_motivo: motivo,
      });
      if (error) return fail(error.message);
      return json({ ok: true, data });
    }
    if (action === "attend") {
      if (role !== "OPERADOR") return fail("OPERADOR_REQUIRED", 403);
      const id = Number(input.id);
      if (!Number.isSafeInteger(id) || id <= 0) return fail("ID_INVALIDO");
      const { data, error } = await admin.rpc("mrp_avulsa_atender_seguro", {
        p_id: id, p_actor: userId, p_observacao: String(input.observacao || ""),
      });
      if (error) return fail(error.message);
      return json({ ok: true, data });
    }
    if (action==="cost_status") {
      if(role!=="ADMIN")return fail("ADMIN_REQUIRED",403);
      try{
        const fonte=await carregarCustos(admin);
        return json({ok:true,data:{
          status:fonte.status,coluna:fonte.coluna,
          versao:fonte.referencia,codigos_com_valor:fonte.valorPorCodigo.size,
        }});
      }catch{
        return json({ok:true,data:{status:"FONTE_INDISPONIVEL",
          coluna:null,versao:"",codigos_com_valor:0}});
      }
    }
    if (!["list", "create", "create_batch"].includes(action)) return fail("ACAO_INVALIDA");
    // A autorizacao e validada no servidor; ocultar controles nao basta.
    if (action !== "list" && role !== "CONSULTA") return fail("CONSULTA_REQUIRED", 403);
    // Consultas ADMIN/OPERADOR não precisam descompactar o MRP completo nem
    // baixar CADASTROS a cada botão; o histórico tem preços persistidos.
    // Criação e CONSULTA mantêm integralmente a lógica de disponibilidade.
    const historicoLeve=action==="list"&&role!=="CONSULTA";
    let latest:Record<string,any>|null=null;
    let latestError:any=null;
    if(historicoLeve){
      const result=await admin.from("mrp_snapshots")
        .select("id,created_at")
        .order("created_at",{ascending:false}).order("id",{ascending:false})
        .limit(1).maybeSingle();
      latest=result.data;latestError=result.error;
    }else{
      const result=await admin.from("mrp_snapshots")
        .select("id,created_at,mrp_geral,compressed_payload")
        .order("created_at",{ascending:false}).order("id",{ascending:false})
        .limit(1).maybeSingle();
      latest=result.data;latestError=result.error;
    }
    if (latestError) return fail(latestError.message, 500);
    if (!latest) return fail("MRP_AINDA_NAO_SALVO", 409);
    const available:Map<string,MrpMaterial>=historicoLeve
      ? new Map<string,MrpMaterial>() : await unpackMrp(latest);
    // Custos completos só são necessários para consulta/criação de materiais.
    // No painel ADMIN, diagnóstico pode ser solicitado com "cost_status".
    let custos:CustoCadastro={valorPorCodigo:new Map(),coluna:null,referencia:"",
      status:"FONTE_INDISPONIVEL"};
    if(!historicoLeve){
      try{custos=await carregarCustos(admin);}catch{
        // A consulta informa a indisponibilidade; preços gravados são preservados.
      }
      for(const material of available.values()){
        material.valor_unitario=custos.valorPorCodigo.get(material.codigo) ?? 0;
      }
    }
    if (action === "create_batch") {
      const requested = input.itens;
      const solicitante = String(input.solicitante || "").trim().toLowerCase();
      const finalidade = String(input.finalidade || "");
      const psys = String(input.psys || "").trim();
      const cr = String(input.cr || "").trim();
      const aprovador = String(input.aprovador || "").trim();
      const pedidoId = String(input.pedido_id || "").trim();
      if (finalidade === "ACERTO_GERENCIAL" &&
          (!identificacaoValida(cr, 1) || !identificacaoValida(aprovador, 2)))
        return fail("INFORME_CR_E_APROVADOR_VALIDOS", 400);
      if (finalidade === "GARANTIA" && !identificacaoValida(psys, 2))
        return fail("INFORME_OP_GARANTIA_VALIDA", 400);
      if (!Array.isArray(requested) || requested.length < 1 || requested.length > 30)
        return fail("PEDIDO_DEVE_CONTER_1_A_30_MATERIAIS");
      if (!solicitante || solicitante.length > 180) return fail("SOLICITANTE_OBRIGATORIO");
      if (!/^[0-9a-f]{8}-[0-9a-f-]{27,}$/i.test(pedidoId))
        return fail("IDENTIFICADOR_DE_PEDIDO_INVALIDO");
      const selected: PendingBatchItem[] = [];
      const codes = new Set<string>();
      for (const row of requested) {
        const raw = String(row?.codigo ?? "").trim().replace(/\.0$/, "");
        if (!/^\d+$/.test(raw)) return fail("CODIGO_INVALIDO");
        const code = raw.padStart(8, "0");
        if (codes.has(code)) return fail("MATERIAL_DUPLICADO_NO_PEDIDO");
        codes.add(code);
        const material = available.get(code);
        if (!material) return fail("MATERIAL_SEM_SALDO_OU_SOBRA:" + code);
        const quantity = Number(row?.quantidade);
        if (!Number.isFinite(quantity) || quantity <= 0
          || Math.abs(Math.round(quantity * 1000) / 1000 - quantity) > 1e-8)
          return fail("QUANTIDADE_INVALIDA:" + code);
        if (quantity > material.limite + 1e-9)
          return fail("QUANTIDADE_SUPERIOR_AO_LIMITE:" + code);
        selected.push({
          codigo: code, descricao: material.descricao,
          quantidade: quantity, limite: material.limite,
          valor_unitario: material.valor_unitario,
        });
      }
      const { data, error } = await admin.rpc("mrp_avulsa_criar_lote_v2_seguro", {
        p_snapshot_id: latest.id, p_pedido_id: pedidoId,
        p_itens: selected, p_email: solicitante, p_criado_por: userId,
        p_finalidade: finalidade, p_psys: psys, p_cr: cr, p_aprovador: aprovador,
      });
      if (error) return fail(error.message, 409);
      // O pedido já está gravado de forma atômica. Uma falha de Teams não
      // reverte os itens nem repete o lançamento.
      let teamsStatus = String(data?.teams_status || "PENDENTE");
      if (teamsStatus !== "ENVIADO") {
        try { teamsStatus = await sendBatchTeams(admin, pedidoId, userId, role); }
        catch { teamsStatus = "FALHA"; }
      }
      return json({ok:true,data:{...data,teams_status:teamsStatus}});
    }
    if (action === "create") {
      const codeRaw = String(input.codigo || "").trim().replace(/\.0$/, "");
      if (!/^\d+$/.test(codeRaw)) return fail("CODIGO_INVALIDO");
      const code = codeRaw.padStart(8, "0");
      const item = available.get(code);
      if (!item) return fail("MATERIAL_SEM_SALDO_OU_SOBRA_POSITIVA");
      const quantidade = Number(input.quantidade);
      if (!Number.isFinite(quantidade) || quantidade <= 0 || Math.round(quantidade * 1000) / 1000 !== quantidade) {
        return fail("QUANTIDADE_INVALIDA (ATE_3_CASAS_DECIMAIS)");
      }
      const solicitante = String(input.solicitante || "").trim();
      if (!solicitante || solicitante.length > 180) return fail("SOLICITANTE_OBRIGATORIO");
      const { data, error } = await admin.rpc("mrp_avulsa_criar_seguro", {
        p_snapshot_id: latest.id, p_codigo: code, p_descricao: item.descricao,
        // A capacidade física permitida é a menor entre estoque e DIV.
        p_div: item.limite, p_quantidade: quantidade,
        p_solicitante: solicitante, p_criado_por: userId,
      });
      if (error) return fail(error.message);
      return json({ ok: true, data });
    }
    // A reserva considera TODOS os pedidos, inclusive os de outros usuários,
    // independentemente das permissões de visualização do solicitante.
    let ledger:any[]=[];
    if(!historicoLeve){
      const {data,error}=await admin.from("mrp_solicitacoes_avulsas")
        .select("snapshot_id,codigo,quantidade,status")
        .in("status",["ABERTA","ATENDIDA"]).limit(10000);
      if(error)return fail(error.message,500);
      ledger=data||[];
    }

    let query = admin.from("mrp_solicitacoes_avulsas")
      .select("id,pedido_id,snapshot_id,codigo,descricao,quantidade,div_referencia,solicitante,criado_por,criado_em,status,atendido_em,observacao_atendimento,recusado_em,valor_unitario_ref,destino_garantia,destino_garantia_em");
    if(role==="CONSULTA")query=query.eq("criado_por",userId);
    const { data: rows, error: listError } = await query
      .order("criado_em", { ascending: false }).limit(2000);
    if (listError) return fail(listError.message, 500);
    const reserved = new Map<string, number>();
    for (const r of ledger || []) {
      // Baixa lógica apenas quando uma nova fotografia MRP substituir a anterior.
      const consumesDiv = r.status === "ABERTA" ||
        (r.status === "ATENDIDA" && Number(r.snapshot_id) === Number(latest.id));
      if (consumesDiv) {
        reserved.set(String(r.codigo), (reserved.get(String(r.codigo)) || 0) + Number(r.quantidade || 0));
      }
    }
    const materials = [...available.values()].sort((a,b) => a.codigo.localeCompare(b.codigo))
      .map(item => ({
        ...item,
        disponivel: availableAfterReservations(item.limite, reserved.get(item.codigo) || 0),
      }))
      .filter(x => x.disponivel > 0 && x.saldo > 0 && x.div > 0);
    const visibleRows = (rows || []).map((r:any) => ({
      ...r, status_exibicao: displayStatus(r.status),
      valor_ultima_compra_atual: historicoLeve
        ? (r.valor_unitario_ref ?? null)
        : (custos.valorPorCodigo.get(String(r.codigo)) ?? 0),
    }));
    // Cabeçalho de pedidos: número único, finalidade, separação e entrega.
    let pedidosQuery=admin.from("mrp_avulsas_pedidos").select(
      "id,numero,solicitante,criado_por,criado_em,finalidade,psys,cr,aprovador,destino,estado,separado_em,entregue_em,observacao_operador,teams_status,excecao_id"
    );
    if(role==="CONSULTA")pedidosQuery=pedidosQuery.eq("criado_por",userId);
    const {data:pedidos,error:pedidosError}=await pedidosQuery
      .order("criado_em",{ascending:false}).limit(2000);
    if(pedidosError)return fail(pedidosError.message,500);
    const ids=(pedidos||[]).map((p:any)=>p.id);
    // Relatórios apresentam somente status e data para OPERADOR. ADMIN e
    // CONSULTA continuam recebendo dados de garantia necessários ao seu fluxo.
    const garantiaRegularizacoes:any[]=[];
    const conferencias:any[]=[];
    if(ids.length){
      const camposGarantia=role==="OPERADOR"
        ? "item_id,pedido_id,astec_confirmado_em,movimento_final_confirmado_em"
        : "item_id,pedido_id,astec_documento,astec_confirmado_em,movimento_final_tipo,movimento_final_documento,movimento_final_confirmado_em";
      const {data:etapasGarantia,error:erroGarantia}=await admin
        .from("mrp_avulsas_garantia_regularizacoes")
        .select(camposGarantia).in("pedido_id",ids);
      if(erroGarantia)return fail("ETAPAS_GARANTIA_INDISPONIVEIS",500);
      garantiaRegularizacoes.push(...(etapasGarantia||[]));

      // Sempre dentro dos pedidos autorizados: CONSULTA enxerga apenas os seus.
      const camposConferencia=role==="ADMIN"
        ? "pedido_id,procedimento,documento_referencia,observacao,confirmado_por,confirmado_em"
        : "pedido_id,confirmado_em";
      const {data:resultados,error:conferenciaErro}=await admin
        .from("mrp_avulsas_conferencias_finais")
        .select(camposConferencia).in("pedido_id",ids);
      if(conferenciaErro)return fail("CONFERENCIAS_FINAIS_INDISPONIVEIS",500);
      const finalizados=resultados||[];
      if(role==="ADMIN"){
        const responsaveis=[...new Set(finalizados.map((v:any)=>String(v.confirmado_por||"")).filter(Boolean))];
        const nomes=new Map<string,string>();
        if(responsaveis.length){
          const {data:perfis,error:perfisErro}=await admin.from("user_roles")
            .select("user_id,nome").in("user_id",responsaveis);
          if(!perfisErro)for(const perfil of perfis||[]){
            nomes.set(String(perfil.user_id),String(perfil.nome||perfil.user_id));
          }
        }
        conferencias.push(...finalizados.map((v:any)=>({
          ...v,admin_nome:nomes.get(String(v.confirmado_por))||String(v.confirmado_por),
        })));
      }else{
        conferencias.push(...finalizados);
      }
    }
    const avisos:any[]=[];
    if(ids.length){
      const {data,eventos,error:emailError}=await (async ()=>{
        const q=await admin.from("mrp_avulsas_email_eventos")
          .select("pedido_id,tipo,status").in("pedido_id",ids);
        return {data:q.data,eventos:q.data,error:q.error};
      })();
      if(emailError)return fail("NOTIFICACOES_INDISPONIVEIS",500);
      avisos.push(...(eventos||[]));
    }
    return json({ ok: true, data: {
      atendimento_por_item:true, retirada_item_separado:true,
      pedidos:pedidos||[], email_eventos:avisos, conferencias_finais:conferencias,
      garantia_regularizacoes:garantiaRegularizacoes,
      custo_referencia:{status:custos.status,coluna:custos.coluna,
        versao:custos.referencia,codigos_com_valor:custos.valorPorCodigo.size},
      snapshot_id: latest.id, materials: role === "CONSULTA" ? materials : [],
      rows: visibleRows, role, user_id:userId,
    }});
  } catch (e) {
    return fail(String(e instanceof Error ? e.message : e), 500);
  }
});
