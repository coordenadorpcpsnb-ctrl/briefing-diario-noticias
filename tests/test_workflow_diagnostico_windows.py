"""Seguranca estrutural do workflow TEMPORARIO diagnostico_windows.yml (Fase 1B.1A.3)."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
WF = RAIZ / ".github" / "workflows" / "diagnostico_windows.yml"
ETAPA = RAIZ / "ferramentas" / "diagnostico_windows_etapa.sh"
PS1 = RAIZ / "ferramentas" / "diagnostico_windows_processos.ps1"
SHAS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
}


@pytest.fixture(scope="module")
def wf() -> dict:
    return yaml.safe_load(WF.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def job(wf) -> dict:
    (j,) = wf["jobs"].values()
    return j


def test_gatilho_somente_pull_request_para_main(wf):
    g = wf.get("on", wf.get(True))
    assert set(g) == {"pull_request"} and g["pull_request"] == {"branches": ["main"]}


def test_restrito_a_pr_2(job):
    assert job["if"] == "github.event.pull_request.number == 2"


def test_permissoes_concorrencia_runner_timeout(wf, job):
    assert wf["permissions"] == {"contents": "read"} and "permissions" not in job
    assert wf["concurrency"] == {"group": "diagnostico-windows", "cancel-in-progress": True}
    assert job["runs-on"] == "windows-2025" and job["timeout-minutes"] == 15
    assert "continue-on-error" not in job and all("continue-on-error" not in p for p in job["steps"])


def test_actions_fixadas_e_checkout_sem_credenciais(job):
    texto = WF.read_text(encoding="utf-8")
    assert set(re.findall(r"uses:\s*(\S+)", texto)) == SHAS
    for p in job["steps"]:
        if str(p.get("uses", "")).startswith("actions/checkout@"):
            assert p["with"]["persist-credentials"] is False


def test_sem_secrets_publicacao_escrita_ou_rede_externa():
    texto = "\n".join(l for l in WF.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
    assert not re.search(
        r"\bsecrets\.|GITHUB_TOKEN|git\s+(push|commit)|upload-artifact|gh-pages|curl|wget|Invoke-WebRequest|"
        r"workflow_dispatch|pull_request_target|schedule|diagnosticar_fontes\.py|inputs\.", texto)


def test_cada_etapa_tem_timeout_proprio_menor_que_o_job(job):
    etapas = [p for p in job["steps"] if "run" in p]
    assert all(isinstance(p.get("timeout-minutes"), int) and p["timeout-minutes"] < job["timeout-minutes"] for p in etapas)
    final = etapas[-1]
    assert final["if"] == "always()" and "diagnostico_windows_processos.ps1" in final["run"]


def test_etapas_na_ordem_pedida(job):
    nomes = [p["name"][:2] for p in job["steps"] if "run" in p]
    assert nomes == ["A ", "B ", "C ", "D ", "E ", "F ", "G ", "H ", "I1", "I2", "J ", "Co"]


def test_sem_expressoes_do_github_nos_comandos(job):
    for p in job["steps"]:
        assert "${{" not in p.get("run", "")


def test_instalacao_pelos_locks_com_hashes(job):
    linhas = [l for p in job["steps"] for l in p.get("run", "").splitlines() if "pip install" in l]
    assert linhas and all("--require-hashes" in l or "--no-deps" in l for l in linhas)


def test_script_de_processos_nao_imprime_linha_de_comando_nem_ambiente():
    t = PS1.read_text(encoding="utf-8")
    saidas = [l for l in t.splitlines() if "Write-Output" in l or l.strip().startswith("$p.ProcessId")]
    assert saidas and not any("CommandLine" in l or "$cl" in l or "env:" in l.lower() for l in saidas)
    assert "Stop-Process" not in t and "taskkill" not in t.lower() and ".Terminate(" not in t


def test_wrapper_marcadores_codigo_de_saida_e_validacao(tmp_path):
    bash = shutil.which("bash")
    if bash is None or sys.platform == "win32":
        # No Windows o wrapper e exercitado pelo proprio workflow; aqui basta a sintaxe.
        assert ETAPA.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash")
        return
    amb = {"PATH": "/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path)}
    ok = subprocess.run([bash, str(ETAPA), "X1", "1", "sleep", "2"], capture_output=True, text=True, env=amb, timeout=30)
    assert ok.returncode == 0
    for marca in ("[diag-windows] INICIO X1", "[diag-windows] AMOSTRA X1", "[diag-windows] FIM X1 rc=0",
                  "[diag-windows] SAIDA_DO_PASSO X1 rc=0"):
        assert marca in ok.stdout
    falha = subprocess.run([bash, str(ETAPA), "X2", "30", "false"], capture_output=True, text=True, env=amb, timeout=30)
    assert falha.returncode == 1 and "FIM X2 rc=1" in falha.stdout and "AMOSTRA" not in falha.stdout
    for args in (["a;b", "1", "true"], ["X3", "1s", "true"], ["X4", "1"]):
        r = subprocess.run([bash, str(ETAPA), *args], capture_output=True, text=True, env=amb, timeout=30)
        assert r.returncode == 2
    assert not list(tmp_path.glob("diag-*"))  # bandeiras removidas
