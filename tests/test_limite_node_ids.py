"""Testes da protecao preventiva contra Node IDs longos (Fase 1B.1A.5).

Os controles negativos com IDs grandes rodam em subprocesso isolado, com prazo
externo; as assercoes verificam apenas TAMANHOS e marcadores, para que nenhum
ID gigante chegue aos logs do CI mesmo em caso de falha.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import limite_node_ids as L

TESTS_DIR = Path(__file__).resolve().parent
LIMITE_SAIDA = 20_000


def _id(tamanho: int, arquivo: str = "tests/test_x.py", funcao: str = "TestX::test_y") -> str:
    base = f"{arquivo}::{funcao}["
    return base + "p" * (tamanho - len(base) - 1) + "]"


def test_aceita_ids_validos_e_o_limite_exato():
    assert L.violacoes(["tests/test_a.py::test_b", "tests/test_a.py::TestC::test_d[caso_1]"]) == []
    assert len(_id(200)) == 200 and L.violacoes([_id(200)]) == []


def test_rejeita_acima_do_limite():
    assert L.violacoes([_id(201)]) == [("tests/test_x.py", "TestX::test_y", 201)]


def test_rejeita_acima_do_limite_do_windows_e_o_maior_caso_observado():
    for tamanho in (32_768, 2_097_290):
        (arquivo, funcao, medido), = L.violacoes([_id(tamanho)])
        assert (arquivo, funcao, medido) == ("tests/test_x.py", "TestX::test_y", tamanho)


def test_mensagem_limitada_sem_dados_do_parametro():
    ids = [_id(2_097_290)] + [_id(300, funcao=f"TestX::test_{i}") for i in range(50)]
    msg = L.resumo(L.violacoes(ids))
    assert len(msg) < 5_000
    assert "pppppppppp" not in msg  # nada dos dados do parametro
    assert "51 Node ID(s)" in msg and "maior_tamanho=2097290" in msg and "... e mais" in msg


def test_mensagem_sanitizada():
    (achado,) = L.violacoes(["tests/t.py::test_\x1b[31m‮::error::" + "q" * 300])
    msg = L.resumo([achado])
    assert "\x1b" not in msg and "‮" not in msg and "\n::" not in msg


def test_suite_atual_respeita_o_limite(request):
    itens = request.session.items
    assert itens and max(len(i.nodeid) for i in itens) <= L.LIMITE_PADRAO


def _rodar(tmp_path: Path, codigo: str) -> tuple[subprocess.CompletedProcess, float]:
    pasta = tmp_path / "sintetico_ids"
    pasta.mkdir()
    (pasta / "test_sintetico_ids.py").write_text(codigo, encoding="utf-8")
    amb = dict(os.environ)
    amb["PYTHONPATH"] = str(TESTS_DIR) + os.pathsep + amb.get("PYTHONPATH", "")
    amb.pop("PYTEST_ADDOPTS", None)
    inicio = time.monotonic()
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "limite_node_ids", "-q",
         "-o", "addopts=", "--rootdir", str(pasta), str(pasta)],
        cwd=pasta, env=amb, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace",
    )
    return r, time.monotonic() - inicio


def test_controle_negativo_interrompe_antes_de_executar(tmp_path):
    marcador = tmp_path / "executou.txt"
    codigo = (
        "import pytest\n"
        f"MARCADOR = {str(marcador)!r}\n"
        "@pytest.mark.parametrize('dado', [b'x' * 40000, b'ok'])\n"
        "def test_param(dado):\n"
        "    open(MARCADOR, 'a').write('x')\n"
    )
    r, duracao = _rodar(tmp_path, codigo)
    saida = r.stdout + r.stderr
    assert r.returncode != 0, f"rc={r.returncode} tamanho_saida={len(saida)}"
    assert duracao < 90
    assert len(saida) < LIMITE_SAIDA, f"saida excessiva: {len(saida)} caracteres"
    assert "xxxxxxxxxx" not in saida  # dados do parametro nao reproduzidos
    assert "1 Node ID(s) acima do limite interno de 200" in saida
    assert "funcao=test_param ocorrencias=1 maior_tamanho=" in saida
    assert not marcador.exists()  # nenhum teste chegou a executar


def test_execucao_normal_nao_e_afetada_e_casos_preservados(tmp_path):
    codigo = (
        "import pytest\n"
        "@pytest.mark.parametrize('dado', [b'x' * 40000, b'ok'], ids=['grande', 'pequeno'])\n"
        "def test_param(dado):\n"
        "    assert len(dado) in (40000, 2)\n"
    )
    r, _ = _rodar(tmp_path, codigo)
    assert r.returncode == 0, f"rc={r.returncode} tamanho_saida={len(r.stdout + r.stderr)}"
    assert "2 passed" in r.stdout


def test_quantidade_de_casos_do_diagnostico_preservada():
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "--co", "-q", "-p", "no:cacheprovider",
         str(TESTS_DIR / "test_diagnostico_fontes.py")],
        cwd=TESTS_DIR.parent, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace",
    )
    assert r.returncode == 0, f"rc={r.returncode}"
    ids = [l for l in r.stdout.splitlines() if "::" in l and not l.startswith("[diag")]
    assert len(ids) == 271
    m = [l for l in ids if "::TestGrupoMCompressaoCrawlRetry::" in l]
    assert len(m) == 26
    assert sum("::test_descomprimir_erros_distintos[" in l for l in m) == 8
    assert sum("::test_classes_de_compressao_no_relatorio[" in l for l in m) == 5
