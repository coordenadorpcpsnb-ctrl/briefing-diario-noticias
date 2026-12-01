"""Instrumentacao DIAGNOSTICA de travamentos da suite (Fase 1B.1A.2).

NAO e correcao de codigo de producao. Objetivo: quando um teste travar (no
CI Windows, por exemplo), registrar QUAL teste e EM QUE FASE travou e os
tracebacks de todas as threads Python, encerrando o processo em vez de
consumir o timeout inteiro do job.

Mecanismo (somente biblioteca padrao):

- ``faulthandler.dump_traceback_later(T, exit=True, file=<stderr real>)`` e
  armado antes de CADA fase (coleta, setup, call, teardown, fim da sessao) e
  cancelado no ``finally`` da mesma fase; nunca fica ativo entre testes.
- Ao estourar, o faulthandler (thread C) escreve os tracebacks e chama
  ``_exit(1)``: encerramento ABRUPTO, sem finalizadores. E um recurso de
  ultimo caso, apenas diagnostico.
- A saida vai para uma copia (``os.dup``) do stderr original, obtida com a
  captura do pytest suspensa; por isso nao e engolida pela captura de saida.
- Linhas ``[diag-travamento]`` com flush imediato registram inicio de sessao,
  coleta, cada fase de cada teste (Node ID) e conclusao. Por padrao so no
  Windows (alvo da investigacao); no Linux somente o temporizador fica ativo.
- Apos ``pytest_unconfigure`` (execucao pela linha de comando), um ultimo
  temporizador cobre o encerramento do interpretador (ex.: thread nao daemon
  que nunca termina); ele e cancelado por ``atexit`` em saida normal.

Variaveis de ambiente (opcionais, so para o teste sintetico/diagnostico):
- ``BRIEFING_DIAG_TIMEOUT_S``: segundos (0 < T <= 600; padrao 120).
- ``BRIEFING_DIAG_LOG_TESTES``: "1" forca as linhas por fase; "0" desliga.

Nao registra variaveis de ambiente, credenciais nem conteudo externo: apenas
Node IDs (sanitizados), fases, horarios, PID e versao do Python.
"""

from __future__ import annotations

import atexit
import faulthandler
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any

import pytest

PREFIXO = "[diag-travamento]"
VAR_TIMEOUT = "BRIEFING_DIAG_TIMEOUT_S"
VAR_LOG = "BRIEFING_DIAG_LOG_TESTES"
TIMEOUT_PADRAO_S = 120.0
TIMEOUT_MAXIMO_S = 600.0

_estado: dict[str, Any] = {
    "arquivo": None,      # copia do stderr original (objeto de arquivo)
    "timeout": TIMEOUT_PADRAO_S,
    "log": False,
    "armado": None,       # rotulo da fase com temporizador ativo, ou None
    "ativo": False,       # False se faulthandler_timeout do pytest estiver em uso
    "armacoes": 0,
    "cancelamentos": 0,
}

_IMPRIMIVEL = re.compile(r"[^\x20-\x7e]")


def timeout_configurado(ambiente: Any = None) -> float:
    amb = os.environ if ambiente is None else ambiente
    bruto = amb.get(VAR_TIMEOUT, "")
    try:
        valor = float(bruto) if bruto else TIMEOUT_PADRAO_S
    except ValueError:
        return TIMEOUT_PADRAO_S
    return valor if 0 < valor <= TIMEOUT_MAXIMO_S else TIMEOUT_PADRAO_S


def log_habilitado(ambiente: Any = None, plataforma: str | None = None) -> bool:
    amb = os.environ if ambiente is None else ambiente
    v = amb.get(VAR_LOG, "")
    if v in ("0", "1"):
        return v == "1"
    return (plataforma or sys.platform) == "win32"


def sanitizar(texto: Any, limite: int = 300) -> str:
    """ASCII imprimivel apenas (Node IDs podem conter parametros arbitrarios)."""
    s = _IMPRIMIVEL.sub("?", str(texto))
    return s if len(s) <= limite else s[:limite] + "...(truncado)"


