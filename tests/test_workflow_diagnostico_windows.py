"""Seguranca estrutural do workflow TEMPORARIO diagnostico_windows.yml (Fases 1B.1A.3 a 1B.1A.5)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
WF = RAIZ / ".github" / "workflows" / "diagnostico_windows.yml"
PS1 = RAIZ / "ferramentas" / "diagnostico_windows_processos.ps1"
SUP = "ferramentas/diagnostico_windows_supervisor.py"
ARQ_TESTES = RAIZ / "tests" / "test_diagnostico_fontes.py"
SHAS = {
    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
}
COND_CLASSES = "!cancelled() && steps.preparo.outcome == 'success'"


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
    assert job["runs-on"] == "windows-2025"
    assert job["timeout-minutes"] == 20 < 25  # abaixo do limite do job B do ci.yml
    assert "continue-on-error" not in job and all("continue-on-error" not in p for p in job["steps"])


def test_actions_fixadas_e_checkout_sem_credenciais(job):
    assert set(re.findall(r"uses:\s*(\S+)", WF.read_text(encoding="utf-8"))) == SHAS
    for p in job["steps"]:
        if str(p.get("uses", "")).startswith("actions/checkout@"):
            assert p["with"]["persist-credentials"] is False


def test_sem_secrets_publicacao_escrita_ou_rede_externa():
    texto = "\n".join(l for l in WF.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))
    assert not re.search(
        r"\bsecrets\.|GITHUB_TOKEN|git\s+(push|commit)|upload-artifact|gh-pages|curl|wget|Invoke-WebRequest|"
        r"workflow_dispatch|pull_request_target|schedule|diagnosticar_fontes\.py|inputs\.", texto)


def test_sem_expressoes_do_github_nos_comandos(job):
    for p in job["steps"]:
        assert "${{" not in p.get("run", "")


def test_preparacao_unica_pelos_locks(job):
    (prep,) = [p for p in job["steps"] if p.get("id") == "preparo"]
    linhas = prep["run"].strip().splitlines()
    assert len(linhas) == 4 and all(l.startswith('python "$SUP"') for l in linhas)
    instala = [l for l in linhas if "pip install" in l]
    assert any("--require-hashes" in l for l in instala) and all("--no-deps" in l for l in instala)
    assert sum("pip install" in p.get("run", "") for p in job["steps"]) == 1  # sem reinstalar por classe


# Fase 1B.1A.5: K01-K12 ja aprovadas no Windows (run 46693001971); executam-se
# somente as classes ainda nao validadas, com a numeracao original.
PRIMEIRA_PENDENTE = 13


def test_uma_etapa_por_classe_pendente_na_ordem_do_arquivo(job):
    classes = re.findall(r"^class (Test\w+)", ARQ_TESTES.read_text(encoding="utf-8"), re.M)
    assert len(classes) == 19 and classes[PRIMEIRA_PENDENTE - 1] == "TestGrupoMCompressaoCrawlRetry"
    pendentes = classes[PRIMEIRA_PENDENTE - 1:]
    etapas = [p for p in job["steps"] if str(p.get("name", "")).startswith("K")]
    assert [p["name"].split(" — ")[1] for p in etapas] == pendentes
    for i, (p, c) in enumerate(zip(etapas, pendentes), PRIMEIRA_PENDENTE):
        assert p["if"] == COND_CLASSES
        assert p["run"].endswith(f'"tests/test_diagnostico_fontes.py::{c}"')
        assert f"--rotulo K{i:02d}_{c} " in p["run"]


def test_etapa_final_de_interacoes_com_arquivo_completo(job):
    nomes = [p.get("name", "") for p in job["steps"]]
    iz = next(i for i, n in enumerate(nomes) if n.startswith("Z "))
    assert iz == len(nomes) - 2  # depois de todas as classes, antes da coleta final
    z = job["steps"][iz]
    assert z["if"] == COND_CLASSES and z["run"].endswith("-ra -v tests/test_diagnostico_fontes.py")
    final = job["steps"][-1]
    assert final["if"] == "always()" and "diagnostico_windows_processos.ps1" in final["run"]


def test_todo_comando_supervisionado_com_prazo_menor_que_a_etapa(job):
    for p in job["steps"]:
        if "run" not in p or p.get("shell") == "pwsh":
            continue
        assert isinstance(p.get("timeout-minutes"), int) and p["timeout-minutes"] < job["timeout-minutes"]
        for linha in p["run"].strip().splitlines():
            m = re.match(r'python "\$SUP" --rotulo (\w+) --prazo (\d+) --amostra (\d+)(?: --prazo-monitor (\d+))? -- ', linha)
            assert m, linha
            prazo, amostra, monitor = int(m[2]), int(m[3]), int(m[4] or 30)
            # pior caso do supervisor: prazo + 2 coletas + taskkill + esperas
            assert amostra < prazo and prazo + 2 * monitor + 30 + 15 + 10 < p["timeout-minutes"] * 60, linha


def test_faulthandler_dispara_antes_do_supervisor(job):
    for p in job["steps"]:
        if str(p.get("name", "")).startswith(("K", "Z ")):
            prazo = int(re.search(r"--prazo (\d+)", p["run"])[1])
            assert int(p["env"]["BRIEFING_DIAG_TIMEOUT_S"]) < prazo


def test_env_do_workflow_aponta_para_o_supervisor(wf):
    assert wf["env"]["SUP"] == SUP and (RAIZ / SUP).is_file()


def test_script_de_processos_nao_imprime_linha_de_comando_nem_ambiente():
    t = PS1.read_text(encoding="utf-8")
    saidas = [l for l in t.splitlines() if "Write-Output" in l or l.strip().startswith("$p.ProcessId")]
    assert saidas and not any("CommandLine" in l or "$cl" in l or "env:" in l.lower() for l in saidas)
    assert "Stop-Process" not in t and "taskkill" not in t.lower() and ".Terminate(" not in t
