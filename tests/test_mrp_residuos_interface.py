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
            "_texto_normalizado", "_projeto_key", "_produto_key", "_mrp_demanda_nao_apta_mask",
        }
        funcoes = [f for f in ast.parse(montar_fonte_atual()).body if isinstance(f, ast.FunctionDef) and f.name in nomes]
        assert {f.name for f in funcoes} == nomes
        cls.codigo = compile(ast.Module(body=funcoes, type_ignores=[]), "<classificacao-ui>", "exec")

    def _formulario(self, *, remove=False, qtd="2,5", role="ADMIN", criacao=False):
        class FakeUI:
            def __init__(self):
                self.session_state = {"auth_role": role, "_mrp_compute_cache": {}}
                self.errors = []
                self.reran = False

            def expander(self, *a, **k): return nullcontext()
            def form(self, *a, **k): return nullcontext()
            def columns(self, n): return [self] * n
            def text_input(self, label, **k):
                return {"Projeto": "OP1", "Código do material": "00000123", "Quantidade de resíduo": qtd}[label]
            def form_submit_button(self, label, **k):
                return label == ("REMOVER CLASSIFICAÇÃO" if remove else "SALVAR CLASSIFICAÇÃO")
            def selectbox(self, label, options, **k): return options[0]
            def error(self, text): self.errors.append(text)
            def rerun(self): self.reran = True

        chamadas = []

        def request(method, **kwargs):
            chamadas.append((method, kwargs))
            if criacao and len(chamadas) == 1:
                return []
            return [{"projeto": "OP1", "produto": "123"}]

        ui = FakeUI()
        env = {
            "st": ui, "pd": pd, "re": re,
            "rg_mrp": pd.DataFrame({"Projeto": ["OP1"], "Código": [123], "Pendência": [4.0], "Condição": ["NORMAL"]}),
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

    def test_observacao_e_residuo_parcial_nao_ocultam_demanda(self):
        _, _, env = self._formulario(role="CONSULTA")
        filtro = env["_mrp_demanda_nao_apta_mask"]
        dados = pd.DataFrame({
            "Necessidade": [3.0, 0.0, 2.0, 0.0],
            "Ação": ["CRIAR S.C. 3", "RESÍDUO PRODUTO 2", "Estoque 2", "CANCELADO 1"],
            "Resumo": ["RESÍDUO PRODUTO: 1", "RESÍDUO PRODUTO: 2", "OBS PRODUTO: RESÍDUO", "CANCELADO"],
        })
        self.assertEqual(filtro(dados).tolist(), [False, True, False, True])