def _emitir(mensagem: str, forcar: bool = False) -> None:
    arq = _estado["arquivo"]
    if arq is None or not (_estado["log"] or forcar):
        return
    agora = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    try:
        arq.write(f"{PREFIXO} {agora} {sanitizar(mensagem, 600)}\n")
        arq.flush()
    except (OSError, ValueError):  # pragma: no cover - stderr indisponivel
        pass


def armar(rotulo: str) -> None:
    """Arma o temporizador para a fase ``rotulo`` (cancela qualquer anterior)."""
    arq = _estado["arquivo"]
    if arq is None or not _estado["ativo"]:
        return
    faulthandler.cancel_dump_traceback_later()
    faulthandler.dump_traceback_later(_estado["timeout"], repeat=False, file=arq, exit=True)
    _estado["armado"] = rotulo
    _estado["armacoes"] += 1


def desarmar() -> None:
    if not _estado["ativo"]:
        return
    faulthandler.cancel_dump_traceback_later()
    _estado["armado"] = None
    _estado["cancelamentos"] += 1


def _fase(fase: str, nodeid: str):
    _emitir(f"FASE {fase} {nodeid}")
    armar(f"{fase}:{nodeid}")


# ---------------------------------------------------------------- hooks
def pytest_configure(config: pytest.Config) -> None:
    timeout_pytest = 0.0
    try:
        timeout_pytest = float(config.getini("faulthandler_timeout") or 0)
    except (ValueError, KeyError):  # pragma: no cover
        timeout_pytest = 0.0
    # Captura do pytest suspensa neste ponto: fd 2 e o stderr real.
    fd = os.dup(sys.__stderr__.fileno() if sys.__stderr__ is not None else 2)
    _estado["arquivo"] = os.fdopen(fd, "w", buffering=1, encoding="ascii", errors="replace")
    _estado["timeout"] = timeout_configurado()
    _estado["log"] = log_habilitado()
    # Nao interfere no temporizador do proprio pytest, se configurado.
    _estado["ativo"] = timeout_pytest <= 0
    _emitir(
        f"SESSAO configurada pid={os.getpid()} python={sys.version.split()[0]} plataforma={sys.platform} "
        f"timeout_s={_estado['timeout']:g} ativo={_estado['ativo']}",
        forcar=True,
    )


@pytest.hookimpl(wrapper=True)
def pytest_collection(session: pytest.Session):
    _emitir("COLETA inicio")
    armar("coleta")
    try:
        return (yield)
    finally:
        desarmar()
        _emitir(f"COLETA fim itens={len(getattr(session, 'items', []) or [])}")


def pytest_runtest_logstart(nodeid: str, location: Any) -> None:
    _emitir(f"INICIO {nodeid}")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item):
    _fase("setup", item.nodeid)
    try:
        return (yield)
    finally:
        desarmar()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item):
    _fase("call", item.nodeid)
    try:
        return (yield)
    finally:
        desarmar()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: Any):
    _fase("teardown", item.nodeid)
    try:
        return (yield)
    finally:
        desarmar()


def pytest_runtest_logfinish(nodeid: str, location: Any) -> None:
    _emitir(f"FIM {nodeid} temporizador_ativo={_estado['armado'] is not None}")


@pytest.hookimpl(wrapper=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: Any):
    armar("fim_da_sessao")
    try:
        return (yield)
    finally:
        desarmar()


def _execucao_por_linha_de_comando() -> bool:
    arg0 = os.path.normcase(os.path.basename(os.path.dirname(sys.argv[0] or ""))) if sys.argv else ""
    nome = os.path.normcase(os.path.basename(sys.argv[0] or "")) if sys.argv else ""
    return arg0 == "pytest" or nome.startswith(("pytest", "py.test"))


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    _emitir(f"SESSAO encerrada armacoes={_estado['armacoes']} cancelamentos={_estado['cancelamentos']}", forcar=True)
    if _estado["arquivo"] is None:
        return
    if _estado["ativo"] and _execucao_por_linha_de_comando():
        # Cobre travamento no encerramento do interpretador (threads nao
        # daemon). atexit roda depois de threading._shutdown: em saida normal
        # cancela; se o shutdown travar, o temporizador dispara.
        armar("encerramento_do_interpretador")
        atexit.register(desarmar)
        return
    arq, _estado["arquivo"] = _estado["arquivo"], None
    try:
        arq.close()
    except OSError:  # pragma: no cover
        pass
