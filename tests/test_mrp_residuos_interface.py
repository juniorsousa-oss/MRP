"""Testes das ações de classificação no runtime compilado com persistência simulada."""
import ast
import re
import unittest
from contextlib import nullcontext

import pandas as pd

from mrp_engine_extract import montar_fonte_atual


class ResiduosInterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        nomes = {
            "_salvar_classificacao_residuo_produto", "_render_classificacao_residuo_produto",
            "_validar_quantidade_residuo_produto", "_invalidar_cache_residuo_produto",
            "_ler_residuos_produto_lote", "_salvar_classificacoes_residuo_lote",
            "_texto_normalizado", "_projeto_key", "_produto_key", "_mrp_demanda_nao_apta_mask",
        }
        funcoes = [f for f in ast.parse(montar_fonte_atual()).body if isinstance(f, ast.FunctionDef) and f.name in nomes]
        assert {f.name for f in funcoes} == nomes
        cls.codigo = compile(ast.Module(body=funcoes, type_ignores=[]), "<classificacao-ui>", "exec")

    def _formulario(self, *, remove=False, qtd="2,5", role="ADMIN", criacao=False, lote=None):
        class FakeUI:
            def __init__(self):
                self.session_state = {"auth_role": role, "_mrp_compute_cache": {}}
                self.errors = []
                self.reran = False
                self.expanded = None
                self.reruns = 0

            def expander(self, *a, **k):
                self.expanded = k.get("expanded")
                return nullcontext()
            def caption(self, *a, **k): pass
            def text_area(self, *a, **k): return lote or ""
            def form(self, *a, **k): return nullcontext()
            def columns(self, n): return [self] * n
            def text_input(self, label, **k):
                return {"Projeto": "OP1", "Código do material": "00000123", "Quantidade de resíduo": qtd}[label]
            def form_submit_button(self, label, **k):
                return label == ("SALVAR CLASSIFICAÇÕES EM LOTE" if lote is not None else "REMOVER CLASSIFICAÇÃO" if remove else "SALVAR CLASSIFICAÇÃO")
            def selectbox(self, label, options, **k): return options[0]
            def error(self, text): self.errors.append(text)
            def rerun(self):
                self.reran = True
                self.reruns += 1

        chamadas = []

        def request(method, **kwargs):
            chamadas.append((method, kwargs))
            if criacao and len(chamadas) == 1:
                return []
            if isinstance(kwargs.get("payload"), list):
                return [{**row, "obs": "Nota anterior"} for row in kwargs["payload"]]
            return [{"projeto": "OP1", "produto": "123"}]

        ui = FakeUI()
        env = {
            "st": ui, "pd": pd, "re": re,
            "rg_mrp": pd.DataFrame({"Projeto": ["OP1","OP2","OP3"], "Código": [123,123,123], "Pendência": [4.0,6.0,8.0], "Condição": ["NORMAL","NORMAL","CANCELADO"]}),
            "_tratativas_produto_request": request,
            "_mrp_read_cache_this_run": {"produtos": "antigo"},
            "_mrp_original_load_products": object(),
        }
        exec(self.codigo, env, env)
        salvas = pd.DataFrame([{"Projeto": "OP1", "Produto": "123", "OBS": "Nota anterior", "Quantidade Resíduo": -1}])
        env["_render_classificacao_residuo_produto"](salvas)
        return ui, chamadas, env

    def test_quantidade_decimal_atualiza_apenas_residuo(self):
        ui, chamadas, env = self._formulario()
        method, req = chamadas[0]
        self.assertEqual(method, "PATCH")
        self.assertEqual(req["payload"]["residuo_quantidade"], "2.5")
        self.assertNotIn("obs", req["payload"])
        self.assertEqual(req["params"], {"projeto": "eq.OP1", "produto": "eq.123"})
        self.assertNotIn("produtos", env["_mrp_read_cache_this_run"])
        self.assertNotIn("_mrp_compute_cache", ui.session_state)
        self.assertTrue(ui.reran)

    def test_inicio_da_classificacao_nao_sobrescreve_obs_concorrente(self):
        ui, chamadas, _ = self._formulario(criacao=True)
        self.assertEqual([m for m, _ in chamadas], ["PATCH", "POST"])
        self.assertIn("resolution=ignore-duplicates", chamadas[1][1]["prefer"])
        self.assertTrue(ui.reran)

    def test_remover_no_botao_nao_apaga_a_obs(self):
        ui, chamadas, _ = self._formulario(remove=True)
        self.assertEqual(len(chamadas), 1)
        method, req = chamadas[0]
        self.assertEqual(method, "PATCH")
        self.assertIsNone(req["payload"]["residuo_quantidade"])
        self.assertNotIn("obs", req["payload"])
        self.assertTrue(ui.reran)

    def test_erros_e_consulta_nao_gravam(self):
        for valor in ("", "0", "NaN", "-2", "4,1"):
            with self.subTest(valor=valor):
                ui, chamadas, _ = self._formulario(qtd=valor)
                self.assertEqual(chamadas, [])
                self.assertEqual(len(ui.errors), 1)
                self.assertFalse(ui.reran)
        ui, chamadas, _ = self._formulario(role="CONSULTA")
        self.assertEqual(chamadas, [])


    def test_lote_preserva_obs_e_projeto_recalcula_uma_vez(self):
        ui, chamadas, env = self._formulario(lote="Projeto\tProduto\tQuantidade\nOP1\t00000123\t2,5\nOP2;00000123;6")
        self.assertEqual(len(chamadas), 1)
        method, req = chamadas[0]
        self.assertEqual(method, "POST")
        self.assertEqual(req["params"]["on_conflict"], "projeto,produto")
        self.assertNotIn("obs", req["params"]["columns"].split(","))
        self.assertTrue(all("obs" not in r for r in req["payload"]))
        self.assertEqual([(r["projeto"], r["produto"], r["residuo_quantidade"]) for r in req["payload"]], [("OP1", "123", "2.5"), ("OP2", "123", "6")])
        self.assertEqual(ui.reruns, 1)
        self.assertTrue(ui.expanded)
        self.assertEqual(ui.session_state["_mrp_sidebar_page"], "TRATATIVA DE PROJETOS")
        self.assertEqual(ui.session_state["_residuo_produto_form_versao"], 1)
        self.assertNotIn("_mrp_compute_cache", ui.session_state)
        self.assertNotIn("produtos", env["_mrp_read_cache_this_run"])

    def test_lote_invalido_nao_grava_parcialmente(self):
        for lote in (
            "OP1 00000123 2\nOP2 00000123 7",
            "OP1 00000123 2\nOP1 123 1",
            "OP1 00000123 2\nOP3 123 1",
            "OP1 00000123 2\nOP2 123 NaN",
            "OP1 00000123 2\nOP2 123",
        ):
            with self.subTest(lote=lote):
                ui, chamadas, _ = self._formulario(lote=lote)
                self.assertEqual(chamadas, [])
                self.assertTrue(ui.errors)
                self.assertFalse(ui.reran)
                self.assertTrue(ui.expanded)
                self.assertNotIn("_residuo_produto_form_versao", ui.session_state)

    def test_lote_role_consulta_nao_grava(self):
        ui, chamadas, _ = self._formulario(lote="OP1 123 2", role="CONSULTA")
        self.assertEqual(chamadas, [])
        self.assertFalse(ui.reran)

    def test_app_streamlit_mantem_painel_e_limpa_lote_depois_de_salvar(self):
        from streamlit.testing.v1 import AppTest
        nomes = {
            "_salvar_classificacao_residuo_produto", "_render_classificacao_residuo_produto",
            "_validar_quantidade_residuo_produto", "_invalidar_cache_residuo_produto",
            "_ler_residuos_produto_lote", "_salvar_classificacoes_residuo_lote",
            "_texto_normalizado", "_projeto_key", "_produto_key",
        }
        fonte=montar_fonte_atual()
        helpers="\n".join(ast.get_source_segment(fonte,n) for n in ast.parse(fonte).body
                          if isinstance(n,ast.FunctionDef) and n.name in nomes)
        app=AppTest.from_string(
            """
import pandas as pd
import streamlit as st
import re
st.session_state.setdefault("auth_role", "ADMIN")
st.session_state.setdefault("_mrp_sidebar_page", "TRATATIVA DE PROJETOS")
st.session_state.setdefault("gravacoes", [])
rg_mrp = pd.DataFrame({"Projeto":["OP1","OP2"],"Código":[123,123],"Pendência":[4,6],"Condição":["NORMAL","NORMAL"]})
_mrp_read_cache_this_run = {}
_mrp_original_load_products = object()
def _tratativas_produto_request(method, **kwargs):
    st.session_state["gravacoes"].append((method,kwargs))
    return kwargs["payload"]
salvas = pd.DataFrame(columns=["Projeto","Produto","OBS","Quantidade Resíduo"])
"""
            + helpers
            + """
st.text(st.session_state["_mrp_sidebar_page"])
if resultado:=st.session_state.pop("_residuo_produto_resultado",None):
    st.success(resultado)
_render_classificacao_residuo_produto(salvas)
"""
        ).run()
        self.assertFalse(app.exception)
        app.text_area[0].set_value("OP1 123 2\nOP2 123 7")
        next(b for b in app.button if b.label=="SALVAR CLASSIFICAÇÕES EM LOTE").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.session_state["gravacoes"]),0)
        self.assertTrue(app.error)
        self.assertEqual(app.text_area[0].value,"OP1 123 2\nOP2 123 7")
        app.text_area[0].set_value("OP1 123 2\nOP2 123 6")
        next(b for b in app.button if b.label=="SALVAR CLASSIFICAÇÕES EM LOTE").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.session_state["gravacoes"]),1)
        self.assertEqual(app.text[0].value,"TRATATIVA DE PROJETOS")
        self.assertEqual(app.text_area[0].value,"")
        self.assertTrue(any("2 classificação" in success.value for success in app.success))
        self.assertTrue(any(b.label=="SALVAR CLASSIFICAÇÕES EM LOTE" for b in app.button))

    def test_observacao_e_residuo_parcial_nao_ocultam_demanda(self):
        _, _, env = self._formulario(role="CONSULTA")
        filtro = env["_mrp_demanda_nao_apta_mask"]
        dados = pd.DataFrame({
            "Necessidade": [3.0, 0.0, 2.0, 0.0],
            "Ação": ["CRIAR S.C. 3", "RESÍDUO PRODUTO 2", "Estoque 2", "CANCELADO 1"],
            "Resumo": ["RESÍDUO PRODUTO: 1", "RESÍDUO PRODUTO: 2", "OBS PRODUTO: RESÍDUO", "CANCELADO"],
        })
        self.assertEqual(filtro(dados).tolist(), [False, True, False, True])
