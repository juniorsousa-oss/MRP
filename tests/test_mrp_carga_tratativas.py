"""Valida os uploads na entrada real do runtime, sem acesso ao banco."""
import ast
import hashlib
import re
import unittest
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path

import pandas as pd
from openpyxl import Workbook


def _workspace_functions():
    root = Path(__file__).resolve().parents[1]
    env = {"__file__": str(root / "app_mrp.py"), "__name__": "__main__"}
    entry = (root / "app_mrp.py").read_text(encoding="utf-8")
    stop_entry = 'exec(compile(_runtime_source, "app_mrp_runtime.py", "exec"), globals(), globals())'
    assert entry.count(stop_entry) == 1
    exec(compile(entry.split(stop_entry)[0], "app_mrp.py", "exec"), env, env)
    stop_runtime = 'exec(compile(_source, "app_mrp_original.py", "exec"), globals(), globals())'
    runtime = env["_runtime_source"]
    assert runtime.count(stop_runtime) == 1
    env["__file__"] = str(root / "app_mrp_runtime.py")
    exec(compile(runtime.rsplit(stop_runtime, 1)[0], "app_mrp_runtime.py", "exec"), env, env)
    source = env["_source"]
    compile(source, "app_mrp_original.py", "exec")
    names = {
        "_texto_normalizado", "_projeto_key", "_produto_key", "_ler_carga_tratativas",
        "_carregar_tratativas_arquivo", "_carregar_tratativas_produto_arquivo",
    }
    tree = ast.parse(source)
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in functions} == names
    # Executa o bloco de cada uploader, do input ao save, como está no app compilado.
    inputs = {}
    for renderer in (n for n in tree.body if isinstance(n, ast.FunctionDef)):
        for expander in (n for n in ast.walk(renderer) if isinstance(n, ast.With)):
            ctx = expander.items[0].context_expr
            if not isinstance(ctx, ast.Call) or not isinstance(ctx.func, ast.Attribute) or ctx.func.attr != "expander":
                continue
            title = ctx.args[0] if ctx.args else None
            if isinstance(title, ast.Constant) and title.value in ("GERENCIAR CARGA — TRATATIVA DE PROJETOS", "GERENCIAR CARGA — PRODUTOS POR PROJETO"):
                inputs[title.value.rsplit(" — ", 1)[1]] = compile(ast.Module(body=expander.body, type_ignores=[]), "<upload-render>", "exec")
    assert len(inputs) == 2
    return compile(ast.Module(body=functions, type_ignores=[]), "<upload-helpers>", "exec"), inputs


def _xlsx(rows, extra_sheet=False):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    if extra_sheet:
        book.create_sheet("Segunda aba")
    stream = BytesIO()
    book.save(stream)
    stream.name = "carga.xlsx"
    return stream


def _csv(text):
    stream = BytesIO(text.encode("utf-8-sig"))
    stream.name = "carga.csv"
    return stream


class _Streamlit:
    def __init__(self, file):
        self.file = file
        self.session_state = {"auth_role": "ADMIN"}
        self.errors = []

    def file_uploader(self, *args, **kwargs):
        return self.file

    def columns(self, *args, **kwargs):
        return nullcontext(), nullcontext()

    def error(self, text):
        self.errors.append(text)

    def __getattr__(self, name):
        if name not in {"caption", "download_button", "success", "rerun"}:
            raise AttributeError(name)
        return lambda *args, **kwargs: None


class TestCargaTratativas(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.helpers, cls.inputs = _workspace_functions()

    def _executar(self, file, *, produto=False, esperado=None):
        st, gravacoes = _Streamlit(file), []

        def save(frame):
            gravacoes.append(list(frame.itertuples(index=False, name=None)))
            return len(frame)

        env = {
            "st": st, "pd": pd, "BytesIO": BytesIO, "hashlib": hashlib, "re": re,
            "excel_bytes": lambda *args, **kwargs: b"",
            "_salvar_tratativas_db": save, "_salvar_tratativas_produto_db": save,
        }
        exec(self.helpers, env, env)
        etapa = "PRODUTOS POR PROJETO" if produto else "TRATATIVA DE PROJETOS"
        exec(self.inputs[etapa], env, env)
        if esperado is None:
            self.assertFalse(gravacoes)
            self.assertEqual(len(st.errors), 1)
            self.assertEqual(st.session_state, {"auth_role": "ADMIN"})
        else:
            self.assertEqual(st.errors, [])
            self.assertEqual(gravacoes, [esperado])

    def test_modelo_projeto(self):
        self._executar(_xlsx([["Projeto", "OBS"], ["26031201001", "RESÍDUO"]]),
                       esperado=[("26031201001", "RESÍDUO")])

    def test_modelo_produto(self):
        self._executar(_xlsx([["Projeto", "Produto", "OBS"], ["26031201001", "00702404", "RESÍDUO"]]),
                       produto=True, esperado=[("26031201001", "702404", "RESÍDUO")])

    def test_prioriza_nome_e_preserva_texto_ou_observacao_vazia(self):
        self._executar(_csv('obs;projeto\n"NA";26031201001\n;26031201002\n'),
                       esperado=[("26031201001", "NA"), ("26031201002", "")])

    def test_separa_os_dois_modelos_e_bloqueia_relatorio_geral(self):
        for produto in (False, True):
            wrong = ["Projeto", "OBS"] if produto else ["Projeto", "Produto", "OBS"]
            with self.subTest(produto=produto):
                self._executar(_xlsx([wrong, ["26031201001"]]), produto=produto)
                self._executar(_xlsx([["OP", "Código", "Demanda"], ["26031201001", "00702404", 2]]), produto=produto)

    def test_falha_qualquer_linha_impede_gravacao_inteira(self):
        for ultimo in (["", "OBS"], ["26031201001", "duplicado"], ["26031201002", "=1+2"], ["26031201002", "", "extra"]):
            with self.subTest(ultimo=ultimo):
                self._executar(_xlsx([["Projeto", "OBS"], ["26031201001", "válido"], ultimo]))

    def test_bloqueia_exemplo_coluna_extra_e_multiplas_abas(self):
        self._executar(_xlsx([["Projeto", "OBS"], ["EXEMPLO", "RESÍDUO"]]))
        self._executar(_xlsx([["Projeto", "Produto", "OBS", "Saldo"], ["26031201001", "00702404", "", 2]]), produto=True)
        self._executar(_xlsx([["Projeto", "OBS"], ["26031201001", "compatível"]], extra_sheet=True))

    def test_csv_truncado_nao_vira_observacao_vazia(self):
        self._executar(_csv("Projeto;OBS\n26031201001;ok\n26031201002\n"))
