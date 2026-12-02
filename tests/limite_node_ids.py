"""Protecao preventiva contra Node IDs excessivamente longos (Fase 1B.1A.5).

Motivo: o pytest grava o Node ID inteiro em ``PYTEST_CURRENT_TEST`` a cada
fase; no Windows, o CPython recusa variaveis de ambiente com mais de 32.767
caracteres, e IDs gigantes tambem geram saidas enormes nos logs do CI.
Parametros com bytes grandes sem ``ids=`` explicitos produziam IDs de ate
2.097.290 caracteres.

Regra interna (NAO e limite tecnico do pytest): Node ID com no maximo
``LIMITE_PADRAO`` caracteres. A verificacao roda na COLETA
(``pytest_collection_modifyitems``), antes de qualquer teste executar, e
interrompe a sessao com ``pytest.UsageError`` (codigo de saida diferente de
zero), inclusive com ``--collect-only`` (a lista de itens e esvaziada antes de
abortar, para que os IDs invalidos nao sejam listados). A mensagem e curta e sanitizada: arquivo, funcao, maior tamanho e
quantidade de ocorrencias; nunca reproduz o ID nem os dados do parametro.
Nao altera IDs nem a quantidade de casos.
"""

from __future__ import annotations

import re
from typing import Iterable

import pytest

LIMITE_PADRAO = 200
MAX_GRUPOS_NA_MENSAGEM = 20
_IMPRIMIVEL = re.compile(r"[^A-Za-z0-9_./:-]")


def _sanitizar(texto: str, limite: int = 120) -> str:
    s = _IMPRIMIVEL.sub("?", texto)
    return s if len(s) <= limite else s[:limite] + "...(truncado)"


def violacoes(nodeids: Iterable[str], limite: int = LIMITE_PADRAO) -> list[tuple[str, str, int]]:
    """Lista (arquivo, funcao, tamanho) dos Node IDs acima de ``limite``.

    A funcao e o trecho antes do primeiro ``[`` (parametros descartados).
    """
    achados = []
    for nodeid in nodeids:
        tamanho = len(nodeid)
        if tamanho <= limite:
            continue
        base = nodeid.split("[", 1)[0]
        arquivo, _, funcao = base.partition("::")
        achados.append((arquivo, funcao, tamanho))
    return achados


def resumo(achados: list[tuple[str, str, int]], limite: int = LIMITE_PADRAO) -> str:
    """Mensagem curta e limitada (sem IDs nem dados de parametros)."""
    grupos: dict[tuple[str, str], list[int]] = {}
    for arquivo, funcao, tamanho in achados:
        grupos.setdefault((arquivo, funcao), []).append(tamanho)
    linhas = [f"{len(achados)} Node ID(s) acima do limite interno de {limite} caracteres "
              f"(use ids= curtos e explicitos no parametrize):"]
    ordenados = sorted(grupos.items(), key=lambda g: (-max(g[1]), g[0]))  # piores casos primeiro
    for (arquivo, funcao), tamanhos in ordenados[:MAX_GRUPOS_NA_MENSAGEM]:
        linhas.append(f"  arquivo={_sanitizar(arquivo)} funcao={_sanitizar(funcao)} "
                      f"ocorrencias={len(tamanhos)} maior_tamanho={max(tamanhos)}")
    if len(grupos) > MAX_GRUPOS_NA_MENSAGEM:
        linhas.append(f"  ... e mais {len(grupos) - MAX_GRUPOS_NA_MENSAGEM} funcao(oes)")
    return "\n".join(linhas)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    achados = violacoes(item.nodeid for item in items)
    if achados:
        # ``items`` e o proprio ``session.items``; o pytest chama
        # ``pytest_collection_finish`` num ``finally`` e, com --collect-only,
        # listaria todos os IDs (inclusive os gigantes). Esvaziar a lista antes
        # de abortar evita essa listagem; nenhum teste executaria de qualquer
        # forma, e nenhum ID e alterado.
        items[:] = []
        raise pytest.UsageError(resumo(achados))
