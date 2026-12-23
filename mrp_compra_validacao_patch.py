VALIDACAO_COMPRA_PATCH = r"""
# MRP | COMPRA: previa, exclusoes recuperaveis, lead time e CSV Protheus.
def _compra_replace(old, new, label, count=1):
    global _source
    if _source.count(old) < count:
        raise RuntimeError(f"Compra MRP: local nao encontrado: {label}")
    _source = _source.replace(old, new, count)

# AL = 38a coluna da planilha CADASTROS (indice 37).
# Mesmo criterio no carregamento manual e na Central de Dados.
_cad_old = '    cad=cad[_cad_ok].copy()'
_cad_new = '''    _col_entrega = (
        _cad_raw.iloc[:, 37] if _cad_raw.shape[1] > 37
        else next(
            (_cad_raw[col] for col in _cad_raw.columns
             if str(col).strip().upper() == "ENTREGA"),
            pd.Series(0, index=_cad_raw.index),
        )
    )
    _texto_entrega = _col_entrega.fillna("").astype(str).str.replace(",", ".", regex=False)
    _numero_entrega = _texto_entrega.str.extract(r"^\\s*(\\d+(?:\\.\\d+)?)", expand=False)
    cad["Lead Time (dias)"] = pd.to_numeric(_numero_entrega, errors="coerce").fillna(0).clip(lower=0)
    cad=cad[_cad_ok].copy()'''
# Ha dois carregadores: planilha local e Central de Dados.
if _source.count(_cad_old) != 2:
    raise RuntimeError("Compra MRP: os dois carregadores de CADASTROS nao foram encontrados.")
_source = _source.replace(_cad_old, _cad_new)

_compra_replace(
    'cols=["produto","qnt","data","psy","cc","op","obs","prioridade"]',
    'cols=["produto","qnt","data","psy","cc","op","obs","prioridade","prj","vunit","origem_vunit"]',
    "Coluna PRJ no normalizador",
)
_compra_replace(
    'for c in ["psy","cc","op","obs","prioridade"]:',
    'for c in ["psy","cc","op","obs","prioridade","prj","origem_vunit"]:',
    "Normalizacao da PRJ",
)
_compra_replace(
    '    return out[cols].reset_index(drop=True)',
    '''    # A coluna I do Protheus recebe um número, INCLUSIVE zero.
    # Preço ausente/negativo é normalizado como 0, nunca célula vazia.
    out["vunit"]=pd.to_numeric(out["vunit"],errors="coerce").fillna(0).clip(lower=0).astype(float)
    return out[cols].reset_index(drop=True)''',
    "Preservar preço unitario opcional da compra",
)

# Inserir as funções antes do decorador, não entre ele e zip_bytes.
_helpers_anchor = '@st.cache_data(show_spinner=False, max_entries=12)\ndef zip_bytes(files):'
_helpers = '''def _compra_codigo(valor):
    texto=str(valor or "").strip().replace(".0", "")
    return texto.zfill(8) if texto.isdigit() and len(texto)<=8 else texto

def _compra_menor_preco(valores):
    # O valor por unidade é o menor POSITIVO; se todos forem zero, retornar 0.
    numericos=pd.to_numeric(valores,errors="coerce")
    positivos=numericos[numericos>0]
    return float(positivos.min()) if not positivos.empty else 0.0

def _preparar_compra_prioridades(df, cad, rg=None):
    out=normalizar_compra_mrp(df)
    if out.empty:
        return out
    if "Lead Time (dias)" in cad.columns:
        lookup=cad.assign(_codigo=cad["Código"].map(_compra_codigo)).drop_duplicates("_codigo").set_index("_codigo")["Lead Time (dias)"].to_dict()
    else:
        lookup={}
    # Na análise manter o valor da OP+produto; não atribuir o valor de
    # outra OP. A escolha do menor positivo ENTRE OPs ocorre na geração
    # da carga unificada STSUP25, nunca no quadro analítico.
    preco_por_op={}
    preco_por_produto={}
    referencia_disponivel=isinstance(rg,pd.DataFrame) and {"Código","Valor referência"}.issubset(rg.columns)
    if referencia_disponivel:
        colunas=["Código","Valor referência"]
        if "Projeto" in rg.columns:
            colunas.append("Projeto")
        cotacoes=rg[colunas].copy()
        cotacoes["_codigo"]=cotacoes["Código"].map(_compra_codigo)
        cotacoes["_vunit"]=pd.to_numeric(
            cotacoes["Valor referência"],errors="coerce"
        ).fillna(0).clip(lower=0)
        # Mínimo dos positivos; manter grupos sem preço com 0, inclusive por OP.
        cotacoes["_vunit"]=cotacoes["_vunit"].where(cotacoes["_vunit"].gt(0))
        preco_por_produto=cotacoes.groupby("_codigo",sort=False)["_vunit"].min().fillna(0.0).to_dict()
        if "Projeto" in cotacoes.columns:
            cotacoes["_op"]=cotacoes["Projeto"].map(
                lambda x:str(x).strip().removesuffix(".0") if pd.notna(x) else ""
            )
            preco_por_op=cotacoes.groupby(["_op","_codigo"],sort=False)["_vunit"].min().fillna(0.0).to_dict()
    hoje=pd.Timestamp(date.today()).normalize()
    for idx,linha in out.iterrows():
        lead=max(0.0,float(pd.to_numeric(lookup.get(_compra_codigo(linha["produto"]),0),errors="coerce") or 0))
        data_necessidade=pd.to_datetime(linha["data"],errors="coerce",dayfirst=True)
        if pd.isna(data_necessidade):
            # Nao inventar prioridade se nao houver data de necessidade.
            out.at[idx,"prioridade"]=""
        else:
            # 2 = EMERGENCIAL quando a chegada prevista ultrapassa a necessidade;
            # 1 = NORMAL quando chega no prazo (inclusive igualdade).
            chegada=hoje+pd.Timedelta(days=lead)
            out.at[idx,"prioridade"]="2" if chegada>data_necessidade else "1"
        out.at[idx,"prj"]=""
        codigo=_compra_codigo(linha["produto"])
        op=str(linha.get("op") or "").strip().removesuffix(".0")
        if op and preco_por_op:
            # OP com preço 0 continua 0 mesmo que outra OP possua preço.
            valor=preco_por_op.get((op,codigo),0.0)
        else:
            # TC/TP sem OP ou relatório legado sem coluna Projeto.
            valor=preco_por_produto.get(codigo,0.0)
        out.at[idx,"vunit"]=float(valor)
        out.at[idx,"origem_vunit"]="Valor referência" if referencia_disponivel else ""
    return out

def _compra_agrupar_protheus(df):
    # Consolida o XLSX do Protheus sem alterar a demanda por OP.
    # Quantidade = soma; data = menor data real; OP = sempre vazio.
    # Prioridade 2 prevalece se existir alguma demanda emergencial.
    base=normalizar_compra_mrp(df)
    if base.empty:
        return base
    if base["produto"].astype(str).str.strip().eq("").any():
        raise ValueError("Compra MRP: existem produtos sem codigo.")
    datas=pd.to_datetime(base["data"].astype(str),format="%d/%m/%Y",errors="coerce")
    if datas.isna().any():
        raise ValueError("Compra MRP: existem datas de necessidade invalidas.")
    if not base["prioridade"].astype(str).isin(["1","2"]).all():
        raise ValueError("Compra MRP: existem prioridades invalidas.")

    base=base.assign(_data_necessidade=datas)
    linhas=[]
    for codigo, grupo in base.groupby("produto",sort=True):
        origem=grupo.iloc[0].to_dict()
        # Nao perder casas decimais nem repetir o produto por projeto/data.
        quantidades=pd.to_numeric(grupo["qnt"],errors="coerce")
        if quantidades.isna().any():
            raise ValueError(f"Compra MRP: quantidade invalida no produto {codigo}.")
        total=quantidades.sum()
        origem["qnt"]=int(total) if float(total).is_integer() else float(total)
        origem["data"]=grupo["_data_necessidade"].min().strftime("%d/%m/%Y")
        origem["op"]=""
        origem["prj"]=""
        origem["prioridade"]="2" if grupo["prioridade"].astype(str).eq("2").any() else "1"
        origem["vunit"]=_compra_menor_preco(grupo["vunit"])

        # Centro de custo/PSY distintos no mesmo produto nao podem ser
        # descartados silenciosamente em uma unica carga do Protheus.
        for campo in ("psy","cc"):
            valores=list(dict.fromkeys(
                str(valor).strip() for valor in grupo[campo].tolist()
                if str(valor).strip()
            ))
            if len(valores)>1:
                raise ValueError(
                    f"Compra MRP: {campo} divergente para o produto {codigo}. "
                    "Revise a origem antes de gerar uma unica linha."
                )
            origem[campo]=valores[0] if valores else ""

        # A observacao continua registrando as origens, inclusive OPs TC/TP
        # que antes eram agrupadas somente por data; nao inventar outra regra.
        observacoes=list(dict.fromkeys(
            str(valor).strip() for valor in grupo["obs"].tolist()
            if str(valor).strip()
        ))
        origem["obs"]="; ".join(observacoes)
        linhas.append(origem)
    return normalizar_compra_mrp(pd.DataFrame(linhas))


def _compra_excel_protheus(df):
    # Carga XLSX do STSUP25: C = texto DD/MM/AAAA; prioridade = J.
    # A rotina converte XLSX em CSV. Datas numericas podem ser
    # convertidas em MM/DD/YYYY; C deve ser texto real.
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile, ZIP_DEFLATED

    base=_compra_agrupar_protheus(df)
    if not base.empty:
        if not base["produto"].astype(str).str.fullmatch(r"\d{8}").all():
            raise ValueError("Compra MRP: existem codigos invalidos.")
        if not base["prioridade"].astype(str).isin(["1","2"]).all():
            raise ValueError("Compra MRP: existem prioridades invalidas.")
        datas=base["data"].astype(str).str.strip()
        if not datas.str.fullmatch(r"\d{2}/\d{2}/\d{4}").all():
            raise ValueError("Compra MRP: data deve estar no formato DD/MM/AAAA.")
        if pd.to_datetime(datas,format="%d/%m/%Y",errors="coerce").isna().any():
            raise ValueError("Compra MRP: existem datas de necessidade invalidas.")

    # Layout validado: H sem cabecalho, I vunit, J prioridade, K justificativa.
    # A coluna 'data' e propositalmente STRING, nunca datetime ou serial do Excel.
    colunas=["produto","qnt","data","psy","cc","op","obs","","vunit","prioridade","justificativa"]
    export=pd.DataFrame({
        "produto":base["produto"].astype(str),
        "qnt":base["qnt"],
        "data":base["data"].astype(str),
        "psy":base["psy"],
        "cc":base["cc"],
        "op":base["op"],
        "obs":base["obs"],
        "": [""] * len(base),
        "vunit":base["vunit"],
        "prioridade":base["prioridade"].astype(str),
        "justificativa": [""] * len(base),
    })[colunas]
    original=excel_bytes({"Compra_MRP":export})

    ns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ET.register_namespace("",ns)
    ET.register_namespace("r","http://schemas.openxmlformats.org/officeDocument/2006/relationships")
    folha="xl/worksheets/sheet1.xml"
    estilo="xl/styles.xml"
    destino=BytesIO()
    with ZipFile(BytesIO(original),"r") as entrada:
        raiz=ET.fromstring(entrada.read(folha))
        estilos=ET.fromstring(entrada.read(estilo))
        formatos=estilos.find(f"{{{ns}}}cellXfs")
        if formatos is None:
            raise ValueError("Compra MRP: estilos do Excel ausentes.")
        # Formato 49 e o formato interno de TEXTO do Excel ('@').
        texto_xf=ET.Element(f"{{{ns}}}xf",{
            "numFmtId":"49","fontId":"0","fillId":"0","borderId":"0",
            "xfId":"0","applyNumberFormat":"1",
        })
        formatos.append(texto_xf)
        formatos.set("count",str(len(formatos)))
        estilo_texto=str(len(formatos)-1)

        sheet_data=raiz.find(f"{{{ns}}}sheetData")
        if sheet_data is None:
            raise ValueError("Compra MRP: folha de dados ausente.")
        linhas=sheet_data.findall(f"{{{ns}}}row")
        if len(linhas)!=len(export)+1:
            raise ValueError("Compra MRP: quantidade de linhas inconsistente.")
        for idx,linha in enumerate(linhas):
            numero=linha.get("r")
            celulas={c.get("r"):c for c in linha.findall(f"{{{ns}}}c")}
            for letra in "ABCDEFGHIJK":
                referencia=f"{letra}{numero}"
                celula=celulas.get(referencia)
                if celula is None:
                    celula=ET.Element(f"{{{ns}}}c",{"r":referencia})
                    celulas[referencia]=celula
                if not any(celula.find(f"{{{ns}}}{tag}") is not None for tag in ("v","f","is")):
                    celula.set("t","inlineStr")
                    interno=ET.SubElement(celula,f"{{{ns}}}is")
                    ET.SubElement(interno,f"{{{ns}}}t").text=""
            if idx>0:
                # Escrever explicitamente como string inline + formato @.
                # Isso impede serial numerico 46360 -> 12/4/2026 no Protheus.
                data_c=celulas[f"C{numero}"]
                for filho in list(data_c):
                    data_c.remove(filho)
                data_c.set("t","inlineStr")
                data_c.set("s",estilo_texto)
                interno=ET.SubElement(data_c,f"{{{ns}}}is")
                ET.SubElement(interno,f"{{{ns}}}t").text=export.iloc[idx-1]["data"]
            linha[:]=[celulas[f"{col}{numero}"] for col in "ABCDEFGHIJK"]
        dimensao=raiz.find(f"{{{ns}}}dimension")
        if dimensao is not None:
            dimensao.set("ref",f"A1:K{len(export)+1}")
        conteudo_folha=ET.tostring(raiz,encoding="utf-8",xml_declaration=True)
        conteudo_estilo=ET.tostring(estilos,encoding="utf-8",xml_declaration=True)
        with ZipFile(destino,"w",ZIP_DEFLATED) as saida:
            for info in entrada.infolist():
                if info.filename==folha:
                    conteudo=conteudo_folha
                elif info.filename==estilo:
                    conteudo=conteudo_estilo
                else:
                    conteudo=entrada.read(info.filename)
                saida.writestr(info,conteudo)
    return destino.getvalue()

def _compra_exclusoes_ler():
    token=st.session_state.get("auth_access_token")
    if not token:
        raise RuntimeError("Sessao de acesso expirada: faca login novamente.")
    response=requests.get(
        f"{SUPABASE_URL}/rest/v1/mrp_compra_exclusoes",
        headers=_auth_headers(token),
        params={"select":"produto,excluido,motivo,updated_by,updated_at","order":"produto.asc"},
        timeout=20,
    )
    response.raise_for_status()
    return {_compra_codigo(x["produto"]):x for x in response.json()}

def _compra_exclusoes_salvar(alteracoes):
    if st.session_state.get("auth_role")!="ADMIN":
        raise PermissionError("Somente ADMIN pode alterar exclusoes de compra.")
    token=st.session_state.get("auth_access_token")
    if not token:
        raise RuntimeError("Sessao expirada.")
    from datetime import datetime, timezone
    registros=[{
        "produto":_compra_codigo(codigo),
        "excluido":bool(excluido),
        "motivo":"RETIRADO DA COMPRA" if excluido else "RESTAURADO NA COMPRA",
        "updated_by":str(st.session_state.get("auth_nome") or "ADMIN"),
        "updated_at":datetime.now(timezone.utc).isoformat(),
    } for codigo,excluido in alteracoes.items()]
    if not registros:
        return
    r=requests.post(
        f"{SUPABASE_URL}/rest/v1/mrp_compra_exclusoes",
        headers={**_auth_headers(token),"Prefer":"resolution=merge-duplicates,return=minimal"},
        params={"on_conflict":"produto"},
        json=registros,timeout=25,
    )
    r.raise_for_status()

def _compra_abrir(prefixo):
    # Aprovacoes sao por sessao de analise: reabrir sempre exige confirmar.
    if not st.session_state.get(f"{prefixo}_compra_aberta",False):
        st.session_state.pop(f"{prefixo}_compra_confirmada",None)
    st.session_state[f"{prefixo}_compra_aberta"]=True

def _compra_fechar(prefixo):
    # Excluidos persistem no Supabase; fecha somente a analise e a liberacao.
    st.session_state.pop(f"{prefixo}_compra_preparada",None)
    st.session_state[f"{prefixo}_compra_aberta"]=False
    st.session_state.pop(f"{prefixo}_compra_confirmada",None)

def _compra_botao_finalizar(prefixo):
    if st.button(
        "Finalizar análise de compra",
        key=f"{prefixo}_compra_finalizar",
        use_container_width=True,
    ):
        _compra_fechar(prefixo)
        st.rerun()

def _historico_preanalise(snapshot_atual=None):
    # Executado somente ao preparar o relatório. Não publica nem recalcula.
    from mrp_compra_preanalise import consultar_metadados_preanalise, ids_comparacao_diaria
    atual=snapshot_atual if snapshot_atual is not None else load_latest_snapshot()
    if not atual or atual.get("id") is None:
        return None
    ids=ids_comparacao_diaria(consultar_metadados_preanalise(_sb_get,atual),atual)
    if not ids:
        return None
    referencia={
        "macro_referencia":snapshot_df(atual,"mrp_geral"),
        "alocacoes_referencia":snapshot_df(atual,"demanda_projeto"),
        "espelho_referencia":{k:atual.get(k) for k in ("id","created_at")},
    }
    comparativos=[]
    for id_anterior in ids:
        anterior=load_snapshot(id_anterior)
        if anterior:
            comparativos.append({
                **referencia,
                "macro_anterior":snapshot_df(anterior,"mrp_geral"),
                "alocacoes_anterior":snapshot_df(anterior,"demanda_projeto"),
                "espelho_anterior":{k:anterior.get(k) for k in ("id","created_at")},
            })
    return {"comparativos":comparativos} if comparativos else None

def _compra_resumo_revisao(base):
    # A mesma data da Compra MRP: somente a data mais próxima no resumo.
    # O detalhamento continua exibindo a data individual de cada linha.
    colunas=["produto","Qtd","Linhas","Prioridade","Valor referência","Data de necessidade"]
    if base.empty:
        return pd.DataFrame(columns=colunas)
    datas=pd.to_datetime(base["data"],format="%d/%m/%Y",errors="coerce")
    resumo=base.assign(_data_revisao=datas).groupby("produto",sort=True,as_index=False).agg(
        Qtd=("qnt","sum"),Linhas=("qnt","size"),
        Prioridade=("prioridade",lambda s: "2" if (s=="2").any() else ("1" if (s=="1").any() else "")),
        **{"Valor referência":("vunit",_compra_menor_preco),
           "Data de necessidade":("_data_revisao","min")},
    )
    resumo["Data de necessidade"]=resumo["Data de necessidade"].dt.strftime("%d/%m/%Y").fillna("")
    return resumo[colunas]

def render_validacao_compra_mrp(df, prefixo="admin", cad=None, solicitacoes=None, alocacoes=None, macro_atual=None, snapshot_atual=None):
    import hashlib
    from mrp_interface_visual import etapa_compra_html
    st.html(etapa_compra_html(1,"Revisar materiais"))
    st.caption("Revise os itens sugeridos. Inclusões e exclusões salvas não alteram a demanda calculada no MRP.")
    try:
        exclusoes=_compra_exclusoes_ler()
    except Exception as exc:
        st.error(f"Nao foi possivel verificar as exclusoes: {exc}. Exportacao de compra bloqueada.")
        _compra_botao_finalizar(prefixo)
        return
    base=normalizar_compra_mrp(df)
    base=base[base["produto"].ne("")].copy()
    if not base.empty and not base["origem_vunit"].eq("Valor referência").all():
        st.error("A compra ainda não foi recalculada com Valor referência (coluna W). Atualize o Relatório Geral e recalcule o MRP antes de gerar a compra.")
        _compra_botao_finalizar(prefixo)
        return

    # CONSULTA: recebe MRP Geral da MESMA fotografia; antes recebia cad=None
    # e apagava todas as descrições, mesmo com a base histórica íntegra.
    # ADMIN: recebe o CADASTROS processado e íntegro no mesmo cálculo.
    from mrp_integridade_compra import descricoes_por_codigo, preencher_descricoes_compra
    _descs=descricoes_por_codigo(cad)
    por_produto=_compra_resumo_revisao(base)
    por_produto, _sem_descricao = preencher_descricoes_compra(por_produto, cad)
    if _sem_descricao:
        st.error(
            "INTEGRIDADE DO CADASTRO: há produtos sem descrição no MRP "
            "(" + ", ".join(_sem_descricao[:15]) + "). "
            "Não foi possível recuperar a descrição das bases de origem. "
            "A carga oficial de compra permanecerá bloqueada até a correção; "
            "o relatório de pré-análise por OP continua disponível para revisão."
        )
    por_produto["Incluir na compra"]=por_produto["produto"].map(lambda c:not bool(exclusoes.get(c,{}).get("excluido",False)))
    por_produto=por_produto[["Incluir na compra","produto","Descrição","Qtd","Data de necessidade","Valor referência","Linhas","Prioridade"]]
    excluidos={c for c,v in exclusoes.items() if bool(v.get("excluido"))}
    aptos=base[~base["produto"].isin(excluidos)].copy()
    n_excluidos=len(set(base["produto"])&excluidos)
    k1,k2,k3=st.columns(3)
    k1.metric("Produtos sugeridos",len(por_produto))
    k2.metric("Produtos excluídos",n_excluidos)
    k3.metric("Produtos para exportar",int(aptos["produto"].nunique()))
    if not aptos.empty:
        # Preço zero permanece VISÍVEL no relatório e na coluna I (vunit).
        _precos_aptos=pd.to_numeric(aptos["vunit"],errors="coerce").fillna(0)
        _sem_preco=int(aptos.loc[_precos_aptos.le(0),"produto"].nunique())
        if _sem_preco:
            st.info(
                f"{_sem_preco} produto(s) sem valor de referência positivo no Relatório "
                "Geral Tratado. A análise exibirá 0 e a coluna I (vunit) "
                "do Protheus receberá o valor numérico 0."
            )
    if not por_produto.empty:
        st.caption("A seleção vale para o código do material, inclusive em MRP futuros.")
        if st.session_state.get("auth_role")=="ADMIN":
            editado=st.data_editor(
                por_produto,hide_index=True,use_container_width=True,num_rows="fixed",
                disabled=["produto","Descrição","Qtd","Data de necessidade","Valor referência","Linhas","Prioridade"],
                column_config={
                    "Incluir na compra":st.column_config.CheckboxColumn("Incluir",help="Desmarque para colocar o material na lista de exclusões."),
                    "produto":st.column_config.TextColumn("Material"),
                    "Qtd":st.column_config.NumberColumn("Quantidade"),
                    "Data de necessidade":st.column_config.TextColumn(
                        "Data de necessidade",help="Primeira data de necessidade entre as linhas deste material."
                    ),
                    "Valor referência":st.column_config.NumberColumn(
                        "Valor referência",format="%.2f"
                    ),
                },
                key=f"{prefixo}_revisao_editor",
            )
            mudancas={}
            for _,item in editado.iterrows():
                cod=_compra_codigo(item["produto"])
                futuro=not bool(item["Incluir na compra"])
                atual=bool(exclusoes.get(cod,{}).get("excluido",False))
                if futuro!=atual:
                    mudancas[cod]=futuro
            if mudancas:
                st.session_state.pop(f"{prefixo}_compra_preparada",None)
                st.warning(f"{len(mudancas)} alteracao(oes) pendente(s). Salve as decisoes antes de exportar.")
                if st.button("Salvar inclusões e exclusões",type="primary",key=f"{prefixo}_compra_salvar",use_container_width=True):
                    try:
                        _compra_exclusoes_salvar(mudancas)
                        st.session_state.pop(f"{prefixo}_compra_confirmada",None)
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Falha ao salvar as decisoes: {exc}")
                _compra_botao_finalizar(prefixo)
                return
        else:
            st.dataframe(por_produto,hide_index=True,use_container_width=True)
    with st.expander(f"Itens excluídos e restauração ({len(excluidos)})"):
        if not excluidos:
            st.caption("Nenhum material excluido cadastrado.")
        else:
            todos=pd.DataFrame([
                {"Produto":cod,"Descrição":_descs.get(cod,""),"Motivo":exclusoes[cod].get("motivo") or "",
                 "Alterado por":exclusoes[cod].get("updated_by") or ""}
                for cod in sorted(excluidos)
            ])
            st.dataframe(todos,hide_index=True,use_container_width=True)
            if st.session_state.get("auth_role")=="ADMIN":
                para_voltar=st.multiselect("Produtos a restaurar", sorted(excluidos),
                    placeholder="Selecione os produtos que deseja restaurar",
                    key=f"{prefixo}_compra_restaurar")
                if st.button("Restaurar selecionados",disabled=not para_voltar,key=f"{prefixo}_compra_repor"):
                    try:
                        _compra_exclusoes_salvar({c:False for c in para_voltar})
                        st.session_state.pop(f"{prefixo}_compra_confirmada",None)
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Falha ao restaurar: {exc}")
    st.markdown("**Materiais selecionados para compra**")
    mostrar_tecnicos=st.toggle("Mostrar campos técnicos",key=f"{prefixo}_compra_campos_tecnicos")
    _nomes_compra={
        "produto":"Material", "qnt":"Quantidade", "data":"Data de necessidade", "op":"OP",
        "prioridade":"Prioridade", "vunit":"Valor referência", "psy":"PSY",
        "cc":"Centro de custo", "obs":"Observação", "prj":"PRJ",
    }
    _colunas_compra=["produto","qnt","data","op","prioridade","vunit"]
    if mostrar_tecnicos:
        _colunas_compra+=["psy","cc","obs","prj"]
    st.dataframe(
        aptos[_colunas_compra].rename(columns=_nomes_compra),
        hide_index=True,use_container_width=True,
        column_config={"Valor referência":st.column_config.NumberColumn(format="%.2f")},
    )
    # Relatório PREVIO por OP: exportacao de consulta permitida antes da
    # aprovacao, sem liberar, registrar ou alterar o Excel STSUP25/Protheus.
    st.html(etapa_compra_html(2,"Exportar prévia por OP"))
    with st.expander("Relatório para revisão",expanded=True):
        st.caption(
            "Gere o Excel com os itens selecionados. A prévia não libera compra e não é uma carga do Protheus."
        )
        _chave_preparada=f"{prefixo}_compra_preparada"
        if aptos.empty:
            st.session_state.pop(_chave_preparada,None)
            st.info("Nenhum material apto para compor o relatório.")
        else:
            import importlib
            from mrp_identidade_setta import EXCEL_LAYOUT_VERSION
            import mrp_compra_preanalise as _preanalise
            # Streamlit pode manter módulos importados de um rerun anterior.
            if (
                getattr(_preanalise,"PREANALISE_VERSAO",None)!="2026-12-23-v10-referencia"
                or getattr(_preanalise,"PREANALISE_LAYOUT_VERSAO",None)!=EXCEL_LAYOUT_VERSION
            ):
                importlib.invalidate_caches()
                _preanalise=importlib.reload(_preanalise)
            op_opcoes=sorted({_preanalise.op_relatorio(x) for x in aptos["op"].tolist()})
            escolhidas=st.multiselect(
                "OPs para análise (sem seleção = todas)",
                options=op_opcoes,default=[],placeholder="Escolha uma ou mais OPs",
                key=f"{prefixo}_compra_relatorio_ops",
                help="Filtre uma ou mais OPs. Solicitações sem OP permanecem separadas em SEM OP VINCULADA.",
            )
            from datetime import datetime
            from zoneinfo import ZoneInfo
            _hoje=datetime.now(ZoneInfo("America/Sao_Paulo")).date()
            _preparar=st.button(
                "Preparar relatório por OP", key=f"{prefixo}_compra_preparar",
                use_container_width=True,
            )
            _pronto=st.session_state.get(_chave_preparada)
            if _preparar or _pronto is not None:
                _calculo=st.session_state.get("_mrp_compute_cache",{}) if prefixo=="admin" else {}
                _assinatura_previa=(
                    getattr(_preanalise,"PREANALISE_VERSAO",None), EXCEL_LAYOUT_VERSION, _calculo.get("key"),
                    st.session_state.get("auth_user_id"), (snapshot_atual or {}).get("id"),
                    _hoje, tuple(sorted(escolhidas)),
                    hashlib.sha256(aptos.to_json(orient="records").encode("utf-8")).hexdigest(),
                )
                if _pronto is not None and _pronto[0]!=_assinatura_previa:
                    st.session_state.pop(_chave_preparada,None)
                    _pronto=None
            if _preparar:
                st.session_state.pop(_chave_preparada,None)
                _pronto=None
                try:
                    with st.spinner("Preparando relatório por OP..."):
                        if (
                            getattr(_preanalise,"PREANALISE_VERSAO",None)!="2026-12-23-v10-referencia"
                            or getattr(_preanalise,"PREANALISE_LAYOUT_VERSAO",None)!=EXCEL_LAYOUT_VERSION
                        ):
                            raise RuntimeError("Versão antiga da pré-análise. Reinicie o aplicativo antes de baixar.")
                        _historico_indisponivel=False
                        try:
                            _historico=_historico_preanalise(snapshot_atual)
                            _historico_indisponivel=_historico is None
                        except Exception:
                            _historico=None
                            _historico_indisponivel=True
                        planilhas=_preanalise.construir_relatorio_compra_por_op(
                            aptos,_descs,escolhidas or None,solicitacoes,alocacoes,
                            referencia=_hoje,macro_atual=macro_atual,historico=_historico,
                        )
                        _preanalise.validar_pareceres_exportacao(planilhas,referencia=_hoje)
                        _xlsx=_preanalise.exportar_preanalise_formatada(planilhas)
                        _pronto=(_assinatura_previa,planilhas,_xlsx,_historico_indisponivel)
                        st.session_state[_chave_preparada]=_pronto
                except Exception as exc:
                    st.error(f"Não foi possível preparar a pré-análise por OP: {exc}")
            if _pronto is not None:
                _,planilhas,_xlsx_previa,_historico_indisponivel=_pronto
                if _historico_indisponivel:
                    st.caption("Histórico comparativo indisponível; mantida a análise da alocação atual.")
                _parecer=planilhas["MATERIAIS OP"]["Parecer do analista"]
                _obs=planilhas["MATERIAIS OP"]["Observações da análise"]
                st.caption(
                    f"Pré-análise {_preanalise.PREANALISE_VERSAO} | "
                    f"Novas demandas: {_parecer.eq('NOVA DEMANDA').sum()} | "
                    f"Demandas: {_parecer.eq('DEMANDA').sum()} | "
                    f"Observações: {_obs.ne('').sum()} | "
                    f"Demanda normal (OK): {_parecer.eq('OK').sum()} | "
                    f"Verificar: {_parecer.eq('VERIFICAR').sum()}"
                )
                st.caption(
                    f"{len(planilhas['RESUMO OP'])} OP(s) / grupo(s), "
                    f"{len(planilhas['MATERIAIS OP'])} produto(s) por OP e "
                    f"{len(planilhas['DETALHE OP'])} linha(s) de origem. "
                    "Inclui última solicitação por OP/material, resumo, "
                    "parecer automático e indícios de redistribuição para revisão. O Excel contém RESUMO OP e MATERIAIS OP; linhas de origem múltiplas ficam no comentário da quantidade."
                )
                sem_data = int(planilhas["DETALHE OP"]["Última solicitação"].eq("NI").sum())
                if sem_data:
                    st.warning(
                        f"{sem_data} linha(s) sem data de última solicitação "
                        "no Relatório Geral Tratado ou no snapshot da consulta. "
                        "O campo será exibido como NI, sem inventar outra data."
                    )
                st.download_button(
                    "EXPORTAR RELATÓRIO DE COMPRA POR OP — EXCEL",
                    data=_xlsx_previa,
                    on_click="ignore",
                    file_name="MRP_Pre_Analise_Compras_por_OP.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key=f"{prefixo}_compra_relatorio_op_xlsx",
                    use_container_width=True,
                )
    if aptos.empty:
        st.info("Nenhum item apto para gerar a carga.")
        _compra_botao_finalizar(prefixo)
        return
    if aptos["prioridade"].isin(["1","2"]).sum()!=len(aptos):
        st.error("Existem itens sem prioridade valida. Processe novamente o MRP com o cadastro contendo a coluna AL (Entrega).")
        _compra_botao_finalizar(prefixo)
        return
    if _sem_descricao:
        _compra_botao_finalizar(prefixo)
        return
    # Exige aprovacao explicita antes de disponibilizar qualquer arquivo de compra.
    st.html(etapa_compra_html(3,"Liberar carga oficial do Protheus"))
    assinatura=hashlib.sha256((aptos.to_json(orient="records")+",".join(sorted(excluidos))).encode("utf-8")).hexdigest()
    # O Protheus importa XLSX e converte internamente para CSV.
    # Exibir apenas a planilha compatibilizada com a rotina STSUP25.
    col_confirmar,col_excel,col_finalizar=st.columns([1.8,1.45,1.6],gap="small")
    with col_confirmar:
        if st.button("Confirmar análise e liberar arquivos",key=f"{prefixo}_compra_confirmar",type="primary",use_container_width=True):
            st.session_state[f"{prefixo}_compra_confirmada"]=assinatura

    aprovado=st.session_state.get(f"{prefixo}_compra_confirmada")==assinatura
    xlsx_valido=None
    if aprovado:
        try:
            xlsx_valido=_compra_excel_protheus(aptos)
        except Exception as exc:
            aprovado=False
            st.error(f"Falha na validação da carga Excel: {exc}")
            st.session_state.pop(f"{prefixo}_compra_confirmada",None)

    with col_excel:
        if aprovado:
            st.download_button(
                "Baixar carga do Protheus",xlsx_valido,"Compra_MRP_Protheus.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"{prefixo}_compra_xlsx",use_container_width=True,
            )
        else:
            st.button("Baixar carga do Protheus",disabled=True,key=f"{prefixo}_compra_excel_inativo",use_container_width=True)
    with col_finalizar:
        _compra_botao_finalizar(prefixo)
    if not aprovado:
        st.caption("Confirme a análise para habilitar a planilha Excel do Protheus.")

'''
_compra_replace(_helpers_anchor,_helpers+_helpers_anchor,"Funcoes de compra/CSV")

_fab_anchor='fab_det=op[["ORDEM DE PRODUÇÃO","Código Produto","Semana Entrega"]]'
_compra_replace(_fab_anchor,'compras_mrp=_preparar_compra_prioridades(compras_mrp,cad,rg)\n    '+_fab_anchor,"Prioridades e valores minimos antes de salvar no historico")

# O resultado do MRP pode ser exportado livremente, mas a Compra MRP deve
# passar pela aprovacao. Removemos caminhos alternativos de exportacao direta.
_compra_replace('        "Compra_MRP": comp,\n','',"Remover compra do ZIP da consulta")
_compra_replace('"Compra_MRP":compras_mrp_export,','',"Remover compra do ZIP e Excel geral ADMIN")
_compra_replace(
    'c4.download_button("BAIXAR COMPRA MRP", data=compra_excel_consulta, file_name="Compra_MRP.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)',
    '''if c4.button("ANÁLISE DE COMPRA",key="consulta_compra_abrir",type="primary",use_container_width=True):
        _compra_abrir("consulta")
    if st.session_state.get("consulta_compra_aberta",False):
        render_validacao_compra_mrp(comp,"consulta",mg,dem,dem,mg,snap)''',
    "Bloqueio download direto CONSULTA",
)
_compra_replace(
    'with b4: st.download_button("BAIXAR COMPRA MRP",compra_excel_data,"Compra_MRP.xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",use_container_width=True)',
    '''with b4:
    if st.button("ANÁLISE DE COMPRA",key="admin_compra_abrir",type="primary",use_container_width=True):
        _compra_abrir("admin")
if st.session_state.get("admin_compra_aberta",False):
    render_validacao_compra_mrp(compras_mrp_export,"admin",cad,rg,demanda_projeto,macro)''',
    "Bloqueio download direto ADMIN",
)
# Recalcular a compra e prioridades nas sessoes ainda abertas.
_source=_source.replace("MRP-CALC-V2","MRP-CALC-V4-COMPRA-TCTP-GRUPO",1)
_source=_source.replace(
    'MRP-SNAPSHOT-V7-COMPRA-TCTP',
    'MRP-SNAPSHOT-V9-COMPRA-TCTP-GRUPO-OP-OBS',
    1,
)
# O Streamlit 1.55 aceita um gerador sem argumentos no download.
# Os três arquivos gerais são independentes da aprovação de compra.
# Cada botão mantém o mesmo conteúdo, sem calcular os demais arquivos.
for _export_old, _export_new in (
    ('data=excel_bytes(sheets), file_name="MRP_Consulta.xlsx"', 'data=lambda s=sheets: excel_bytes(s), on_click="ignore", file_name="MRP_Consulta.xlsx"'),
    ('data=zip_bytes({f"{k}.csv": csv_bytes(v) for k,v in sheets.items()}), file_name="MRP_Consulta_CSV.zip"', 'data=lambda s=sheets: zip_bytes({f"{k}.csv": csv_bytes(v) for k,v in s.items()}), on_click="ignore", file_name="MRP_Consulta_CSV.zip"'),
    ('data=csv_bytes(mg), file_name="MRP_Geral.csv"', 'data=lambda mg=mg: csv_bytes(mg), on_click="ignore", file_name="MRP_Geral.csv"'),
    ('    compra_excel_consulta = excel_bytes({"Compra_MRP": comp})\n', ''),
    ('excel_data=excel_bytes(sheets); zip_data=zip_bytes({name+".csv":csv_bytes(df) for name,df in sheets.items()})\n', ''),
    ('compra_excel_data=excel_bytes({"Compra_MRP":compras_mrp_export})\n', ''),
    ('compra_csv_data=csv_bytes(compras_mrp)\n', ''),
    ('"BAIXAR TODOS — EXCEL",excel_data,"MRP_Relatorios_Completos.xlsx"', '"BAIXAR TODOS — EXCEL",lambda s=sheets: excel_bytes(s),"MRP_Relatorios_Completos.xlsx"'),
    ('"BAIXAR TODOS — ZIP/CSV",zip_data,"MRP_Relatorios_Completos.zip"', '"BAIXAR TODOS — ZIP/CSV",lambda s=sheets: zip_bytes({name+".csv":csv_bytes(df) for name,df in s.items()}),"MRP_Relatorios_Completos.zip"'),
    ('"BAIXAR MRP GERAL — CSV",csv_bytes(export_macro),"MRP_Geral.csv"', '"BAIXAR MRP GERAL — CSV",lambda export_macro=export_macro: csv_bytes(export_macro),"MRP_Geral.csv"'),
):
    _compra_replace(_export_old,_export_new,"Exportação sob demanda")
for _arquivo_geral in ("MRP_Relatorios_Completos.xlsx","MRP_Relatorios_Completos.zip","MRP_Geral.csv"):
    _compra_replace(
        f'"{_arquivo_geral}",'+{
            ".xlsx":'"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"',
            ".zip":'"application/zip"',".csv":'"text/csv"',
        }[Path(_arquivo_geral).suffix]+',use_container_width=True)',
        f'"{_arquivo_geral}",'+{
            ".xlsx":'"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"',
            ".zip":'"application/zip"',".csv":'"text/csv"',
        }[Path(_arquivo_geral).suffix]+',use_container_width=True,on_click="ignore")',
        "Evitar recarga após download ADMIN",
    )
"""
