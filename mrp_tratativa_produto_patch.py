TRATATIVA_PRODUTO_PATCH = r'''
# =========================================================
# TRATATIVA DE PRODUTOS POR PROJETO
# Chave composta: Projeto + Produto
# RESÍDUO aqui zera somente o material dentro da OP.
# =========================================================

# ---------------------------------------------------------
# HELPERS / PERSISTÊNCIA
# ---------------------------------------------------------
_helpers_anchor = 'def render_tratativa_projetos():\n'
_helpers = r"""
def _produto_key(valor):
    if pd.isna(valor):
        return ""
    txt=str(valor).strip()
    if not txt:
        return ""
    try:
        return str(int(float(txt.replace(",","."))))
    except Exception:
        return re.sub(r"\.0$","",txt)

def _carregar_tratativas_produto_arquivo(uploaded):
    return _ler_carga_tratativas(uploaded,["Projeto","Produto","OBS"],[_projeto_key,_produto_key])

def _mapa_residuos_produto(tratativas):
    # Sem a coluna, somente entradas legadas explícitas do motor usam a regra antiga.
    mapa={}
    estruturado="Quantidade Resíduo" in tratativas.columns
    for _,r in tratativas.iterrows():
        valor=r.get("Quantidade Resíduo") if estruturado else (
            -1 if _texto_normalizado(r.get("OBS"))=="RESIDUO" else None
        )
        if valor is None or pd.isna(valor):
            continue
        quantidade=float(valor)
        if quantidade==-1 or (0<quantidade<float("inf")):
            mapa[(_projeto_key(r["Projeto"]),_produto_key(r["Produto"]))]=quantidade
    return mapa

def _abater_residuos_por_linha(base,mapa,*,excluidas):
    # Um orçamento por Projeto + Produto, consumido pela mesma ordem de demanda do MRP.
    abatimentos=[0.0]*len(base)
    if not mapa:
        return abatimentos
    projetos=base["Projeto"].map(_projeto_key)
    produtos=base["Código"].map(_produto_key)
    quantidades=pd.to_numeric(base["Pendência"],errors="coerce").fillna(0.0)
    candidatos=[
        (pos,(projeto,produto))
        for pos,(projeto,produto,inativa,qtd) in enumerate(zip(projetos,produtos,excluidas,quantidades))
        if not inativa and 0<qtd<float("inf") and (projeto,produto) in mapa
    ]
    if not candidatos:
        return abatimentos
    prioridade=base.iloc[[pos for pos,_ in candidatos]][["Semana","Data CM"]].copy()
    prioridade["_posição"]=[pos for pos,_ in candidatos]
    prioridade["_data"]=pd.to_datetime(prioridade["Data CM"],errors="coerce",dayfirst=True)
    prioridade=prioridade.sort_values(["Semana","_data","_posição"],na_position="last")
    saldo=mapa.copy()
    chaves=dict(candidatos)
    for pos in prioridade["_posição"]:
        chave=chaves[pos]
        pendente=float(quantidades.iloc[pos])
        disponivel=saldo[chave]
        abatido=pendente if disponivel==-1 else min(pendente,disponivel)
        abatimentos[pos]=abatido
        if disponivel!=-1:
            saldo[chave]=max(0.0,disponivel-abatido)
    return abatimentos

def _tratativas_produto_request(method, params=None, payload=None, prefer=None, timeout=30):
    headers=_sb_headers().copy()
    if prefer:
        headers["Prefer"]=prefer
    url=f"{SUPABASE_URL}/rest/v1/mrp_project_product_treatments"
    request_kwargs={"headers":headers,"params":params or {},"timeout":timeout}
    if payload is not None:
        request_kwargs["json"]=payload
    r=requests.request(method,url,**request_kwargs)
    if r.status_code == 401 and _refresh_supabase_session():
        headers=_sb_headers().copy()
        if prefer:
            headers["Prefer"]=prefer
        request_kwargs["headers"]=headers
        r=requests.request(method,url,**request_kwargs)
    r.raise_for_status()
    if not r.text.strip():
        return []
    try:
        return r.json()
    except Exception:
        return []

def _carregar_tratativas_produto_salvas():
    rows=[]
    tamanho=500
    while True:
        lote=_tratativas_produto_request(
            "GET",
            params={
                "select":"projeto,produto,obs,residuo_quantidade,updated_at,updated_by",
                "order":"projeto.asc,produto.asc","limit":str(tamanho),"offset":str(len(rows)),
            },timeout=20,
        )
        if not isinstance(lote,list):
            raise RuntimeError("Resposta inválida ao ler as tratativas de produtos.")
        rows.extend(lote)
        if len(lote)<tamanho:
            break
    if not rows:
        return pd.DataFrame(columns=["Projeto","Produto","OBS","Quantidade Resíduo","Atualizado em","Atualizado por"])
    out=pd.DataFrame(rows)
    for c in ["projeto","produto","obs","residuo_quantidade","updated_at","updated_by"]:
        if c not in out.columns:
            out[c]=""
    out["Projeto"]=out["projeto"].map(_projeto_key)
    out["Produto"]=out["produto"].map(_produto_key)
    out["OBS"]=out["obs"].fillna("").astype(str).str.strip()
    _dt=pd.to_datetime(out["updated_at"],errors="coerce",utc=True)
    _dt=_dt.dt.tz_convert("America/Sao_Paulo")
    out["Atualizado em"]=_dt.dt.strftime("%d/%m/%Y %H:%M").fillna("")
    out["Atualizado por"]=out["updated_by"].fillna("").astype(str)
    out["Quantidade Resíduo"]=pd.to_numeric(out["residuo_quantidade"],errors="coerce")
    out=out[out["OBS"].ne("")|out["Quantidade Resíduo"].notna()]
    out=out.sort_values("updated_at",ascending=False,kind="stable")
    return out[["Projeto","Produto","OBS","Quantidade Resíduo","Atualizado em","Atualizado por"]].drop_duplicates(["Projeto","Produto"],keep="first").reset_index(drop=True)

def _salvar_tratativas_produto_db(df):
    if st.session_state.get("auth_role")!="ADMIN":
        raise PermissionError("Somente usuários ADMIN podem alterar tratativas de produtos.")
    if df is None or df.empty:
        return 0
    base=df[["Projeto","Produto","OBS"]].copy()
    base["Projeto"]=base["Projeto"].map(_projeto_key)
    base["Produto"]=base["Produto"].map(_produto_key)
    base["OBS"]=base["OBS"].fillna("").astype(str).str.strip()
    base=base[base["Projeto"].ne("") & base["Produto"].ne("")].drop_duplicates(["Projeto","Produto"],keep="last")
    usuario=str(st.session_state.get("auth_nome") or st.session_state.get("auth_email") or "")
    agora=pd.Timestamp.utcnow().isoformat()

    remover=base[base["OBS"].eq("")]
    for _,r in remover.iterrows():
        _tratativas_produto_request(
            "PATCH",
            params={"projeto":f"eq.{r['Projeto']}","produto":f"eq.{r['Produto']}"},
            payload={"obs":"","updated_at":agora,"updated_by":usuario},
            prefer="return=minimal",
        )

    gravar=base[base["OBS"].ne("")]
    if len(gravar):
        payload=[
            {
                "projeto":str(r["Projeto"]),
                "produto":str(r["Produto"]),
                "obs":str(r["OBS"]),
                "updated_at":agora,
                "updated_by":usuario,
            }
            for _,r in gravar.iterrows()
        ]
        _tratativas_produto_request(
            "POST",
            params={"on_conflict":"projeto,produto"},
            payload=payload,
            prefer="resolution=merge-duplicates,return=representation",
        )
    return len(base)

def _validar_quantidade_residuo_produto(projeto,produto,quantidade,pendencias=None):
    from decimal import Decimal, InvalidOperation
    projeto,produto=_projeto_key(projeto),_produto_key(produto)
    if not projeto or not produto:
        raise ValueError("Informe o projeto e o código do material.")
    try:
        valor=Decimal(str(quantidade).strip().replace(",","."))
    except InvalidOperation as exc:
        raise ValueError("Informe uma quantidade válida. Exemplo: 2,5.") from exc
    if not valor.is_finite() or valor<=0:
        raise ValueError("Informe uma quantidade maior que zero.")
    if pendencias is None:
        candidatos=rg_mrp[
            rg_mrp["Projeto"].map(_projeto_key).eq(projeto)
            & rg_mrp["Código"].map(_produto_key).eq(produto)
            & ~rg_mrp["Condição"].map(_texto_normalizado).isin({"CANCELADO","SUSPENSO"})
        ]
        total=pd.to_numeric(candidatos["Pendência"],errors="coerce").clip(lower=0).sum()
    else:
        total=pendencias.get((projeto,produto),0)
    if valor>Decimal(str(total)):
        raise ValueError(f"A quantidade não pode exceder a pendência atual ({total:g}).")
    return projeto,produto,valor

def _invalidar_cache_residuo_produto():
    _mrp_read_cache_this_run.pop("produtos",None)
    try:
        _mrp_original_load_products.clear()
    except AttributeError:
        pass
    st.session_state.pop("_mrp_compute_cache",None)
    st.session_state.pop("_mrp_fast_next_check",None)

def _ler_residuos_produto_lote(texto):
    linhas=[]
    for numero,linha in enumerate(str(texto or "").splitlines(),1):
        if not linha.strip():
            continue
        campos=re.split(r"\s*;\s*" if ";" in linha else r"\t+" if "\t" in linha else r"\s+",linha.strip(),maxsplit=2)
        if len(campos)==3 and not linhas and _texto_normalizado(campos[0]) in {"PROJETO","OP"} and _texto_normalizado(campos[1]) in {"PRODUTO","CODIGO","CODIGO DO MATERIAL","MATERIAL"} and _texto_normalizado(campos[2]).startswith(("QUANTIDADE","QTD")):
            continue
        if len(campos)!=3:
            raise ValueError(f"Linha {numero}: informe Projeto, Produto e Quantidade, separados por tabulação, ponto e vírgula ou espaço.")
        linhas.append((numero,*(c.strip() for c in campos)))
    if not linhas:
        raise ValueError("Cole pelo menos uma linha com Projeto, Produto e Quantidade.")
    if len(linhas)>500:
        raise ValueError("Use até 500 linhas por lançamento de classificações.")
    return linhas

def _salvar_classificacoes_residuo_lote(texto):
    if st.session_state.get("auth_role")!="ADMIN":
        raise PermissionError("Somente ADMIN pode alterar classificações.")
    usuario=str(st.session_state.get("auth_nome") or st.session_state.get("auth_email") or "")
    agora=pd.Timestamp.utcnow().isoformat()
    payload=[]
    chaves=set()
    erros=[]
    linhas=_ler_residuos_produto_lote(texto)
    # Agrupa a demanda uma vez em vez de percorrer toda a base por linha.
    ativos=rg_mrp[~rg_mrp["Condição"].map(_texto_normalizado).isin({"CANCELADO","SUSPENSO"})]
    pendencias=pd.to_numeric(ativos["Pendência"],errors="coerce").clip(lower=0).groupby(
        [ativos["Projeto"].map(_projeto_key),ativos["Código"].map(_produto_key)]
    ).sum().to_dict()
    for numero,projeto,produto,quantidade in linhas:
        try:
            projeto,produto,valor=_validar_quantidade_residuo_produto(projeto,produto,quantidade,pendencias)
            chave=(projeto,produto)
            if chave in chaves:
                raise ValueError("Projeto e material repetidos no lote.")
            chaves.add(chave)
            payload.append({"projeto":projeto,"produto":produto,"residuo_quantidade":str(valor),"updated_at":agora,"updated_by":usuario})
        except ValueError as erro:
            erros.append(f"Linha {numero} ({projeto} · {produto}): {erro}")
    if erros:
        raise ValueError("Nenhuma classificação gravada. Corrija:\n"+"\n".join(erros))
    # Uma solicitação PostgREST = uma transação. 'obs' não é coluna da
    # operação: INSERT usa o DEFAULT vazio do banco; UPDATE não altera OBS,
    # inclusive se outra sessão a atualizar imediatamente antes do lote.
    resposta=_tratativas_produto_request(
        "POST",
        params={"on_conflict":"projeto,produto","columns":"projeto,produto,residuo_quantidade,updated_at,updated_by"},
        payload=payload,
        prefer="resolution=merge-duplicates,missing=default,return=representation",
    )
    _invalidar_cache_residuo_produto()
    if not isinstance(resposta,list) or len(resposta)!=len(payload):
        raise RuntimeError("O retorno não confirmou todas as classificações. Confira os registros salvos antes de reenviar.")
    from decimal import Decimal
    esperadas={(r["projeto"],r["produto"]):Decimal(r["residuo_quantidade"]) for r in payload}
    try:
        recebidas={(_projeto_key(r.get("projeto")),_produto_key(r.get("produto"))):Decimal(str(r.get("residuo_quantidade"))) for r in resposta}
    except (ArithmeticError,AttributeError,TypeError,ValueError) as erro:
        raise RuntimeError("O retorno não confirmou as quantidades. Confira os registros salvos antes de reenviar.") from erro
    if recebidas!=esperadas:
        raise RuntimeError("O retorno diverge das classificações solicitadas. Confira os registros salvos antes de reenviar.")
    return len(payload)

def _salvar_classificacao_residuo_produto(projeto,produto,quantidade):
    if st.session_state.get("auth_role")!="ADMIN":
        raise PermissionError("Somente ADMIN pode alterar classificações.")
    projeto,produto=_projeto_key(projeto),_produto_key(produto)
    if not projeto or not produto:
        raise ValueError("Informe o projeto e o código do material.")
    usuario=str(st.session_state.get("auth_nome") or st.session_state.get("auth_email") or "")
    agora=pd.Timestamp.utcnow().isoformat()
    payload={"updated_at":agora,"updated_by":usuario}
    if quantidade is None:
        resposta=_tratativas_produto_request(
            "PATCH",params={"projeto":f"eq.{projeto}","produto":f"eq.{produto}"},
            payload={**payload,"residuo_quantidade":None},prefer="return=representation",
        )
    else:
        projeto,produto,valor=_validar_quantidade_residuo_produto(projeto,produto,quantidade)
        filtros={"projeto":f"eq.{projeto}","produto":f"eq.{produto}"}
        campos={**payload,"residuo_quantidade":str(valor)}
        # PATCH altera só a quantidade de uma linha existente. Se for a
        # primeira classificação, INSERT não sobrescreve uma OBS concorrente.
        resposta=_tratativas_produto_request("PATCH",params=filtros,payload=campos,prefer="return=representation")
        if resposta==[]:
            resposta=_tratativas_produto_request(
                "POST",params={"on_conflict":"projeto,produto"},
                payload={**campos,"projeto":projeto,"produto":produto,"obs":""},
                prefer="resolution=ignore-duplicates,return=representation",
            )
            if resposta==[]:
                resposta=_tratativas_produto_request("PATCH",params=filtros,payload=campos,prefer="return=representation")
    if not isinstance(resposta,list) or len(resposta)!=1:
        raise RuntimeError("A alteração não foi confirmada no banco.")
    _invalidar_cache_residuo_produto()

def _render_classificacao_residuo_produto(salvas):
    if st.session_state.get("auth_role")!="ADMIN":
        return
    # Mantém o painel aberto no rerun de salvamento e não obriga o usuário
    # a esperar/reabrir a aba a cada item. O lote atualiza o MRP uma única vez.
    with st.expander("CLASSIFICAÇÃO DE RESÍDUO POR QUANTIDADE",expanded=True):
        st.caption("Informe uma classificação individual ou cole várias linhas de uma vez. A quantidade informada substitui a classificação anterior do mesmo projeto/material; não soma.")
        versao=st.session_state.get("_residuo_produto_form_versao",0)
        with st.form(f"form_residuo_quantidade_{versao}",border=False):
            c1,c2,c3=st.columns(3)
            projeto=c1.text_input("Projeto")
            produto=c2.text_input("Código do material")
            quantidade=c3.text_input("Quantidade de resíduo",placeholder="Ex.: 2,5")
            salvar=st.form_submit_button("SALVAR CLASSIFICAÇÃO",type="primary")
        if salvar:
            try:
                _salvar_classificacao_residuo_produto(projeto,produto,quantidade)
            except Exception as erro:
                st.error(str(erro))
            else:
                st.session_state["_residuo_produto_form_versao"]=versao+1
                st.session_state["_mrp_sidebar_page"]="TRATATIVA DE PROJETOS"
                st.session_state["_residuo_produto_resultado"]="Classificação salva. O saldo restante continua no MRP."
                st.rerun()
        with st.form(f"form_residuo_quantidade_lote_{versao}",border=False):
            lote=st.text_area(
                "Classificações em lote (Projeto | Produto | Quantidade)",
                placeholder="26000001001\t00000001\t3",
                help="Cole três colunas do Excel, uma linha por material. Também aceita ponto e vírgula ou espaços; quantidade decimal como 2,5.",
                height=145,
            )
            salvar_lote=st.form_submit_button("SALVAR CLASSIFICAÇÕES EM LOTE",type="primary")
        if salvar_lote:
            try:
                total=_salvar_classificacoes_residuo_lote(lote)
            except Exception as erro:
                st.error(str(erro))
            else:
                st.session_state["_residuo_produto_form_versao"]=versao+1
                st.session_state["_mrp_sidebar_page"]="TRATATIVA DE PROJETOS"
                st.session_state["_residuo_produto_resultado"]=f"{total} classificação(ões) salva(s) em lote. O saldo restante continua no MRP."
                st.rerun()
        ativas=salvas[salvas["Quantidade Resíduo"].notna()]
        if not ativas.empty:
            opcoes={
                (_projeto_key(r["Projeto"]),_produto_key(r["Produto"])):(
                    "Integral (legado)" if r["Quantidade Resíduo"]==-1 else f'{r["Quantidade Resíduo"]:g} na unidade da demanda'
                ) for _,r in ativas.iterrows()
            }
            with st.form("form_remover_residuo",border=False):
                escolha=st.selectbox("Material classificado",list(opcoes),format_func=lambda chave:f"{chave[0]} · {chave[1]} · {opcoes[chave]}")
                remover=st.form_submit_button("REMOVER CLASSIFICAÇÃO")
            if remover:
                try:
                    _salvar_classificacao_residuo_produto(*escolha,None)
                except Exception as erro:
                    st.error(str(erro))
                else:
                    st.session_state["_mrp_sidebar_page"]="TRATATIVA DE PROJETOS"
                    st.session_state["_residuo_produto_resultado"]="Classificação removida. A demanda volta ao cálculo do MRP."
                    st.rerun()

def render_tratativa_produtos():
    st.markdown("### Tratativa de Produtos por Projeto")
    if resultado:=st.session_state.pop("_residuo_produto_resultado",None):
        st.success(resultado)
    st.caption("A quantidade classificada é abatida da pendência do material na OP. A observação não altera a demanda.")

    if st.session_state.get("auth_role")=="ADMIN":
        modelo=pd.DataFrame({"Projeto":["EXEMPLO"],"Produto":["00000001"],"OBS":["RESÍDUO"]})
        c1,c2=st.columns([1,1])
        with c1:
            st.download_button(
                "BAIXAR MODELO — PRODUTO",
                excel_bytes({"Tratativas_Produtos":modelo}),
                "Modelo_Tratativa_Produtos_Projeto.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                key="download_modelo_tratativas_produto",
            )
        with c2:
            uploaded=st.file_uploader(
                "Subir tratativa por produto",
                type=["xlsx","xlsm","csv"],
                key="tratativa_produto_upload",
                help="Use as colunas Projeto, Produto e OBS. OBS em branco remove a tratativa desse produto no projeto.",
            )

        if uploaded is not None:
            try:
                carga=_carregar_tratativas_produto_arquivo(uploaded)
                sig=hashlib.sha256(uploaded.getvalue()).hexdigest()
                if st.session_state.get("_tratativa_produto_upload_saved_sig")!=sig:
                    total=_salvar_tratativas_produto_db(carga)
                    st.session_state["_tratativa_produto_upload_saved_sig"]=sig
                    st.success(f"{total} tratativa(s) de produto processada(s) e salva(s) no banco.")
                    st.rerun()
            except Exception as e:
                st.error(f"Não foi possível salvar a carga de tratativas por produto: {e}")

    try:
        salvas=_carregar_tratativas_produto_salvas()
    except Exception as e:
        st.error(f"Não foi possível carregar as tratativas de produtos salvas: {e}")
        return

    _render_classificacao_residuo_produto(salvas)
    if salvas.empty:
        st.info("Nenhuma tratativa por produto está salva no momento.")
        return

    atualizadores=sorted([x for x in salvas["Atualizado por"].fillna("").astype(str).unique().tolist() if x])
    with st.form("tratativa_produto_filtros",border=False):
        c1,c2,c3,c4=st.columns(4)
        projeto_filtro=c1.text_input("Projeto",key="trat_prod_projeto",placeholder="Digite o projeto")
        produto_filtro=c2.text_input("Produto",key="trat_prod_produto",placeholder="Digite o código")
        obs_filtro=c3.text_input("OBS / Tratativa",key="trat_prod_obs",placeholder="Ex.: RESÍDUO")
        atualizado_filtro=c4.selectbox("Atualizado por",["Todos"]+atualizadores,key="trat_prod_atualizado")
        _bp,_bl=st.columns([8,1])
        with _bp:
            st.form_submit_button("INICIAR PESQUISA",use_container_width=True,type="primary")
        with _bl:
            st.form_submit_button(
                "LIMPAR",
                use_container_width=True,
                type="secondary",
                on_click=_limpar_filtros_mrp,
                args=("trat_prod_projeto","trat_prod_produto","trat_prod_obs","trat_prod_atualizado"),
            )

    filtradas=salvas.copy()
    if projeto_filtro:
        filtradas=filtradas[filtradas["Projeto"].astype(str).str.contains(projeto_filtro.strip(),case=False,na=False)]
    if produto_filtro:
        filtradas=filtradas[filtradas["Produto"].astype(str).str.contains(produto_filtro.strip(),case=False,na=False)]
    if obs_filtro:
        filtradas=filtradas[filtradas["OBS"].astype(str).str.contains(obs_filtro.strip(),case=False,na=False)]
    if atualizado_filtro!="Todos":
        filtradas=filtradas[filtradas["Atualizado por"].astype(str).eq(atualizado_filtro)]

    exibicao=filtradas.copy()
    _rotulo_legado=exibicao["Quantidade Resíduo"].isna() & exibicao["OBS"].map(_texto_normalizado).eq("RESIDUO")
    exibicao.loc[_rotulo_legado,"OBS"]="Classificação anterior removida"
    exibicao["Quantidade Resíduo"]=exibicao["Quantidade Resíduo"].map(lambda q:"" if pd.isna(q) else ("Integral (legado)" if q==-1 else f"{q:g}"))
    st.dataframe(exibicao,use_container_width=True,hide_index=True)
    st.caption(f"{len(filtradas)} de {len(salvas)} tratativa(s) por produto exibida(s).")
"""
if _helpers_anchor not in _source:
    raise RuntimeError("Função de Tratativa de Projetos não encontrada para incluir tratamento por produto.")
_source = _source.replace(_helpers_anchor, _helpers + "\n" + _helpers_anchor, 1)

# Exibe a área de produto ao final da aba de Tratativa de Projetos.
_project_ui_end = '        st.caption(f"{len(filtradas)} de {len(salvas)} tratativa(s) exibida(s). Para alterar uma observação, envie novamente o mesmo projeto com a nova OBS. Para remover, envie o projeto com a OBS em branco.")\n'
_project_ui_new = _project_ui_end + '    st.divider()\n    render_tratativa_produtos()\n'
if _project_ui_end not in _source:
    raise RuntimeError("Fim da interface de Tratativa de Projetos não encontrado.")
_source = _source.replace(_project_ui_end, _project_ui_new, 1)

# ---------------------------------------------------------
# DEMANDA GERAL / PROJEÇÃO — EXCLUI SOMENTE O ITEM TRATADO
# ---------------------------------------------------------
_general_anchor = 'rg_mrp_efetivo["OBS Tratativa"]=rg_mrp_efetivo["Projeto"].map(_tratativa_demanda_map).fillna("")\n'
_general_insert = r"""rg_mrp_efetivo["OBS Tratativa"]=rg_mrp_efetivo["Projeto"].map(_tratativa_demanda_map).fillna("")
try:
    _tratativas_produto_demanda=_carregar_tratativas_produto_salvas()
except Exception as _trat_prod_geral_err:
    st.error(f"Não foi possível carregar as tratativas por produto para cálculo da Demanda Geral: {_trat_prod_geral_err}")
    st.stop()
_tratativa_produto_demanda_map={
    (_projeto_key(r["Projeto"]),_produto_key(r["Produto"])):str(r["OBS"] or "")
    for _,r in _tratativas_produto_demanda.iterrows()
} if len(_tratativas_produto_demanda) else {}
rg_mrp_efetivo["_ProdutoChave"]=rg_mrp_efetivo["Código"].map(_produto_key)
rg_mrp_efetivo["OBS Tratativa Produto"]=[
    _tratativa_produto_demanda_map.get((_projeto_key(p),_produto_key(c)),"")
    for p,c in zip(rg_mrp_efetivo["Projeto"],rg_mrp_efetivo["_ProdutoChave"])
]
"""
if _general_anchor not in _source:
    raise RuntimeError("Mapa de tratativa da Demanda Geral não encontrado.")
_source = _source.replace(_general_anchor, _general_insert, 1)

_general_zero_old = 'rg_mrp_efetivo.loc[_condicao_desconsiderada|_residuo_desconsiderado,"Pendência"]=0.0'
_general_zero_new = """_produto_residuos=_mapa_residuos_produto(_tratativas_produto_demanda)
_residuos_por_linha=_abater_residuos_por_linha(
    rg_mrp_efetivo,_produto_residuos,
    excluidas=_condicao_desconsiderada|_residuo_desconsiderado|rg_mrp_efetivo["Código"].isin(codigos_ii),
)
rg_mrp_efetivo["Pendência"]=rg_mrp_efetivo["Pendência"]-_residuos_por_linha
rg_mrp_efetivo.loc[_condicao_desconsiderada|_residuo_desconsiderado,"Pendência"]=0.0"""
if _general_zero_old not in _source:
    raise RuntimeError("Regra de zeragem da Demanda Geral não encontrada.")
_source = _source.replace(_general_zero_old, _general_zero_new, 1)

# ---------------------------------------------------------
# DEMANDA POR PROJETO — CARREGA E APLICA PROJETO + PRODUTO
# ---------------------------------------------------------
_projeto_residuo_base_old = 'demanda_projeto_base=rg_mrp[(~rg_mrp["Código"].isin(codigos_ii))&rg_mrp["Pendência"].ne(0)].copy()\ndemanda_projeto_base=demanda_projeto_base[["Projeto","Código","Pendência","Semana","Data CM","Condição","Vinculação da Data"]]'
_projeto_residuo_base_new = '_linhas_demanda=(~rg_mrp["Código"].isin(codigos_ii))&rg_mrp["Pendência"].ne(0)\ndemanda_projeto_base=rg_mrp.assign(**{"Resíduo Produto Abatido":_residuos_por_linha}).loc[_linhas_demanda].copy()\ndemanda_projeto_base=demanda_projeto_base[["Projeto","Código","Pendência","Semana","Data CM","Condição","Vinculação da Data","Resíduo Produto Abatido"]]'
if _source.count(_projeto_residuo_base_old)!=1:
    raise RuntimeError("Não foi possível vincular o abate de resíduo às linhas originais.")
_source=_source.replace(_projeto_residuo_base_old,_projeto_residuo_base_new,1)
_project_map_anchor = 'tratativa_map=tratativas_projeto.set_index("Projeto")["OBS"].to_dict() if len(tratativas_projeto) else {}\n'
_project_map_new = r"""tratativa_map=tratativas_projeto.set_index("Projeto")["OBS"].to_dict() if len(tratativas_projeto) else {}
try:
    tratativas_produto=_carregar_tratativas_produto_salvas()
except Exception as e:
    st.error(f"Não foi possível carregar as tratativas por produto salvas: {e}")
    st.stop()
tratativa_produto_map={
    (_projeto_key(r["Projeto"]),_produto_key(r["Produto"])):str(r["OBS"] or "")
    for _,r in tratativas_produto.iterrows()
} if len(tratativas_produto) else {}
"""
if _project_map_anchor not in _source:
    raise RuntimeError("Mapa de Tratativa de Projetos não encontrado para inclusão dos produtos.")
_source = _source.replace(_project_map_anchor, _project_map_new, 1)

_base_obs_anchor = 'demanda_projeto_base["OBS Tratativa"]=demanda_projeto_base["Projeto"].map(tratativa_map).fillna("")\n'
_base_obs_new = r"""demanda_projeto_base["OBS Tratativa"]=demanda_projeto_base["Projeto"].map(tratativa_map).fillna("")
demanda_projeto_base["_ProdutoChave"]=demanda_projeto_base["Produto"].map(_produto_key)
demanda_projeto_base["OBS Tratativa Produto"]=[
    tratativa_produto_map.get((_projeto_key(p),_produto_key(c)),"")
    for p,c in zip(demanda_projeto_base["Projeto"],demanda_projeto_base["_ProdutoChave"])
]
"""
if _base_obs_anchor not in _source:
    raise RuntimeError("OBS da Tratativa de Projetos não encontrada para inclusão do produto.")
_source = _source.replace(_base_obs_anchor, _base_obs_new, 1)

# Resumo: mantém OBS do projeto e identifica claramente a tratativa do produto.
_resumo_anchor = r"""    obs=str(row.get("OBS Tratativa","") or "").strip()
    if obs:
        partes.append("RESÍDUO" if _texto_normalizado(obs)=="RESIDUO" else obs)
    return " | ".join(partes)
"""
_resumo_new = r"""    obs=str(row.get("OBS Tratativa","") or "").strip()
    if obs:
        partes.append("RESÍDUO" if _texto_normalizado(obs)=="RESIDUO" else obs)
    obs_produto=str(row.get("OBS Tratativa Produto","") or "").strip()
    # O marcador legado é rótulo, não uma observação de negócio.
    # A classificação efetiva já é mostrada pelo abatimento numérico.
    if obs_produto and _texto_normalizado(obs_produto)!="RESIDUO":
        partes.append(f"OBS PRODUTO: {obs_produto}")
    abatido=float(row.get("Resíduo Produto Abatido",0.0))
    if abatido>1e-9:
        partes.append(f"RESÍDUO PRODUTO: {abatido:g}")
    return " | ".join(partes)
"""
if _resumo_anchor not in _source:
    raise RuntimeError("Resumo da Demanda por Projeto não encontrado para tratativa por produto.")
_source = _source.replace(_resumo_anchor, _resumo_new, 1)

_zero_project_old = 'residuo_zerar=demanda_projeto_base["OBS Tratativa"].map(_texto_normalizado).eq("RESIDUO")\ndemanda_projeto_base.loc[cond_zerar|residuo_zerar,"Necessidade"]=0.0'
_zero_project_new = 'residuo_zerar=demanda_projeto_base["OBS Tratativa"].map(_texto_normalizado).eq("RESIDUO")\ndemanda_projeto_base["Necessidade"]=demanda_projeto_base["Necessidade"]-demanda_projeto_base["Resíduo Produto Abatido"]\ndemanda_projeto_base.loc[cond_zerar|residuo_zerar,"Necessidade"]=0.0'
if _zero_project_old not in _source:
    raise RuntimeError("Regra de zeragem da Demanda por Projeto não encontrada.")
_source = _source.replace(_zero_project_old, _zero_project_new, 1)

# Ação: diferencia resíduo do projeto inteiro de resíduo apenas do produto.
_action_obs_old = '            obs_norm=_texto_normalizado(r.get("OBS Tratativa",""))\n'
_action_obs_new = '            obs_norm=_texto_normalizado(r.get("OBS Tratativa",""))\n            residuo_produto_abatido=float(r.get("Resíduo Produto Abatido",0.0))\n'
if _action_obs_old not in _source:
    raise RuntimeError("Leitura da OBS de projeto não encontrada no cálculo da demanda.")
_source = _source.replace(_action_obs_old, _action_obs_new, 1)

_action_old = r"""            if necessidade<=1e-9 and pendencia_original>1e-9 and obs_norm=="RESIDUO":
                acoes=[f"RESÍDUO {pendencia_original:g}"]
                semana_atendimento="N/A"
            elif necessidade<=1e-9 and pendencia_original>1e-9 and cond in {"CANCELADO","SUSPENSO"}:
"""
_action_new = r"""            if necessidade<=1e-9 and pendencia_original>1e-9 and obs_norm=="RESIDUO":
                acoes=[f"RESÍDUO {pendencia_original:g}"]
                semana_atendimento="N/A"
            elif necessidade<=1e-9 and residuo_produto_abatido>1e-9:
                acoes=[f"RESÍDUO PRODUTO {residuo_produto_abatido:g}"]
                semana_atendimento="N/A"
            elif necessidade<=1e-9 and pendencia_original>1e-9 and cond in {"CANCELADO","SUSPENSO"}:
"""
if _action_old not in _source:
    raise RuntimeError("Regra de ação RESÍDUO não encontrada para diferenciar produto.")
_source = _source.replace(_action_old, _action_new, 1)

# ---------------------------------------------------------
# SNAPSHOT / EXPORTAÇÃO — CONSIDERA ALTERAÇÃO POR PRODUTO
# ---------------------------------------------------------
_hash_old = ' + json.dumps(tratativas_projeto[["Projeto","OBS"]].sort_values("Projeto").to_dict("records"),ensure_ascii=False,sort_keys=True).encode("utf-8")'
_hash_new = _hash_old + ' + tratativas_produto.reindex(columns=["Projeto","Produto","OBS","Quantidade Resíduo"]).sort_values(["Projeto","Produto"]).to_json(orient="records",force_ascii=False).encode("utf-8")'
if _hash_old not in _source:
    raise RuntimeError("Hash das tratativas não encontrado para incluir tratamento por produto.")
_source = _source.replace(_hash_old, _hash_new, 1)

_export_old = '"Tratativas_Projetos":tratativas_projeto,"Compra_MRP"'
_export_new = '"Tratativas_Projetos":tratativas_projeto,"Tratativas_Produtos":tratativas_produto,"Compra_MRP"'
if _export_old not in _source:
    raise RuntimeError("Exportação das tratativas não encontrada para incluir produtos.")
_source = _source.replace(_export_old, _export_new, 1)
'''
