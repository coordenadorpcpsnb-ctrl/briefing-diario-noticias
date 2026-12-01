"""Validacao da instrumentacao de travamentos (Fase 1B.1A.2).

Os cenarios de travamento sao SINTETICOS e rodam ISOLADOS em subprocesso
(``python -m pytest`` sobre arquivos gerados em ``tmp_path``), com prazo
reduzido (``BRIEFING_DIAG_TIMEOUT_S``) e timeout externo em ``subprocess.run``.
Nenhum teste da suite principal trava de proposito; nada usa rede.
"""

from __future__ import annotations

import faulthandler
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import diagnostico_travamento as DT

TESTS_DIR = Path(__file__).resolve().parent
PRAZO_SINTETICO_S = 3
TIMEOUT_EXTERNO_S = 90

CONFTEST_SINTETICO = "pytest_plugins = ['diagnostico_travamento']\n"

CENARIOS = {
    "call": (
        "import threading\n"
        "def test_normal():\n    assert True\n"
        "def test_trava_call():\n    threading.Event().wait()\n"
    ),
    "setup": (
        "import threading, pytest\n"
        "@pytest.fixture\ndef trava():\n    threading.Event().wait()\n    yield\n"
        "def test_normal():\n    assert True\n"
        "def test_trava_setup(trava):\n    pass\n"
    ),
    "teardown": (
        "import threading, pytest\n"
        "@pytest.fixture\ndef trava():\n    yield\n    threading.Event().wait()\n"
        "def test_normal():\n    assert True\n"
        "def test_trava_teardown(trava):\n    pass\n"
    ),
    "coleta": (
        "import threading\n"
        "threading.Event().wait()\n"
        "def test_nunca():\n    pass\n"
    ),
    "encerramento": (
        "import threading\n"
        "def test_deixa_thread_nao_daemon():\n"
        "    threading.Thread(target=threading.Event().wait, daemon=False).start()\n"
    ),
}


def _rodar_sintetico(tmp_path: Path, codigo: str, prazo: float = PRAZO_SINTETICO_S):
    pasta = tmp_path / "sintetico"
    pasta.mkdir()
    (pasta / "conftest.py").write_text(CONFTEST_SINTETICO, encoding="utf-8")
    (pasta / "test_sintetico.py").write_text(codigo, encoding="utf-8")
    amb = dict(os.environ)
    amb["PYTHONPATH"] = str(TESTS_DIR) + os.pathsep + amb.get("PYTHONPATH", "")
    amb[DT.VAR_TIMEOUT] = str(prazo)
    amb[DT.VAR_LOG] = "1"
    amb.pop("PYTEST_ADDOPTS", None)
    inicio = time.monotonic()
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-o", "addopts=", "--rootdir", str(pasta), str(pasta)],
        cwd=pasta, env=amb, capture_output=True, text=True, timeout=TIMEOUT_EXTERNO_S,
        encoding="utf-8", errors="replace",
    )
    return r, time.monotonic() - inicio, pasta


def _processos_com(marcador: str) -> list[str]:
    """Linux: processos remanescentes cujo cmdline contenha ``marcador``."""
    achados = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit() or int(d.name) == os.getpid():
            continue
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if marcador in cmd:
            achados.append(f"{d.name}: {cmd[:200]}")
    return achados


