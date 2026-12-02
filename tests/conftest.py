"""Fixtures compartilhadas. Nenhum teste usa rede, APIs ou relogio do sistema."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from briefing.configuracao import carregar_configuracao, carregar_regras
from briefing.janela import RegrasJanela, calcular_janela

RAIZ = Path(__file__).resolve().parents[1]
CONFIG = RAIZ / "config"

# Instrumentacao DIAGNOSTICA de travamentos (Fase 1B.1A.2): temporizador do
# faulthandler por fase de teste e registro do teste em execucao (ver
# tests/diagnostico_travamento.py). Nao altera o comportamento dos testes.
pytest_plugins = ["diagnostico_travamento", "limite_node_ids"]
# limite_node_ids (Fase 1B.1A.5): interrompe a coleta se algum Node ID passar
# de 200 caracteres (ver tests/limite_node_ids.py).


@pytest.fixture(scope="session")
def configuracao():
    return carregar_configuracao(CONFIG)


@pytest.fixture(scope="session")
def regras() -> RegrasJanela:
    """Regras reais de config/regras.yaml (fonte unica de verdade)."""
    return carregar_regras(CONFIG / "regras.yaml").janela


@pytest.fixture(scope="session")
def janela(regras):
    def _j(ano: int, mes: int, dia: int):
        return calcular_janela(date(ano, mes, dia), regras)

    return _j
