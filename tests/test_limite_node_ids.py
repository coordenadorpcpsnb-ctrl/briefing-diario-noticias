"""Testes da protecao preventiva contra Node IDs longos (Fase 1B.1A.5).

Os controles negativos com IDs grandes rodam em subprocesso isolado, com prazo
externo; as assercoes verificam apenas TAMANHOS e marcadores, para que nenhum
ID gigante chegue aos logs do CI mesmo em caso de falha (as comparacoes usam
tamanhos e booleanos ja calculados, para que a introspeccao do pytest nao
reproduza trechos da saida).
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


def _rodar(tmp_path: Path, codigo: str, *extra: str) -> tuple[subprocess.CompletedProcess, float]:
    pasta = tmp_path / "sintetico_ids"
    pasta.mkdir()
    (pasta / "test_sintetico_ids.py").write_text(codigo, encoding="utf-8")
    amb = dict(os.environ)
    amb["PYTHONPATH"] = str(TESTS_DIR) + os.pathsep + amb.get("PYTHONPATH", "")
    amb.pop("PYTEST_ADDOPTS", None)
    inicio = time.monotonic()
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "limite_node_ids", "-q",
         "-o", "addopts=", "--rootdir", str(pasta), *extra, str(pasta)],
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
    rc = r.returncode
    assert rc != 0, f"rc={rc} tamanho_saida={len(saida)}"
    assert duracao < 90
    tamanho = len(saida)
    assert tamanho < LIMITE_SAIDA, f"saida excessiva: {tamanho} caracteres"
    reproduziu_dados = "xxxxxxxxxx" in saida
    assert not reproduziu_dados  # dados do parametro nao reproduzidos
    mensagem_ok = ("1 Node ID(s) acima do limite interno de 200" in saida
                   and "funcao=test_param ocorrencias=1 maior_tamanho=" in saida)
    assert mensagem_ok
    assert not marcador.exists()  # nenhum teste chegou a executar


def test_execucao_normal_nao_e_afetada_e_casos_preservados(tmp_path):
    codigo = (
        "import pytest\n"
        "@pytest.mark.parametrize('dado', [b'x' * 40000, b'ok'], ids=['grande', 'pequeno'])\n"
        "def test_param(dado):\n"
        "    assert len(dado) in (40000, 2)\n"
    )
    r, _ = _rodar(tmp_path, codigo)
    rc = r.returncode
    assert rc == 0, f"rc={rc}"
    assert "2 passed" in r.stdout


def test_quantidade_de_casos_do_diagnostico_preservada():
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "--co", "-q", "-p", "no:cacheprovider",
         str(TESTS_DIR / "test_diagnostico_fontes.py")],
        cwd=TESTS_DIR.parent, capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace",
    )
    rc = r.returncode
    assert rc == 0, f"rc={rc}"
    ids = [l for l in r.stdout.splitlines() if "::" in l and not l.startswith("[diag")]
    assert len(ids) == 271
    m = [l for l in ids if "::TestGrupoMCompressaoCrawlRetry::" in l]
    assert len(m) == 26
    assert sum("::test_descomprimir_erros_distintos[" in l for l in m) == 8
    assert sum("::test_classes_de_compressao_no_relatorio[" in l for l in m) == 5


def test_collect_only_com_ids_invalidos_nao_lista_ids(tmp_path):
    # Inclui um ID acima de 32.767 e um equivalente ao maior caso observado
    # (2.097.290 caracteres); a saida deve continuar pequena.
    codigo = (
        "import pytest\n"
        "@pytest.mark.parametrize('dado', [b'x' * 40000, b'y' * 2097230, b'ok'])\n"
        "def test_param(dado):\n"
        "    pass\n"
    )
    r, duracao = _rodar(tmp_path, codigo, "--collect-only")
    saida = r.stdout + r.stderr
    rc = r.returncode
    assert rc != 0, f"rc={rc} tamanho_saida={len(saida)}"
    assert duracao < 90
    tamanho = len(saida)
    assert tamanho < LIMITE_SAIDA, f"saida excessiva: {tamanho} caracteres"
    reproduziu_dados = "xxxxxxxxxx" in saida or "yyyyyyyyyy" in saida
    assert not reproduziu_dados
    listou_itens = "test_param[" in saida
    assert not listou_itens  # nenhum item listado
    mensagem_ok = "2 Node ID(s) acima do limite interno de 200" in saida and "maior_tamanho=2097" in saida
    assert mensagem_ok


def test_collect_only_com_ids_validos_lista_normalmente(tmp_path):
    codigo = (
        "import pytest\n"
        "@pytest.mark.parametrize('dado', [b'x' * 40000, b'ok'], ids=['grande', 'pequeno'])\n"
        "def test_param(dado):\n"
        "    pass\n"
    )
    r, _ = _rodar(tmp_path, codigo, "--collect-only")
    rc = r.returncode
    assert rc == 0, f"rc={rc}"
    assert "test_param[grande]" in r.stdout and "test_param[pequeno]" in r.stdout
    assert "2 tests collected" in r.stdout


def test_limite_exato_aceito_e_limite_mais_um_rejeitado_no_pytest(tmp_path):
    # Node ID 'test_sintetico_ids.py::test_p[<id>]' com exatamente 200 e 201 caracteres.
    base = len("test_sintetico_ids.py::test_p[]")
    for tamanho, esperado_ok in ((200, True), (201, False)):
        pasta = tmp_path / f"caso_{tamanho}"
        pasta.mkdir()
        ident = "i" * (tamanho - base)
        codigo = (
            "import pytest\n"
            f"@pytest.mark.parametrize('v', [1], ids=[{ident!r}])\n"
            "def test_p(v):\n"
            "    pass\n"
        )
        r, _ = _rodar(pasta, codigo)
        rc = r.returncode
        assert (rc == 0) is esperado_ok, f"tamanho={tamanho} rc={rc}"
