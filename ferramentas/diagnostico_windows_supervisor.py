"""Supervisor TEMPORARIO de etapas do diagnostico Windows (Fase 1B.1A.4).

Executa UM comando (passado como argumentos, sem shell) com prazo total e
garante que a propria etapa termine:

- O PID vem diretamente do ``subprocess.Popen`` criado aqui. No Windows, o
  ``Popen`` mantem o handle do processo aberto, impedindo a reutilizacao do PID
  enquanto o supervisor existir; no POSIX, o filho recebe sessao/grupo proprio
  (``start_new_session``), e o grupo so pode conter a arvore da etapa.
- A saida do comando passa por um PIPE do supervisor e e repassada linha a
  linha (flush imediato). Descendentes que herdem essa saida NAO prendem a
  saida do passo do Actions: o supervisor sempre termina.
- Prazo excedido: coleta de processos, depois encerramento SOMENTE da arvore
  da etapa (Windows: ``taskkill /PID <pid> /T /F``; POSIX: ``killpg``). Se o
  processo ja terminou, nada e encerrado.
- Processo principal concluido, mas saida ainda aberta: descendentes
  remanescentes sao listados; no Windows, encerrados apenas os validados como
  descendentes (por PPID) e criados depois do inicio da etapa.
- Monitor (coleta de processos via PowerShell) roda com prazo proprio e saida
  em arquivo temporario (sem pipe); se nao terminar no prazo, e encerrado e a
  etapa falha explicitamente.

Codigos de saida: o do comando; 124 = prazo excedido (nunca sucesso);
125 = falha do proprio supervisor (monitor/descendentes nao encerrados).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

PREFIXO = "[diag-windows]"
COD_TIMEOUT = 124
COD_SUPERVISOR = 125
WINDOWS = sys.platform == "win32"
ROTULO_RE = re.compile(r"^[A-Za-z0-9_]{1,60}$")
PS1 = Path(__file__).resolve().with_name("diagnostico_windows_processos.ps1")
_LINHA_PROC = re.compile(r"^\[diag-windows\] PID=(\d+) PPID=(\d+) .*inicio_epoch=(\d+) .*papel=(\w+)\s*$")


def _agora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def emitir(msg: str) -> None:
    sys.stdout.write(f"{PREFIXO} {msg} {_agora()}\n")
    sys.stdout.flush()


def executar_limitado(cmd: Sequence[str], prazo_s: float, saida=subprocess.DEVNULL) -> tuple[str, int | None]:
    """Executa ``cmd`` sem shell e sem pipes, com prazo. Nunca espera sem limite.

    Retorna (estado, codigo): concluido | prazo_excedido | nao_encerrado | erro.
    """
    try:
        p = subprocess.Popen(list(cmd), stdin=subprocess.DEVNULL, stdout=saida, stderr=subprocess.STDOUT)
    except OSError:
        return "erro", None
    try:
        return "concluido", p.wait(timeout=prazo_s)
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return "nao_encerrado", None
        return "prazo_excedido", None


def comando_coleta_padrao(rotulo: str, raiz_pid: int) -> list[str] | None:
    pwsh = shutil.which("pwsh")
    if pwsh is None or not PS1.is_file():
        return None
    return [pwsh, "-NoProfile", "-NonInteractive", "-File", str(PS1), "-Rotulo", rotulo, "-RaizPid", str(raiz_pid)]


def coletar_processos(rotulo: str, raiz_pid: int, prazo_s: float = 30.0,
                      comando: Sequence[str] | None = None) -> tuple[str, list[str]]:
    """Monitor com prazo proprio; saida em arquivo (sem pipe herdavel).

    Retorna (estado, linhas [diag-windows] coletadas).
    """
    if comando is None:
        emitir(f"COLETA {rotulo} indisponivel (pwsh ausente)")
        return "indisponivel", []
    with tempfile.TemporaryFile() as arq:
        estado, cod = executar_limitado(list(comando), prazo_s, saida=arq)
        arq.seek(0)
        bruto = arq.read(256 * 1024).decode("utf-8", errors="replace")
    linhas = [l.rstrip() for l in bruto.splitlines() if l.startswith(PREFIXO)][:400]
    for l in linhas:
        print(l, flush=True)
    if estado == "concluido" and cod != 0:
        estado = "falhou"
    emitir(f"COLETA {rotulo} estado={estado} codigo={cod}")
    return estado, linhas


def descendentes_validos(linhas: Sequence[str], raiz_pid: int, inicio_epoch: float,
                         proprio_pid: int | None = None) -> list[int]:
    """PIDs marcados como descendentes da raiz, criados apos o inicio da etapa,
    excluindo o proprio supervisor e PIDs invalidos."""
    proprio = os.getpid() if proprio_pid is None else proprio_pid
    pids = []
    for l in linhas:
        m = _LINHA_PROC.match(l)
        if not m:
            continue
        pid, _ppid, criado, papel = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
        if papel != "descendente" or pid <= 0 or pid in (proprio, raiz_pid) or criado < int(inicio_epoch) - 1:
            continue
        pids.append(pid)
    return sorted(set(pids))


def encerrar_arvore(proc: subprocess.Popen, executar: Callable[..., tuple[str, int | None]] = executar_limitado) -> str:
    """Encerra SOMENTE a arvore iniciada por ``proc`` (se ainda ativo)."""
    if proc.poll() is not None:
        return "nao_necessario_processo_ja_concluido"
    if WINDOWS:
        estado, cod = executar(["taskkill", "/PID", str(proc.pid), "/T", "/F"], 30)
        return f"taskkill_{estado}_codigo_{cod}"
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # grupo proprio criado por start_new_session
        return "killpg_enviado"
    except ProcessLookupError:
        return "grupo_inexistente"
    except PermissionError:
        return "killpg_sem_permissao"


def encerrar_descendentes(raiz_pid: int, linhas: Sequence[str], inicio_epoch: float,
                          executar: Callable[..., tuple[str, int | None]] = executar_limitado) -> str:
    if not WINDOWS:
        try:
            os.killpg(raiz_pid, signal.SIGKILL)  # grupo da etapa (pgid = pid do processo criado)
            return "killpg_grupo_da_etapa"
        except ProcessLookupError:
            return "grupo_inexistente"
        except PermissionError:
            return "killpg_sem_permissao"
    pids = descendentes_validos(linhas, raiz_pid, inicio_epoch)
    if not pids:
        return "nenhum_descendente_validado"
    resultados = [executar(["taskkill", "/PID", str(p), "/T", "/F"], 30)[0] for p in pids]
    return "taskkill_descendentes_" + ",".join(f"{p}:{r}" for p, r in zip(pids, resultados))


def supervisionar(rotulo: str, comando: Sequence[str], prazo_s: float, amostra_s: float,
                  prazo_monitor_s: float = 30.0, espera_saida_s: float = 5.0,
                  comando_coleta: Callable[[str, int], list[str] | None] | None = None) -> int:
    if not ROTULO_RE.match(rotulo):
        emitir("ERRO rotulo invalido")
        return 2
    if not comando:
        emitir("ERRO comando ausente")
        return 2
    coletor = comando_coleta or comando_coleta_padrao
    inicio_epoch = time.time()
    inicio = time.monotonic()
    kw: dict = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS else {"start_new_session": True}
    try:
        proc = subprocess.Popen(list(comando), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, **kw)
    except OSError as exc:
        emitir(f"ERRO ao iniciar comando: {type(exc).__name__}")
        return COD_SUPERVISOR
    emitir(f"INICIO {rotulo} pid={proc.pid} prazo_s={prazo_s:g}")

    def repassar() -> None:
        assert proc.stdout is not None
        for linha in iter(proc.stdout.readline, b""):
            sys.stdout.write(linha.decode("utf-8", errors="replace"))
            sys.stdout.flush()

    leitor = threading.Thread(target=repassar, name="leitor", daemon=True)
    leitor.start()
    concluiu = threading.Event()
    estado_monitor: dict[str, str] = {}

    def amostrar() -> None:
        if not concluiu.wait(amostra_s):
            emitir(f"AMOSTRA {rotulo} ainda em execucao apos {amostra_s:g}s")
            estado_monitor["amostra"] = coletar_processos(f"durante_{rotulo}", proc.pid, prazo_monitor_s,
                                                          coletor(f"durante_{rotulo}", proc.pid))[0]

    monitor = threading.Thread(target=amostrar, name="monitor", daemon=True)
    monitor.start()

    motivo, rc = "concluido", None
    try:
        rc = proc.wait(timeout=prazo_s)
    except subprocess.TimeoutExpired:
        motivo = "prazo_excedido"
        emitir(f"PRAZO_EXCEDIDO {rotulo} pid={proc.pid} apos {prazo_s:g}s; encerrando somente a arvore da etapa")
        coletar_processos(f"antes_encerramento_{rotulo}", proc.pid, prazo_monitor_s, coletor(f"antes_encerramento_{rotulo}", proc.pid))
        emitir(f"ENCERRAMENTO {rotulo} resultado={encerrar_arvore(proc)}")
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            emitir(f"PROCESSO_PRINCIPAL_NAO_ENCERRADO {rotulo} pid={proc.pid}")
            motivo = "principal_nao_encerrado"
        rc = COD_TIMEOUT if motivo == "prazo_excedido" else COD_SUPERVISOR
    concluiu.set()

    leitor.join(espera_saida_s)
    if leitor.is_alive():
        emitir(f"SAIDA_AINDA_ABERTA {rotulo}: descendentes mantem a saida apos o fim do processo principal")
        _, linhas = coletar_processos(f"descendentes_{rotulo}", proc.pid, prazo_monitor_s, coletor(f"descendentes_{rotulo}", proc.pid))
        emitir(f"ENCERRAMENTO_DESCENDENTES {rotulo} resultado={encerrar_descendentes(proc.pid, linhas, inicio_epoch)}")
        leitor.join(espera_saida_s)
        if leitor.is_alive():
            emitir(f"DESCENDENTES_NAO_ENCERRADOS {rotulo}")
            motivo += "+descendentes_nao_encerrados"
            rc = rc if rc not in (0, None) else COD_SUPERVISOR
        else:
            motivo += "+descendentes_encerrados"
            rc = rc if rc not in (0, None) else COD_SUPERVISOR  # descendente preso nunca e sucesso

    monitor.join(prazo_monitor_s + 10)
    if monitor.is_alive():
        emitir(f"MONITOR_NAO_ENCERRADO {rotulo}")
        motivo += "+monitor_nao_encerrado"
        rc = rc if rc not in (0, None) else COD_SUPERVISOR
    elif estado_monitor.get("amostra") in ("prazo_excedido", "nao_encerrado"):
        motivo += f"+monitor_{estado_monitor['amostra']}"
        rc = rc if rc not in (0, None) else COD_SUPERVISOR

    emitir(f"FIM {rotulo} rc={rc} motivo={motivo} duracao_s={time.monotonic() - inicio:.1f}")
    return int(rc if rc is not None else COD_SUPERVISOR)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Supervisor temporario de etapas do diagnostico Windows")
    ap.add_argument("--rotulo", required=True)
    ap.add_argument("--prazo", type=float, required=True)
    ap.add_argument("--amostra", type=float, required=True)
    ap.add_argument("--prazo-monitor", type=float, default=30.0)
    ap.add_argument("comando", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.comando[1:] if a.comando[:1] == ["--"] else a.comando
    if not (0 < a.prazo <= 1800 and 0 < a.amostra <= 1800 and 0 < a.prazo_monitor <= 120):
        emitir("ERRO prazos invalidos")
        return 2
    rc = supervisionar(a.rotulo, cmd, a.prazo, a.amostra, a.prazo_monitor)
    sys.stdout.flush()
    # Encerra mesmo que a thread leitora esteja bloqueada em pipe herdado.
    os._exit(rc)


if __name__ == "__main__":
    raise SystemExit(main())