@pytest.mark.parametrize("cenario,fase,nodeid,no_traceback", [
    ("call", "FASE call", "test_sintetico.py::test_trava_call", "in test_trava_call"),
    ("setup", "FASE setup", "test_sintetico.py::test_trava_setup", "in trava"),
    ("teardown", "FASE teardown", "test_sintetico.py::test_trava_teardown", "in trava"),
    ("coleta", "COLETA inicio", None, "test_sintetico.py"),
    ("encerramento", "SESSAO encerrada", None, "in _shutdown"),  # thread nao daemon no fim do interpretador
])
def test_travamento_sintetico_e_interrompido_com_traceback(tmp_path, cenario, fase, nodeid, no_traceback):
    r, duracao, pasta = _rodar_sintetico(tmp_path, CENARIOS[cenario])
    err = r.stderr
    assert r.returncode != 0, err[-2000:]
    assert duracao < 60, f"encerramento nao limitado ({duracao:.1f} s)"
    assert "SESSAO configurada" in err and f"timeout_s={PRAZO_SINTETICO_S}" in err
    assert fase in err
    if nodeid:
        assert f"INICIO {nodeid}" in err and f"{fase} {nodeid}" in err
        assert f"FIM {nodeid}" not in err  # o teste travado nao concluiu
        assert "FIM test_sintetico.py::test_normal temporizador_ativo=False" in err
    # Traceback do faulthandler com a linha bloqueada, depois das marcas de fase.
    assert f"Timeout ({PRAZO_SINTETICO_S // 3600}:{PRAZO_SINTETICO_S // 60 % 60:02d}:{PRAZO_SINTETICO_S % 60:02d})!" in err
    assert "Thread 0x" in err or "Current thread 0x" in err
    assert no_traceback in err.split("Timeout (")[1]
    assert err.rindex(fase) < err.index("Timeout (")
    if sys.platform.startswith("linux"):
        assert _processos_com(str(pasta)) == []  # nenhum processo remanescente


def test_suite_normal_nao_e_afetada_e_temporizador_rearma_por_fase(tmp_path):
    # Cada teste dura ~1/2 do prazo; somados excedem o prazo. Se o temporizador
    # nao fosse cancelado/rearmado por fase, a sessao seria interrompida.
    codigo = (
        "import time, pytest\n"
        "@pytest.fixture\ndef lenta():\n    time.sleep(1.2)\n    yield\n    time.sleep(1.2)\n"
        + "".join(f"def test_{i}(lenta):\n    time.sleep(1.2)\n" for i in range(3))
    )
    r, duracao, pasta = _rodar_sintetico(tmp_path, codigo, prazo=PRAZO_SINTETICO_S)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert "3 passed" in r.stdout
    assert duracao > PRAZO_SINTETICO_S  # a sessao inteira excedeu o prazo de uma fase
    assert "Timeout (" not in r.stderr
    assert r.stderr.count("temporizador_ativo=False") == 3
    assert "SESSAO encerrada armacoes=11 cancelamentos=11" in r.stderr  # coleta + 3x3 fases + fim


def test_temporizador_ativo_somente_durante_a_fase(request):
    # Durante a fase call deste proprio teste, o temporizador esta armado.
    assert DT._estado["arquivo"] is not None
    if DT._estado["ativo"]:
        assert DT._estado["armado"] == f"call:{request.node.nodeid}"


def test_armar_e_desarmar_cancelam_o_temporizador():
    if not DT._estado["ativo"] or DT._estado["arquivo"] is None:
        pytest.fail("instrumentacao inativa nesta sessao")
    anterior = DT._estado["armado"]
    try:
        DT.armar("teste-unitario")
        assert DT._estado["armado"] == "teste-unitario"
        DT.desarmar()
        assert DT._estado["armado"] is None
    finally:
        if anterior:
            DT.armar(anterior)  # restaura a protecao desta fase
    # faulthandler continua habilitado pelo plugin do proprio pytest (nao foi alterado)
    assert faulthandler.is_enabled()


@pytest.mark.parametrize("valor,esperado", [("", 120.0), ("3", 3.0), ("0", 120.0), ("-5", 120.0), ("abc", 120.0),
                                            ("601", 120.0), ("600", 600.0)])
def test_timeout_configurado(valor, esperado):
    assert DT.timeout_configurado({DT.VAR_TIMEOUT: valor}) == esperado


@pytest.mark.parametrize("valor,plataforma,esperado", [("", "win32", True), ("", "linux", False), ("1", "linux", True),
                                                       ("0", "win32", False), ("x", "win32", True)])
def test_log_habilitado(valor, plataforma, esperado):
    assert DT.log_habilitado({DT.VAR_LOG: valor}, plataforma) is esperado


def test_sanitizacao_do_node_id():
    assert DT.sanitizar("t.py::f[\x1b[31m‮::error::x\n]") == "t.py::f[?[31m?::error::x?]"
    assert DT.sanitizar("a" * 500).endswith("...(truncado)")
