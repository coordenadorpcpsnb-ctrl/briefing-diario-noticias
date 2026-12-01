"""Testes OFFLINE do supervisor temporario do diagnostico Windows (Fase 1B.1A.4).

Todos os cenarios bloqueantes rodam em processos filhos com prazo curto,
supervisionados; nenhum teste depende de rede. Cenarios que exigem Windows
(taskkill, coleta via PowerShell) sao exercitados no workflow remoto.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
SCRIPT = RAIZ / "ferramentas" / "diagnostico_windows_supervisor.py"
_spec = importlib.util.spec_from_file_location("diagnostico_windows_supervisor", SCRIPT)
SUP = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(SUP)  # type: ignore[union-attr]

PY = sys.executable
SEM_COLETA = lambda rotulo, pid: None  # noqa: E731 - coleta indisponivel (deterministico)


def _py(codigo: str) -> list[str]:
    return [PY, "-c", codigo]


def _vivo(pid: int) -> bool:
    if sys.platform == "win32":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, timeout=30)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # zumbi conta como encerrado
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


def _processos_linux_com(marcador: str) -> list[str]:
    if not sys.platform.startswith("linux"):
        return []
    achados = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit() and int(d.name) != os.getpid():
            try:
                cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
                estado = (d / "stat").read_text().split()[2]
            except OSError:
                continue
            if marcador in cmd and estado != "Z":
                achados.append(cmd[:120])
    return achados


def test_comando_normal_registra_marcadores(capsys):
    rc = SUP.supervisionar("N1", _py("print('saida-normal')"), prazo_s=30, amostra_s=20, comando_coleta=SEM_COLETA)
    out = capsys.readouterr().out
    assert rc == 0
    assert "[diag-windows] INICIO N1 pid=" in out and "saida-normal" in out
    assert "[diag-windows] FIM N1 rc=0 motivo=concluido" in out and "AMOSTRA" not in out


def test_codigo_de_saida_preservado(capsys):
    assert SUP.supervisionar("F1", _py("raise SystemExit(3)"), 30, 20, comando_coleta=SEM_COLETA) == 3
    assert "FIM F1 rc=3 motivo=concluido" in capsys.readouterr().out


def test_prazo_excedido_e_falha_e_encerra_a_arvore(capsys):
    marcador = "marcador-prazo-excedido-1b1a4"
    inicio = time.monotonic()
    rc = SUP.supervisionar("P1", _py(f"import time; x='{marcador}'; time.sleep(60)"), 2, 1, comando_coleta=SEM_COLETA)
    out = capsys.readouterr().out
    assert rc == SUP.COD_TIMEOUT != 0  # timeout nunca e sucesso
    assert time.monotonic() - inicio < 30
    assert "PRAZO_EXCEDIDO P1" in out and "ENCERRAMENTO P1 resultado=" in out and "motivo=prazo_excedido" in out
    assert "AMOSTRA P1 ainda em execucao" in out
    assert _processos_linux_com(marcador) == []


def test_descendente_que_nao_termina_nao_prende_a_etapa(capsys):
    marcador = "marcador-descendente-1b1a4"
    codigo = (f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
              f"\"import time; x='{marcador}'; time.sleep(60)\"]); print('principal-saiu', flush=True)")
    inicio = time.monotonic()
    rc = SUP.supervisionar("D1", _py(codigo), 30, 25, espera_saida_s=2, comando_coleta=SEM_COLETA)
    out = capsys.readouterr().out
    assert time.monotonic() - inicio < 30
    assert "principal-saiu" in out and "SAIDA_AINDA_ABERTA D1" in out
    assert rc == SUP.COD_SUPERVISOR  # descendente preso nunca e sucesso
    if sys.platform != "win32":
        assert "resultado=killpg_grupo_da_etapa" in out
        time.sleep(0.5)
        assert _processos_linux_com(marcador) == []


def test_monitor_que_nao_termina_e_encerrado_e_falha(capsys):
    lento = lambda rotulo, pid: _py("import time; time.sleep(60)")  # noqa: E731
    inicio = time.monotonic()
    rc = SUP.supervisionar("M1", _py("import time; time.sleep(4)"), 30, 0.5, prazo_monitor_s=1, comando_coleta=lento)
    out = capsys.readouterr().out
    assert time.monotonic() - inicio < 30
    assert "COLETA durante_M1 estado=prazo_excedido" in out
    assert rc == SUP.COD_SUPERVISOR and "monitor_prazo_excedido" in out


def test_falha_da_coleta_e_registrada_sem_mascarar_o_resultado(capsys):
    falha = lambda rotulo, pid: _py("print('[diag-windows] PROCESSOS x'); raise SystemExit(7)")  # noqa: E731
    rc = SUP.supervisionar("C1", _py("import time; time.sleep(2)"), 30, 0.5, comando_coleta=falha)
    out = capsys.readouterr().out
    assert "COLETA durante_C1 estado=falhou codigo=7" in out
    assert "[diag-windows] PROCESSOS x" in out
    assert rc == 0  # a coleta falhou, mas o comando principal terminou normalmente


def test_principal_ja_concluido_nao_e_encerrado():
    p = subprocess.Popen(_py("pass"))
    p.wait(timeout=30)
    chamadas = []
    resultado = SUP.encerrar_arvore(p, executar=lambda *a, **k: chamadas.append(a) or ("concluido", 0))
    assert resultado == "nao_necessario_processo_ja_concluido" and chamadas == []


def test_descendentes_validos_filtra_pids_invalidos_alheios_e_antigos():
    inicio = 1_800_000_000
    linhas = [
        "[diag-windows] PID=500 PPID=100 nome=python.exe pai=x inicio_utc=00:00:00 inicio_epoch=1800000005 categoria=outro papel=descendente",
        "[diag-windows] PID=0 PPID=100 nome=a inicio_epoch=1800000005 categoria=outro papel=descendente",
        "[diag-windows] PID=100 PPID=1 nome=raiz inicio_epoch=1800000001 categoria=outro papel=raiz",
        "[diag-windows] PID=600 PPID=100 nome=velho inicio_epoch=1799999000 categoria=outro papel=descendente",  # PID reutilizado
        "[diag-windows] PID=700 PPID=9 nome=alheio inicio_epoch=1800000005 categoria=outro papel=fora_da_etapa",
        "[diag-windows] PID=42 PPID=100 nome=sup inicio_epoch=1800000005 categoria=outro papel=descendente",
        "[diag-windows] PID=abc PPID=100 papel=descendente",
        "lixo",
    ]
    assert SUP.descendentes_validos(linhas, raiz_pid=100, inicio_epoch=inicio, proprio_pid=42) == [500]
    assert SUP.descendentes_validos([], 100, inicio, 42) == []


def test_pid_inexistente_nao_dispara_encerramento_indiscriminado():
    p = subprocess.Popen(_py("pass"))
    p.wait(timeout=30)
    # Processo inexistente: nada a encerrar; grupo inexistente no POSIX.
    assert SUP.encerrar_arvore(p) == "nao_necessario_processo_ja_concluido"
    if sys.platform != "win32":
        assert SUP.encerrar_descendentes(p.pid, [], time.time()) in ("grupo_inexistente", "killpg_sem_permissao")


def test_processo_alheio_nao_e_encerrado(capsys):
    alheio = subprocess.Popen(_py("import time; time.sleep(60)"), start_new_session=(sys.platform != "win32"))
    try:
        rc = SUP.supervisionar("A1", _py("import time; time.sleep(60)"), 2, 1, comando_coleta=SEM_COLETA)
        assert rc == SUP.COD_TIMEOUT
        assert alheio.poll() is None and _vivo(alheio.pid)
    finally:
        alheio.kill()
        alheio.wait(timeout=30)


@pytest.mark.parametrize("args", [
    ["--rotulo", "a;b", "--prazo", "5", "--amostra", "1", "--", PY, "-c", "pass"],
    ["--rotulo", "OK", "--prazo", "0", "--amostra", "1", "--", PY, "-c", "pass"],
    ["--rotulo", "OK", "--prazo", "5", "--amostra", "1"],
])
def test_cli_recusa_parametros_invalidos(args):
    r = subprocess.run([PY, str(SCRIPT), *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "ERRO" in r.stdout


def test_cli_timeout_termina_o_proprio_supervisor():
    inicio = time.monotonic()
    r = subprocess.run([PY, str(SCRIPT), "--rotulo", "CLI1", "--prazo", "2", "--amostra", "1", "--prazo-monitor", "20",
                        "--", PY, "-c", "import time; time.sleep(60)"], capture_output=True, text=True, timeout=120)
    assert r.returncode == SUP.COD_TIMEOUT
    assert time.monotonic() - inicio < 90
    assert "FIM CLI1 rc=124 motivo=prazo_excedido" in r.stdout
