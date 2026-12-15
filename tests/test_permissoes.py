"""Contrato de permissoes das fontes (Fase 1B.2A).

Grupos:
A - configuracao real (50 fontes, 25/25, 15 modalidades, 750 bloqueios);
B - validacao estrutural;
C - motivos negativos;
D - positivos SINTETICOS (exigencias cumulativas);
E - independencia entre modalidades, sem fallback;
F - retencao e eliminacao segura;
G - portabilidade, relogio controlado, reprodutibilidade, sem rede.

Nenhum teste faz rede. Todas as autorizacoes positivas usam fontes e
evidencias sinteticas (dominios .example/.test); nenhuma fonte real e
autorizada.
"""

from __future__ import annotations

import copy
import os
import shutil
import socket
import subprocess
import sys
import textwrap
from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from briefing import permissoes as P
from briefing.configuracao import ENV_CONFIG_DIR, ErroConfiguracao
from briefing.models import CollectionMethod, CollectionStatus, ErroValidacao
from briefing.permissoes import (
    ContextoOperacao,
    Finalidade,
    Modalidade,
    Motivo,
)

RAIZ = Path(__file__).resolve().parents[1]
CONFIG = RAIZ / "config"
SRC = RAIZ / "src" / "briefing"
ARQ = CONFIG / "permissoes_fontes.yaml"

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
FONTE = "fonte_sintetica"
CANDIDATA = "candidata_sintetica"
URL = "https://fonte.example/feed/rss.xml"


# --------------------------------------------------------------------------
# Fixtures sinteticas
# --------------------------------------------------------------------------


def evid(**extra):
    base = {
        "tipo": "licenca",
        "documento": "Licenca sintetica de teste",
        "url": "https://fonte.example/licenca",
        "data_consulta": "2026-01-05",
        "limitacoes": "documento sintetico; nao representa fonte real",
    }
    base.update(extra)
    return base


def aut(modalidade="coleta_trechos", **extra):
    base = {
        "modalidade": modalidade,
        "finalidades": ["briefing_interno"],
        "campos": ["titulo", "link", "trecho"],
        "evidencias": [evid()],
        "revisao_documental": "concluida",
        "aprovacao": {"situacao": "aprovada", "responsavel": "Responsavel Sintetico", "data_decisao": "2026-01-10"},
        "valida_de": "2026-01-10",
        "valida_ate": "2026-12-31",
        "escopo_urls": [URL],  # url_exata (padrao)
        "produtos": ["briefing_diario"],
    }
    if modalidade in {"coleta_titulos_links", "coleta_outros_metadados", "coleta_trechos", "coleta_integral"}:
        base["metodos"] = ["rss"]
    if modalidade in {"armazenamento_persistente", "retencao"}:
        base["prazo_retencao_dias"] = 30
    if modalidade == "uso_profissional":
        base["campos"] = []
        base.pop("escopo_urls")
    base.update(extra)
    return base


def dados(op_auts=(), cand_auts=(), extra_op=()):
    return {
        "versao": 1,
        "padrao": "negar",
        "operacionais": [{"source_id": FONTE, "autorizacoes": list(op_auts)}]
        + [{"source_id": s} for s in extra_op],
        "candidatas": [{"source_id": CANDIDATA, "autorizacoes": list(cand_auts)}],
    }


def politica(op_auts=(), cand_auts=(), enabled=True, extra_op=None):
    extra_op = extra_op or {}
    ops = {FONTE: enabled, **extra_op}
    return P.validar_permissoes(dados(op_auts, cand_auts, tuple(extra_op)), operacionais=ops,
                                candidatas={CANDIDATA})


def ctx(modalidade=Modalidade.COLETA_TRECHOS, **extra):
    base = dict(source_id=FONTE, modalidade=modalidade, finalidade=Finalidade.BRIEFING_INTERNO, momento=T0,
                metodo=CollectionMethod.RSS, url=URL, produto="briefing_diario", campos=("titulo", "trecho"), atribuicao_garantida=True,
                requisicoes_no_dia=1)
    base.update(extra)
    return ContextoOperacao(**base)


COMPLETA = [aut(), aut("uso_profissional")]


@pytest.fixture(scope="module")
def real():
    return P.carregar_politica_permissoes(CONFIG)


# --------------------------------------------------------------------------
# A - configuracao real
# --------------------------------------------------------------------------


class TestConfigReal:
    def test_contagens(self, real):
        assert len(real.politicas) == 50
        assert len(real.operacionais) == 25 and len(real.candidatas) == 25
        assert len(list(Modalidade)) == 15

    def test_coincide_com_cadastros(self, real, configuracao):
        assert set(real.operacionais) == set(configuracao.fontes)
        cand = [f["source_id"] for f in yaml.safe_load((CONFIG / "fontes_candidatas.yaml").read_text("utf-8"))["fontes"]]
        assert real.candidatas == frozenset(cand)
        assert not set(real.operacionais) & real.candidatas

    def test_lista_de_bloqueio_confere_com_cadastro(self, configuracao):
        cand = [f["source_id"] for f in yaml.safe_load((CONFIG / "fontes_candidatas.yaml").read_text("utf-8"))["fontes"]]
        ops = {sid: f.enabled for sid, f in configuracao.fontes.items()}
        p = P.carregar_permissoes(ARQ, operacionais=ops, candidatas=cand)
        assert len(p.politicas) == 50

    def test_ordem_igual_aos_cadastros(self, configuracao):
        bruto = yaml.safe_load(ARQ.read_text("utf-8"))
        cand = [f["source_id"] for f in yaml.safe_load((CONFIG / "fontes_candidatas.yaml").read_text("utf-8"))["fontes"]]
        assert [i["source_id"] for i in bruto["operacionais"]] == list(configuracao.fontes)
        assert [i["source_id"] for i in bruto["candidatas"]] == cand

    def test_nenhuma_autorizacao(self, real):
        assert all(p.autorizacoes == () for p in real.politicas.values())

    def test_nenhuma_operacional_habilitada(self, real):
        assert not any(real.operacionais.values())

    def test_categorias(self, real):
        for sid, pol in real.politicas.items():
            esperado = P.CategoriaFonte.CANDIDATA if sid in real.candidatas else P.CategoriaFonte.OPERACIONAL
            assert pol.categoria is esperado

    @pytest.mark.parametrize("fin", list(Finalidade), ids=lambda f: f.value)
    def test_750_bloqueadas(self, real, fin):
        combos = real.combinacoes()
        assert len(combos) == 750 and len(set(combos)) == 750
        for sid, mod in combos:
            for metodo in (None, *CollectionMethod):
                d = P.avaliar(real, ctx(mod, source_id=sid, finalidade=fin, metodo=metodo))
                assert not d.permitido
                esperado = Motivo.FONTE_CANDIDATA if sid in real.candidatas else Motivo.FONTE_OPERACIONAL_DESABILITADA
                assert d.motivo is esperado, (sid, mod)

    def test_750_compostas_bloqueadas(self, real):
        assert not any(P.autorizar(real, ctx(m, source_id=s)).permitido for s, m in real.combinacoes())

    def test_bloqueio_independe_de_enabled(self, real):
        """Mesmo com todas as operacionais habilitadas (hipotese), sem autorizacao tudo bloqueia."""
        ops = {sid: True for sid in real.operacionais}
        hab = P.PoliticaPermissoes(real.versao, real.politicas, ops, real.candidatas)
        for sid in ops:
            for mod in Modalidade:
                d = P.avaliar(hab, ctx(mod, source_id=sid))
                assert not d.permitido and d.motivo is Motivo.AUTORIZACAO_AUSENTE

    def test_codigos_p01_p15(self):
        assert [P.CODIGO_DOCUMENTAL[m] for m in Modalidade] == [f"P{i:02d}" for i in range(1, 16)]
        assert len({m.value for m in Modalidade}) == 15

    def test_identificadores_estaveis(self):
        assert [m.value for m in Modalidade] == [
            "coleta_titulos_links", "coleta_outros_metadados", "coleta_trechos", "coleta_integral",
            "armazenamento_temporario", "armazenamento_persistente", "envio_ia_metadados",
            "envio_ia_trechos", "envio_ia_integral", "geracao_resumos", "publicacao_titulos_links",
            "publicacao_resumos", "publicacao_trechos", "retencao", "uso_profissional",
        ]

    def test_impressao_digital_estavel(self, real):
        assert P.impressao_digital(real) == P.impressao_digital(P.carregar_politica_permissoes(CONFIG))

    def test_padrao_negar_no_arquivo(self):
        bruto = yaml.safe_load(ARQ.read_text("utf-8"))
        assert bruto["padrao"] == "negar" and bruto["versao"] == 1
        assert all(set(i) == {"source_id"} for i in bruto["operacionais"] + bruto["candidatas"])


# --------------------------------------------------------------------------
# B - validacao estrutural
# --------------------------------------------------------------------------


def _erro(d, **kw):
    with pytest.raises(ErroConfiguracao) as exc:
        P.validar_permissoes(d, operacionais=kw.get("ops", {FONTE: True}), candidatas=kw.get("cand", {CANDIDATA}))
    return str(exc.value)


class TestValidacao:
    def test_valida_minima(self):
        assert len(politica().politicas) == 2

    @pytest.mark.parametrize("versao", [2, "1", True, 1.0, None], ids=["v2", "texto", "bool", "float", "nulo"])
    def test_versao_invalida(self, versao):
        d = dados()
        d["versao"] = versao
        assert "versao" in _erro(d)

    @pytest.mark.parametrize("padrao", ["permitir", "", None, True], ids=["permitir", "vazio", "nulo", "bool"])
    def test_padrao_invalido(self, padrao):
        d = dados()
        d["padrao"] = padrao
        assert "padrao" in _erro(d)

    def test_campo_raiz_inesperado(self):
        d = dados()
        d["extra"] = 1
        assert "desconhecidos" in _erro(d)

    def test_campo_raiz_ausente(self):
        d = dados()
        del d["candidatas"]
        assert "ausentes" in _erro(d)

    def test_raiz_nao_mapa(self):
        assert "mapeamento" in _erro([])

    def test_fonte_desconhecida(self):
        d = dados(extra_op=("outra_fonte",))
        assert "desconhecido" in _erro(d)

    def test_fonte_duplicada(self):
        d = dados()
        d["operacionais"].append({"source_id": FONTE})
        assert "duplicado" in _erro(d)

    def test_fonte_ausente(self):
        assert "ausentes" in _erro(dados(), ops={FONTE: True, "fonte_b": False})

    def test_secao_errada(self):
        d = dados()
        d["operacionais"].append({"source_id": CANDIDATA})
        assert "secao errada" in _erro(d)

    def test_cadastros_sobrepostos(self):
        assert "ao mesmo tempo" in _erro(dados(), cand={CANDIDATA, FONTE})

    def test_enabled_nao_bool(self):
        assert "booleana" in _erro(dados(), ops={FONTE: 1})

    @pytest.mark.parametrize("sid", ["Maiuscula", "1x", "", 7], ids=["maiusc", "digito", "vazio", "num"])
    def test_source_id_invalido(self, sid):
        d = dados()
        d["operacionais"][0]["source_id"] = sid
        _erro(d)

    def test_campo_fonte_inesperado(self):
        d = dados()
        d["operacionais"][0]["enabled"] = True
        assert "desconhecidos" in _erro(d)

    def test_autorizacoes_nao_lista(self):
        d = dados()
        d["operacionais"][0]["autorizacoes"] = {}
        assert "lista" in _erro(d)

    def test_modalidade_desconhecida(self):
        assert "modalidade" in _erro(dados([aut("todas")]))

    def test_modalidade_duplicada(self):
        assert "mesma modalidade" in _erro(dados([aut(), aut()]))

    def test_campo_autorizacao_inesperado(self):
        assert "desconhecidos" in _erro(dados([aut(permitir_tudo=True)]))

    def test_sem_evidencia(self):
        assert "evidencia" in _erro(dados([aut(evidencias=[])]))

    def test_evidencia_campo_ausente(self):
        e = evid()
        del e["limitacoes"]
        assert "ausentes" in _erro(dados([aut(evidencias=[e])]))

    @pytest.mark.parametrize("url", ["http://fonte.example/x", "https://u:s@fonte.example/x", "ftp://a.b/c",
                                     "https://localhost/x"], ids=["http", "cred", "ftp", "sem_ponto"])
    def test_url_evidencia_invalida(self, url):
        assert "url" in _erro(dados([aut(evidencias=[evid(url=url)])]))

    @pytest.mark.parametrize("h", ["abc", "A" * 64, "0" * 63, 123], ids=["curto", "maiusc", "63", "num"])
    def test_sha256_invalido(self, h):
        assert "sha256" in _erro(dados([aut(evidencias=[evid(sha256=h)])]))

    def test_sha256_valido_opcional(self):
        politica([aut(evidencias=[evid(sha256="0" * 64)])])
        politica([aut(evidencias=[evid()])])

    @pytest.mark.parametrize("v", ["2026-13-01", "01/02/2026", "2026-1-1", 20260101],
                             ids=["mes13", "br", "sem_zero", "int"])
    def test_data_invalida(self, v):
        _erro(dados([aut(valida_de=v)]))

    def test_data_yaml_sem_aspas(self):
        assert "aspas" in _erro(dados([aut(valida_ate=date(2026, 12, 31))]))

    def test_data_documento_ausente_preservada(self):
        e = politica([aut()]).politicas[FONTE].autorizacoes[0].evidencias[0]
        assert e.data_documento is None and e.versao is None and e.sha256 is None

    def test_data_documento_posterior(self):
        assert "consulta" in _erro(dados([aut(evidencias=[evid(data_documento="2026-02-01")])]))

    def test_validade_invertida(self):
        assert "valida_ate" in _erro(dados([aut(valida_ate="2026-01-01")]))

    def test_validade_antes_da_decisao(self):
        assert "valida_de" in _erro(dados([aut(valida_de="2026-01-09")]))

    def test_decisao_antes_da_consulta(self):
        ap = {"situacao": "aprovada", "responsavel": "R", "data_decisao": "2026-01-04"}
        assert "consulta" in _erro(dados([aut(aprovacao=ap, valida_de="2026-01-04")]))

    @pytest.mark.parametrize("ap", [{"situacao": "aprovada"}, {"situacao": "aprovada", "responsavel": "R"},
                                    {"situacao": "negada", "data_decisao": "2026-01-10"}],
                             ids=["sem_resp", "sem_data", "negada_sem_resp"])
    def test_aprovacao_incompleta(self, ap):
        assert "incompleta" in _erro(dados([aut(aprovacao=ap)]))

    def test_pendente_com_responsavel(self):
        assert "pendente" in _erro(dados([aut(aprovacao={"situacao": "pendente", "responsavel": "R"})]))

    def test_aprovada_com_revisao_pendente(self):
        assert "revisao" in _erro(dados([aut(revisao_documental="pendente")]))

    def test_suspensa_sem_decisao(self):
        assert "vigencia" in _erro(dados([aut(aprovacao={"situacao": "pendente"}, revisao_documental="pendente",
                                              vigencia="suspensa")]))

    @pytest.mark.parametrize("esc", ["https://fonte.example/", "https://fonte.example", "https://fonte.example/*",
                                     "https://*.example/feed", "https://fonte.example/a#b"],
                             ids=["raiz", "raiz2", "curinga", "curinga_host", "fragmento"])
    def test_escopo_generico(self, esc):
        assert "escopo_urls" in _erro(dados([aut(escopo_urls=[esc])]))

    def test_sem_escopo(self):
        a = aut(escopo_urls=[], produtos=[])
        assert "escopo" in _erro(dados([a]))

    def test_coleta_sem_metodo(self):
        assert "metodos" in _erro(dados([aut(metodos=[])]))

    def test_metodo_fora_de_coleta(self):
        assert "metodos" in _erro(dados([aut("geracao_resumos", metodos=["rss"])]))

    def test_metodo_desconhecido(self):
        assert "metodos" in _erro(dados([aut(metodos=["scraping"])]))

    def test_finalidades_vazias(self):
        assert "finalidades" in _erro(dados([aut(finalidades=[])]))

    def test_campos_vazios(self):
        assert "campos" in _erro(dados([aut(campos=[])]))

    def test_campos_duplicados(self):
        assert "duplicados" in _erro(dados([aut(campos=["titulo", "titulo"])]))

    @pytest.mark.parametrize("v", [True, 0, -1, "10", 1.5], ids=["bool", "zero", "neg", "texto", "float"])
    def test_limite_tipo(self, v):
        assert "limite_requisicoes_dia" in _erro(dados([aut(limite_requisicoes_dia=v)]))

    @pytest.mark.parametrize("mod", ["armazenamento_persistente", "retencao"])
    def test_prazo_obrigatorio(self, mod):
        a = aut(mod)
        del a["prazo_retencao_dias"]
        assert "prazo_retencao_dias" in _erro(dados([a]))

    def test_prazo_bool(self):
        assert "prazo" in _erro(dados([aut("retencao", prazo_retencao_dias=False)]))

    def test_tipo_evidencia_desconhecido(self):
        assert "tipo" in _erro(dados([aut(evidencias=[evid(tipo="rss_publico")])]))

    @pytest.mark.parametrize("tipo", [t.value for t in P.TipoEvidencia])
    def test_tipos_evidencia_aceitos(self, tipo):
        politica([aut(evidencias=[evid(tipo=tipo)])])

    def test_imutavel(self):
        p = politica([aut()])
        with pytest.raises(FrozenInstanceError):
            p.politicas[FONTE].autorizacoes[0].modalidade = Modalidade.COLETA_INTEGRAL  # type: ignore[misc]

    def test_yaml_chave_duplicada(self, tmp_path):
        arq = tmp_path / "p.yaml"
        arq.write_text("versao: 1\nversao: 1\npadrao: negar\noperacionais: []\ncandidatas: []\n")
        with pytest.raises(ErroConfiguracao):
            P.carregar_permissoes(arq, operacionais={}, candidatas=())

    def test_yaml_inseguro(self, tmp_path):
        arq = tmp_path / "p.yaml"
        arq.write_text("versao: !!python/object/apply:os.system ['true']\n")
        with pytest.raises(ErroConfiguracao):
            P.carregar_permissoes(arq, operacionais={}, candidatas=())

    def test_yaml_data_sem_aspas(self, tmp_path):
        d = dados([aut()])
        texto = yaml.safe_dump(d).replace("'2026-12-31'", "2026-12-31")
        arq = tmp_path / "p.yaml"
        arq.write_text(texto)
        with pytest.raises(ErroConfiguracao, match="aspas"):
            P.carregar_permissoes(arq, operacionais={FONTE: True}, candidatas={CANDIDATA})

    def test_yaml_sintetico_valido(self, tmp_path):
        arq = tmp_path / "p.yaml"
        arq.write_text(yaml.safe_dump(dados(COMPLETA)))
        p = P.carregar_permissoes(arq, operacionais={FONTE: True}, candidatas={CANDIDATA})
        assert P.autorizar(p, ctx()).permitido

    def test_candidatas_derivadas_da_secao(self):
        p = P.validar_permissoes(dados(), operacionais={FONTE: True})
        assert p.candidatas == frozenset({CANDIDATA})

    def test_candidata_que_e_operacional(self):
        d = dados()
        d["candidatas"].append({"source_id": FONTE})
        with pytest.raises(ErroConfiguracao, match="duplicado|secao errada"):
            P.validar_permissoes(d, operacionais={FONTE: True})

    def test_candidata_desconhecida_com_cadastro(self):
        d = dados()
        d["candidatas"].append({"source_id": "outra_candidata"})
        assert "desconhecido" in _erro(d)

    def test_candidata_ausente_com_cadastro(self):
        assert "ausentes" in _erro(dados(), cand={CANDIDATA, "outra_candidata"})

    def test_erro_sem_credencial(self):
        msg = _erro(dados([aut(evidencias=[evid(url="https://usuario:segredo123@fonte.example/x")])]))
        assert "segredo123" not in msg

    @pytest.mark.parametrize("campo,valor", [("momento", datetime(2026, 6, 1)), ("atribuicao_garantida", 1),
                                             ("requisicoes_no_dia", True), ("finalidade", "lucro"),
                                             ("url", "http://fonte.example/x"), ("campos", ("A",))],
                             ids=["ingenuo", "attr_int", "req_bool", "finalidade", "url_http", "campo"])
    def test_contexto_invalido(self, campo, valor):
        with pytest.raises(ErroValidacao):
            ctx(**{campo: valor})


# --------------------------------------------------------------------------
# C - motivos negativos
# --------------------------------------------------------------------------


def _motivo(pol, c):
    d = P.avaliar(pol, c)
    assert not d.permitido
    return d.motivo


class TestNegativos:
    def test_fonte_desconhecida(self):
        assert _motivo(politica(COMPLETA), ctx(source_id="inexistente")) is Motivo.FONTE_DESCONHECIDA

    def test_modalidade_desconhecida(self):
        assert _motivo(politica(COMPLETA), ctx("tudo")) is Motivo.MODALIDADE_DESCONHECIDA
        assert P.avaliar(politica(COMPLETA), ctx("tudo")).modalidade == "tudo"

    def test_composta_modalidade_desconhecida(self):
        r = P.autorizar(politica(COMPLETA), ctx("tudo"))
        assert not r.permitido and r.bloqueios[0].motivo is Motivo.MODALIDADE_DESCONHECIDA

    def test_candidata(self):
        assert _motivo(politica(), ctx(source_id=CANDIDATA)) is Motivo.FONTE_CANDIDATA

    def test_candidata_com_politica_positiva(self):
        pol = politica(cand_auts=COMPLETA)
        for mod in Modalidade:
            assert _motivo(pol, ctx(mod, source_id=CANDIDATA)) is Motivo.FONTE_CANDIDATA
        assert not P.autorizar(pol, ctx(source_id=CANDIDATA)).permitido

    def test_desabilitada_com_politica_positiva(self):
        assert _motivo(politica(COMPLETA, enabled=False), ctx()) is Motivo.FONTE_OPERACIONAL_DESABILITADA

    def test_politica_ausente(self):
        pol = politica()
        sem = P.PoliticaPermissoes(1, {}, pol.operacionais, pol.candidatas)
        assert _motivo(sem, ctx()) is Motivo.POLITICA_AUSENTE

    def test_autorizacao_ausente(self):
        assert _motivo(politica(), ctx()) is Motivo.AUTORIZACAO_AUSENTE

    def test_enabled_sozinho(self):
        pol = politica(enabled=True)
        assert all(not P.avaliar(pol, ctx(m)).permitido for m in Modalidade)

    def test_revisao_pendente(self):
        a = aut(revisao_documental="pendente", aprovacao={"situacao": "pendente"})
        assert _motivo(politica([a]), ctx()) is Motivo.REVISAO_DOCUMENTAL_PENDENTE

    def test_aprovacao_pendente(self):
        a = aut(aprovacao={"situacao": "pendente"})
        assert _motivo(politica([a]), ctx()) is Motivo.APROVACAO_HUMANA_PENDENTE

    def test_aprovacao_negada(self):
        a = aut(aprovacao={"situacao": "negada", "responsavel": "R", "data_decisao": "2026-01-10"})
        assert _motivo(politica([a]), ctx()) is Motivo.APROVACAO_HUMANA_NEGADA

    def test_suspensa(self):
        assert _motivo(politica([aut(vigencia="suspensa")]), ctx()) is Motivo.AUTORIZACAO_SUSPENSA

    def test_revogada(self):
        assert _motivo(politica([aut(vigencia="revogada")]), ctx()) is Motivo.AUTORIZACAO_REVOGADA

    def test_ainda_nao_vigente(self):
        c = ctx(momento=datetime(2026, 1, 9, 12, tzinfo=timezone.utc))
        assert _motivo(politica([aut()]), c) is Motivo.AUTORIZACAO_AINDA_NAO_VIGENTE

    def test_vencida(self):
        c = ctx(momento=datetime(2027, 1, 1, 12, tzinfo=timezone.utc))
        assert _motivo(politica([aut()]), c) is Motivo.AUTORIZACAO_VENCIDA

    def test_vencimento_no_fuso_de_referencia(self):
        # 2027-01-01T02:00Z = 2026-12-31 23:00 em Sao Paulo: ainda valida
        c = ctx(momento=datetime(2027, 1, 1, 2, tzinfo=timezone.utc))
        assert P.avaliar(politica([aut()]), c).permitido
        c = ctx(momento=datetime(2027, 1, 1, 3, 30, tzinfo=timezone.utc))
        assert _motivo(politica([aut()]), c) is Motivo.AUTORIZACAO_VENCIDA

    def test_finalidade(self):
        c = ctx(finalidade=Finalidade.PUBLICACAO_PUBLICA_NAO_MONETIZADA)
        assert _motivo(politica([aut()]), c) is Motivo.FINALIDADE_INCOMPATIVEL

    @pytest.mark.parametrize("metodo", [None, CollectionMethod.API, CollectionMethod.HTML_LISTING],
                             ids=["nenhum", "api", "html"])
    def test_metodo(self, metodo):
        assert _motivo(politica([aut()]), ctx(metodo=metodo)) is Motivo.METODO_INCOMPATIVEL

    @pytest.mark.parametrize("url", ["https://fonte.example/outra/x", "https://outra.example/feed/x",
                                     "https://fonte.example/feedx", "https://fonte.example:8443/feed/x",
                                     "https://sub.fonte.example/feed/x"],
                             ids=["caminho", "host", "prefixo_falso", "porta", "subdominio"])
    def test_escopo_url(self, url):
        assert _motivo(politica([aut()]), ctx(url=url)) is Motivo.ESCOPO_INCOMPATIVEL

    def test_escopo_coleta_sem_url(self):
        assert _motivo(politica([aut()]), ctx(url=None, produto="briefing_diario")) is Motivo.ESCOPO_INCOMPATIVEL

    def test_escopo_produto(self):
        c = ctx(Modalidade.GERACAO_RESUMOS, url=None, metodo=None, produto="outro_produto")
        assert _motivo(politica([aut("geracao_resumos")]), c) is Motivo.ESCOPO_INCOMPATIVEL

    def test_escopo_sem_url_nem_produto(self):
        c = ctx(Modalidade.GERACAO_RESUMOS, url=None, metodo=None, produto=None)
        assert _motivo(politica([aut("geracao_resumos")]), c) is Motivo.ESCOPO_INCOMPATIVEL

    def test_escopo_consulta_exata(self):
        pol = politica([aut(escopo_urls=["https://fonte.example/api?serie=1"])])
        assert P.avaliar(pol, ctx(url="https://fonte.example/api?serie=1")).permitido
        assert _motivo(pol, ctx(url="https://fonte.example/api?serie=2")) is Motivo.ESCOPO_INCOMPATIVEL

    def test_campo_nao_autorizado(self):
        c = ctx(campos=("titulo", "texto_integral"))
        assert _motivo(politica([aut()]), c) is Motivo.ESCOPO_INCOMPATIVEL

    def test_atribuicao_nao_garantida(self):
        c = ctx(atribuicao_garantida=False)
        assert _motivo(politica([aut(atribuicao="Fonte Sintetica")]), c) is Motivo.CONDICOES_NAO_SATISFEITAS

    @pytest.mark.parametrize("req", [None, 25], ids=["nao_informado", "excedido"])
    def test_limite_diario(self, req):
        c = ctx(requisicoes_no_dia=req)
        assert _motivo(politica([aut(limite_requisicoes_dia=24)]), c) is Motivo.CONDICOES_NAO_SATISFEITAS

    def test_decisao_negativa_sem_evidencia_quando_nao_ha_registro(self):
        d = P.avaliar(politica(), ctx())
        assert d.evidencias == () and d.responsavel is None

    def test_to_dict(self):
        d = P.avaliar(politica(), ctx()).to_dict()
        assert d["permitido"] is False and d["motivo"] == "autorizacao_ausente"
        assert d["modalidade"] == "coleta_trechos" and d["source_id"] == FONTE

    def test_motivos_estaveis(self):
        assert {m.value for m in Motivo} == {
            "autorizada", "eliminacao_permitida", "fonte_desconhecida", "fonte_candidata",
            "fonte_operacional_desabilitada", "politica_ausente", "modalidade_desconhecida",
            "autorizacao_ausente", "aprovacao_humana_pendente", "aprovacao_humana_negada",
            "escopo_incompativel", "metodo_incompativel", "finalidade_incompativel",
            "autorizacao_ainda_nao_vigente", "autorizacao_vencida", "autorizacao_suspensa",
            "autorizacao_revogada", "revisao_documental_pendente", "condicoes_nao_satisfeitas",
        }


# --------------------------------------------------------------------------
# D - positivos sinteticos (exigencias cumulativas)
# --------------------------------------------------------------------------


class TestPositivosSinteticos:
    def test_positivo_completo(self):
        r = P.autorizar(politica(COMPLETA), ctx())
        assert r.permitido
        assert [d.modalidade for d in r.decisoes] == ["coleta_trechos", "uso_profissional"]
        assert all(d.motivo is Motivo.AUTORIZADA for d in r.decisoes)

    def test_positivo_registra_evidencia_e_responsavel(self):
        d = P.avaliar(politica(COMPLETA), ctx())
        assert d.evidencias == ("https://fonte.example/licenca",)
        assert d.responsavel == "Responsavel Sintetico"

    def test_limites_inclusivos(self):
        pol = politica([aut(limite_requisicoes_dia=24)])
        assert P.avaliar(pol, ctx(requisicoes_no_dia=24)).permitido
        assert P.avaliar(pol, ctx(momento=datetime(2026, 1, 10, 3, 1, tzinfo=timezone.utc))).permitido

    # Cada exigencia retirada isoladamente torna a decisao negativa.
    @pytest.mark.parametrize("quebra", [
        "enabled", "candidata", "aprovacao", "revisao", "modalidade", "uso_prof", "escopo", "metodo",
        "finalidade", "condicao", "validade", "vigencia",
    ])
    def test_exigencias_cumulativas(self, quebra):
        auts, c, en, kw = copy.deepcopy(COMPLETA), {}, True, {}
        if quebra == "enabled":
            en = False
        elif quebra == "candidata":
            c = {"source_id": CANDIDATA}
            kw = {"cand_auts": COMPLETA}
        elif quebra == "aprovacao":
            auts[0]["aprovacao"] = {"situacao": "pendente"}
        elif quebra == "revisao":
            auts[0].update(aprovacao={"situacao": "pendente"}, revisao_documental="pendente")
        elif quebra == "modalidade":
            c = {"modalidade": Modalidade.COLETA_INTEGRAL}
        elif quebra == "uso_prof":
            auts = auts[:1]
        elif quebra == "escopo":
            c = {"url": "https://fonte.example/privado/x"}
        elif quebra == "metodo":
            c = {"metodo": CollectionMethod.API}
        elif quebra == "finalidade":
            c = {"finalidade": Finalidade.PUBLICACAO_PUBLICA_NAO_MONETIZADA}
        elif quebra == "condicao":
            auts[0]["atribuicao"] = "Fonte Sintetica"
            c = {"atribuicao_garantida": False}
        elif quebra == "validade":
            c = {"momento": T0 + timedelta(days=400)}
        elif quebra == "vigencia":
            auts[0]["vigencia"] = "revogada"
        pol = politica(auts, enabled=en, **kw)
        assert not P.autorizar(pol, ctx(**c)).permitido

    def test_publicacao_titulos(self):
        pub = "publicacao_publica_nao_monetizada"
        auts = [aut("publicacao_titulos_links", finalidades=[pub], campos=["titulo", "link"]),
                aut("uso_profissional", finalidades=[pub])]
        c = ctx(Modalidade.PUBLICACAO_TITULOS_LINKS, campos=("titulo", "link"),
                finalidade=Finalidade.PUBLICACAO_PUBLICA_NAO_MONETIZADA)
        r = P.autorizar(politica(auts), c)
        assert not r.permitido and [d.modalidade for d in r.bloqueios] == ["coleta_titulos_links"]
        auts.append(aut("coleta_titulos_links", finalidades=[pub], campos=["titulo", "link"]))
        assert P.autorizar(politica(auts), c).permitido

    def test_varias_fontes_isoladas(self):
        pol = politica(COMPLETA, extra_op={"fonte_b": True})
        assert P.autorizar(pol, ctx()).permitido
        assert not P.autorizar(pol, ctx(source_id="fonte_b")).permitido


# --------------------------------------------------------------------------
# E - independencia entre modalidades, sem fallback
# --------------------------------------------------------------------------


class TestIndependencia:
    @pytest.mark.parametrize("mod", list(Modalidade), ids=lambda m: P.CODIGO_DOCUMENTAL[m])
    def test_uma_nao_libera_outras(self, mod):
        a = aut(mod.value)
        pol = politica([a])
        for outra in Modalidade:
            if outra is not mod:
                d = P.avaliar(pol, ctx(outra))
                assert not d.permitido and d.motivo is Motivo.AUTORIZACAO_AUSENTE

    @pytest.mark.parametrize("mod", list(Modalidade), ids=lambda m: P.CODIGO_DOCUMENTAL[m])
    def test_requisitos(self, mod):
        req = P.requisitos(mod)
        assert req[0] is mod and len(set(req)) == len(req)
        assert (Modalidade.USO_PROFISSIONAL in req)

    def test_requisitos_especificos(self):
        M = Modalidade
        assert P.requisitos(M.ARMAZENAMENTO_PERSISTENTE) == (M.ARMAZENAMENTO_PERSISTENTE, M.RETENCAO, M.USO_PROFISSIONAL)
        assert P.requisitos(M.ENVIO_IA_TRECHOS) == (M.ENVIO_IA_TRECHOS, M.COLETA_TRECHOS, M.USO_PROFISSIONAL)
        assert P.requisitos(M.PUBLICACAO_RESUMOS) == (M.PUBLICACAO_RESUMOS, M.GERACAO_RESUMOS, M.USO_PROFISSIONAL)
        assert P.requisitos(M.COLETA_TRECHOS) == (M.COLETA_TRECHOS, M.USO_PROFISSIONAL)
        assert P.requisitos(M.USO_PROFISSIONAL) == (M.USO_PROFISSIONAL,)

    def test_trechos_sem_uso_profissional(self):
        r = P.autorizar(politica([aut()]), ctx())
        assert not r.permitido
        assert [d.motivo for d in r.bloqueios] == [Motivo.AUTORIZACAO_AUSENTE]
        assert r.bloqueios[0].modalidade == "uso_profissional"

    def test_ia_trechos_sem_transferencia(self):
        c = ctx(Modalidade.ENVIO_IA_TRECHOS, metodo=None)
        r = P.autorizar(politica(COMPLETA), c)
        assert not r.permitido and r.bloqueios[0].modalidade == "envio_ia_trechos"

    def test_sem_fallback_metadados_ia(self):
        """Bloqueio de envio de trechos nao vira envio de metadados (nem o contrario)."""
        auts = [*COMPLETA, aut("envio_ia_metadados", campos=["titulo", "link"])]
        pol = politica(auts)
        c = ctx(Modalidade.ENVIO_IA_TRECHOS, metodo=None)
        r = P.autorizar(pol, c)
        assert not r.permitido
        assert "envio_ia_metadados" not in [d.modalidade for d in r.decisoes]

    def test_publicacao_resumos_independe_da_geracao(self):
        c = ctx(Modalidade.PUBLICACAO_RESUMOS, metodo=None, url=None, produto="briefing_diario",
                campos=("resumo",))
        auts = [aut("uso_profissional"), aut("geracao_resumos", campos=["resumo"])]
        r = P.autorizar(politica(auts), c)
        assert not r.permitido and r.bloqueios[0].modalidade == "publicacao_resumos"
        auts.append(aut("publicacao_resumos", campos=["resumo"]))
        assert P.autorizar(politica(auts), c).permitido

    def test_coleta_integral_nao_libera_trechos(self):
        pol = politica([aut("coleta_integral"), aut("uso_profissional")])
        assert not P.autorizar(pol, ctx()).permitido

    def test_composta_avalia_todas(self):
        r = P.autorizar(politica(), ctx(Modalidade.ARMAZENAMENTO_PERSISTENTE, metodo=None))
        assert [d.modalidade for d in r.decisoes] == ["armazenamento_persistente", "retencao", "uso_profissional"]
        assert len(r.bloqueios) == 3


# --------------------------------------------------------------------------
# F - retencao e eliminacao segura
# --------------------------------------------------------------------------


class TestRetencao:
    def _ctx(self, dias):
        return ctx(Modalidade.ARMAZENAMENTO_PERSISTENTE, metodo=None, dias_retencao=dias)

    def _auts(self):
        return [aut("armazenamento_persistente"), aut("retencao"), aut("uso_profissional")]

    def test_sem_autorizacao_de_retencao(self):
        auts = [aut("armazenamento_persistente"), aut("uso_profissional")]
        r = P.autorizar(politica(auts), self._ctx(10))
        assert not r.permitido and [d.modalidade for d in r.bloqueios] == ["retencao"]

    def test_dentro_do_prazo(self):
        assert P.autorizar(politica(self._auts()), self._ctx(30)).permitido

    @pytest.mark.parametrize("dias", [31, None], ids=["excedido", "nao_informado"])
    def test_alem_do_prazo(self, dias):
        r = P.autorizar(politica(self._auts()), self._ctx(dias))
        assert not r.permitido
        assert all(d.motivo is Motivo.CONDICOES_NAO_SATISFEITAS for d in r.bloqueios)

    def test_eliminacao_sempre_permitida(self):
        d = P.avaliar_eliminacao("qualquer_fonte")
        assert d.permitido and d.motivo is Motivo.ELIMINACAO_PERMITIDA

    def test_eliminacao_nao_depende_da_politica(self, real):
        for sid in real.politicas:
            assert P.avaliar_eliminacao(sid).permitido
            assert not P.avaliar(real, ctx(Modalidade.RETENCAO, source_id=sid)).permitido

    def test_eliminacao_id_invalido(self):
        with pytest.raises(ErroValidacao):
            P.avaliar_eliminacao("")


# --------------------------------------------------------------------------
# G - portabilidade, relogio, reprodutibilidade, sem rede, estados
# --------------------------------------------------------------------------


def _env(**extra):
    env = {k: v for k, v in os.environ.items() if k != ENV_CONFIG_DIR}
    env.update(extra)
    return env


class TestPortabilidade:
    def test_config_explicita_fora_do_checkout(self, tmp_path):
        destino = tmp_path / "cfg"
        shutil.copytree(CONFIG, destino)
        p = P.carregar_politica_permissoes(destino)
        assert len(p.politicas) == 50

    def test_variavel_de_ambiente(self, tmp_path):
        destino = tmp_path / "cfg"
        shutil.copytree(CONFIG, destino)
        assert len(P.carregar_politica_permissoes(ambiente={ENV_CONFIG_DIR: str(destino)}).politicas) == 50

    def test_arquivo_ausente(self, tmp_path):
        destino = tmp_path / "cfg"
        shutil.copytree(CONFIG, destino)
        (destino / P.ARQUIVO_PERMISSOES).unlink()
        with pytest.raises(ErroConfiguracao, match=P.ARQUIVO_PERMISSOES):
            P.carregar_politica_permissoes(destino)

    def test_divergencia_com_cadastro(self, tmp_path):
        destino = tmp_path / "cfg"
        shutil.copytree(CONFIG, destino)
        arq = destino / P.ARQUIVO_PERMISSOES
        linhas = [ln for ln in arq.read_text("utf-8").splitlines() if ln.strip() != "- source_id: reuters"]
        arq.write_text("\n".join(linhas) + "\n", "utf-8")
        with pytest.raises(ErroConfiguracao, match="ausentes"):
            P.carregar_politica_permissoes(destino)

    def test_independe_do_cwd(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert len(P.carregar_politica_permissoes(CONFIG).politicas) == 50

    def test_instalacao_simulada(self, tmp_path):
        site = tmp_path / "site-packages"
        shutil.copytree(SRC, site / "briefing", ignore=shutil.ignore_patterns("__pycache__"))
        destino = tmp_path / "cfg"
        shutil.copytree(CONFIG, destino)
        trabalho = tmp_path / "trabalho"
        trabalho.mkdir()
        codigo = textwrap.dedent("""
            import briefing
            from briefing.permissoes import carregar_politica_permissoes as c, avaliar, ContextoOperacao
            from datetime import datetime, timezone
            p = c()
            t = datetime(2026, 6, 1, tzinfo=timezone.utc)
            n = sum(not avaliar(p, ContextoOperacao(s, m, "briefing_interno", t)).permitido
                    for s, m in p.combinacoes())
            print(briefing.__file__)
            print(len(p.politicas), n)
        """)
        r = subprocess.run([sys.executable, "-c", codigo], cwd=trabalho,
                           env=_env(PYTHONPATH=str(site), BRIEFING_CONFIG_DIR=str(destino)),
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        linhas = r.stdout.strip().splitlines()
        assert linhas[0].startswith(str(site))
        assert linhas[1] == "50 750"

    def test_arquivo_lf_utf8(self):
        bruto = ARQ.read_bytes().replace(b"\r\n", b"\n")
        assert b"\r" not in bruto and bruto.endswith(b"\n")
        bruto.decode("utf-8")


class TestDeterminismo:
    def test_sem_rede(self, monkeypatch):
        def proibido(*a, **k):
            raise AssertionError("acesso de rede proibido")

        monkeypatch.setattr(socket, "socket", proibido)
        monkeypatch.setattr(socket, "getaddrinfo", proibido)
        monkeypatch.setattr(socket, "create_connection", proibido)
        p = P.carregar_politica_permissoes(CONFIG)
        assert not any(P.autorizar(p, ctx(m, source_id=s)).permitido for s, m in p.combinacoes())
        assert P.autorizar(politica(COMPLETA), ctx()).permitido

    def test_sem_relogio_nem_rede_no_codigo(self):
        """O motor recebe o instante do chamador; o modulo nao le relogio nem importa rede."""
        fonte = Path(P.__file__).read_text("utf-8")
        for proibido in (".now(", "utcnow", "today(", "time.time", "import socket", "import urllib.request",
                         "import http", "requests", "httpx"):
            assert proibido not in fonte, proibido

    def test_reprodutivel(self):
        pol = politica(COMPLETA)
        a = [P.avaliar(pol, ctx(m)).to_dict() for m in Modalidade]
        b = [P.avaliar(pol, ctx(m)).to_dict() for m in Modalidade]
        assert a == b

    def test_momento_e_entrada(self):
        pol = politica(COMPLETA)
        assert P.avaliar(pol, ctx()).permitido
        assert not P.avaliar(pol, ctx(momento=T0 + timedelta(days=365))).permitido


class TestEstadosColeta:
    def test_enum_collection_status_inalterado(self):
        assert [s.name for s in CollectionStatus] == [
            "SUCCESS_WITH_RESULTS", "SUCCESS_EMPTY", "TECHNICAL_FAILURE", "SOURCE_NOT_CONFIGURED",
            "SOURCE_NOT_QUERIED", "ACCESS_RESTRICTED", "PARTIAL",
        ]

    def test_bloqueio_nao_e_resultado_vazio(self, real):
        """Decisao de bloqueio nao carrega contagem de artigos nem estado de sucesso."""
        d = P.avaliar(real, ctx(source_id="noaa_cpc"))
        assert not d.permitido
        assert "success" not in d.to_dict()["motivo"] and "vazio" not in d.to_dict()["motivo"]
        assert set(d.to_dict()) == {"permitido", "motivo", "source_id", "modalidade", "detalhe", "evidencias",
                                    "responsavel"}


# --------------------------------------------------------------------------
# H - escopo de URLs (Fase 1B.2A.1): url_exata (padrao) x subarvore_caminho
# --------------------------------------------------------------------------

BASE = "https://fonte.example/noticias"
EXATA = P.EscopoUrl(BASE)
SUBARVORE = P.EscopoUrl(BASE, P.TipoEscopo.SUBARVORE_CAMINHO)

# (id, url, abrangida_por_exata, abrangida_por_subarvore)
CASOS_ESCOPO = [
    ("exata", BASE, True, True),
    ("subcaminho", BASE + "/artigo", False, True),
    ("subcaminho_fundo", BASE + "/2026/12/artigo.html", False, True),
    ("barra_final", BASE + "/", False, True),
    ("irma_prefixo", "https://fonte.example/noticias-restritas", False, False),
    ("irma_colada", "https://fonte.example/noticiasx/a", False, False),
    ("pai", "https://fonte.example/", False, False),
    ("ponto_ponto", BASE + "/../restrito", False, False),
    ("ponto", BASE + "/./artigo", False, False),
    ("pp_cod", BASE + "/%2e%2e/restrito", False, False),
    ("pp_cod_maiusc", BASE + "/%2E%2E/restrito", False, False),
    ("pp_misto", BASE + "/.%2e/restrito", False, False),
    ("barra_cod", BASE + "/..%2frestrito", False, False),
    ("barra_cod_maiusc", BASE + "%2F..%2Frestrito", False, False),
    ("contrabarra", BASE + "/..\\restrito", False, False),
    ("contrabarra_cod", BASE + "/..%5crestrito", False, False),
    ("dupla_cod", BASE + "/%252e%252e/restrito", False, False),
    ("ascii_cod", "https://fonte.example/%6eoticias", False, False),
    ("pct_malformado", BASE + "/%zz", False, False),
    ("pct_truncado", BASE + "/a%2", False, False),
    ("ponto_virgula", BASE + "/..;/restrito", False, False),
    ("barra_dupla", BASE + "//restrito", False, False),
    ("nao_ascii", BASE + "/notícia", False, False),
    ("utf8_cod", BASE + "/not%C3%ADcia", False, True),
    ("consulta_extra", BASE + "?pagina=2", False, False),
    ("consulta_vazia", BASE + "?", False, False),
    ("sub_consulta", BASE + "/artigo?utm=x", False, False),
    ("fragmento", BASE + "#topo", False, False),
    ("fragmento_vazio", BASE + "#", False, False),
    ("host_diferente", "https://outra.example/noticias", False, False),
    ("subdominio", "https://www.fonte.example/noticias", False, False),
    ("host_sufixo", "https://fonte.example.evil.example/noticias", False, False),
    ("host_ponto_final", "https://fonte.example./noticias", False, False),
    ("porta", "https://fonte.example:8443/noticias", False, False),
    ("porta_padrao", "https://fonte.example:443/noticias", True, True),
    ("host_maiusc", "https://FONTE.example/noticias", True, True),
    ("caminho_maiusc", "https://fonte.example/Noticias", False, False),
    ("curinga", BASE + "/*", False, False),
]


class TestEscopoUrl:
    @pytest.mark.parametrize("url,exata,sub", [c[1:] for c in CASOS_ESCOPO], ids=[c[0] for c in CASOS_ESCOPO])
    def test_abrangencia(self, url, exata, sub):
        assert EXATA.abrange(url) is exata
        assert SUBARVORE.abrange(url) is sub

    @pytest.mark.parametrize("url", ["http://fonte.example/noticias", "https://u:s@fonte.example/noticias",
                                     "https://fonte.example/noti\ncias", "ftp://fonte.example/noticias"],
                             ids=["http", "credenciais", "controle", "ftp"])
    def test_url_invalida_nunca_abrangida(self, url):
        assert not EXATA.abrange(url) and not SUBARVORE.abrange(url)

    def test_padrao_e_url_exata(self):
        assert EXATA.tipo is P.TipoEscopo.URL_EXATA
        a = P.Autorizacao.from_dict(aut(escopo_urls=[BASE]))
        assert a.escopo_urls[0].tipo is P.TipoEscopo.URL_EXATA
        a = P.Autorizacao.from_dict(aut(escopo_urls=[{"url": BASE}]))
        assert a.escopo_urls[0].tipo is P.TipoEscopo.URL_EXATA

    def test_subarvore_explicita(self):
        a = P.Autorizacao.from_dict(aut(escopo_urls=[{"url": BASE, "tipo": "subarvore_caminho"}]))
        assert a.escopo_urls[0].tipo is P.TipoEscopo.SUBARVORE_CAMINHO

    def test_consulta_exata(self):
        e = P.EscopoUrl("https://fonte.example/api?serie=1&formato=csv")
        assert e.abrange("https://fonte.example/api?serie=1&formato=csv")
        for outra in ("?serie=2&formato=csv", "?formato=csv&serie=1", "?serie=1&formato=csv&x=1", "?serie=1", ""):
            assert not e.abrange("https://fonte.example/api" + outra), outra

    @pytest.mark.parametrize("escopo", [
        "https://fonte.example/", "https://fonte.example", "https://fonte.example/noticias/*",
        "https://*.example/noticias", "https://fonte.example/noticias#x", "https://fonte.example/a/../b",
        "https://fonte.example/a/%2e%2e/b", "https://fonte.example/a\\b", "https://fonte.example//a",
        "https://fonte.example/a;b", "https://fonte.example./a", "http://fonte.example/a",
        "https://u:s@fonte.example/a", "https://fonte.example/a?",
    ], ids=["raiz", "raiz2", "curinga", "curinga_host", "fragmento", "pp", "pp_cod", "contrabarra",
            "barra_dupla", "ponto_virgula", "ponto_final", "http", "credenciais", "consulta_vazia"])
    @pytest.mark.parametrize("tipo", list(P.TipoEscopo), ids=lambda t: t.value)
    def test_escopo_rejeitado(self, escopo, tipo):
        with pytest.raises(ErroValidacao):
            P.EscopoUrl(escopo, tipo)

    def test_subarvore_com_consulta_rejeitada(self):
        with pytest.raises(ErroValidacao, match="consulta"):
            P.EscopoUrl(BASE + "?a=1", P.TipoEscopo.SUBARVORE_CAMINHO)

    def test_tipo_desconhecido(self):
        assert "tipo" in _erro(dados([aut(escopo_urls=[{"url": BASE, "tipo": "prefixo"}])]))

    def test_campo_escopo_inesperado(self):
        assert "desconhecidos" in _erro(dados([aut(escopo_urls=[{"url": BASE, "curinga": True}])]))

    def test_motor_nega_url_ambigua(self):
        pol = politica([aut(escopo_urls=[{"url": "https://fonte.example/feed/", "tipo": "subarvore_caminho"}]),
                        aut("uso_profissional")])
        assert P.autorizar(pol, ctx()).permitido
        for url in (URL + "#x", "https://fonte.example/feed/../x", "https://fonte.example/feed/%2e%2e/x",
                    "https://fonte.example/feed/a\\b", URL + "?x=1"):
            d = P.avaliar(pol, ctx(url=url))
            assert not d.permitido and d.motivo is Motivo.ESCOPO_INCOMPATIVEL, url

    def test_url_ambigua_bloqueia_mesmo_com_produto(self):
        a = aut("geracao_resumos", escopo_urls=[], produtos=["briefing_diario"], campos=["resumo"])
        c = ctx(Modalidade.GERACAO_RESUMOS, metodo=None, url=URL + "#x", campos=("resumo",))
        d = P.avaliar(politica([a]), c)
        assert not d.permitido and d.motivo is Motivo.ESCOPO_INCOMPATIVEL
        assert P.avaliar(politica([a]), ctx(Modalidade.GERACAO_RESUMOS, metodo=None, url=None,
                                            campos=("resumo",))).permitido


# --------------------------------------------------------------------------
# I - isolamento e elegibilidade operacional cumulativa
# --------------------------------------------------------------------------


def _pol_direta(politicas, operacionais, candidatas):
    return P.PoliticaPermissoes(1, politicas, operacionais, frozenset(candidatas))


class TestIsolamento:
    def test_ausente_dos_dois_cadastros(self, real):
        for mod in Modalidade:
            d = P.avaliar(real, ctx(mod, source_id="fonte_fora_dos_cadastros"))
            assert not d.permitido and d.motivo is Motivo.FONTE_DESCONHECIDA

    def test_na_politica_fora_do_operacional(self):
        """YAML com politica positiva para fonte fora do cadastro operacional: rejeitado."""
        d = dados(COMPLETA)
        d["operacionais"].append({"source_id": "intrusa", "autorizacoes": COMPLETA})
        assert "desconhecido" in _erro(d)

    def test_politica_positiva_fonte_desconhecida_direta(self):
        pf = P.PoliticaFonte("intrusa", P.CategoriaFonte.OPERACIONAL,
                             tuple(P.Autorizacao.from_dict(a) for a in COMPLETA))
        with pytest.raises(ErroValidacao, match="ausente dos cadastros"):
            _pol_direta({"intrusa": pf}, {FONTE: True}, {CANDIDATA})

    def test_categoria_divergente_direta(self):
        pf = P.PoliticaFonte(CANDIDATA, P.CategoriaFonte.OPERACIONAL)
        with pytest.raises(ErroValidacao, match="categoria"):
            _pol_direta({CANDIDATA: pf}, {FONTE: True}, {CANDIDATA})

    def test_duplicidade_direta(self):
        with pytest.raises(ErroValidacao, match="ao mesmo tempo"):
            _pol_direta({}, {FONTE: True}, {FONTE})

    def test_operacional_omitida_da_politica(self):
        assert "ausentes" in _erro(dados(), ops={FONTE: True, "omitida": True})
        pol = _pol_direta({}, {FONTE: True}, set())
        assert P.avaliar(pol, ctx()).motivo is Motivo.POLITICA_AUSENTE

    def test_candidata_removida_da_lista_de_bloqueio(self, tmp_path):
        """Sem a lista de bloqueio, a candidata vira desconhecida, nunca elegivel."""
        destino = tmp_path / "cfg"
        shutil.copytree(CONFIG, destino)
        arq = destino / P.ARQUIVO_PERMISSOES
        alvo = "- source_id: noaa_cpc"
        texto = arq.read_text("utf-8")
        assert texto.count(alvo) == 1
        arq.write_text(texto.replace("  " + alvo + "\n", ""), "utf-8")
        p = P.carregar_politica_permissoes(destino)
        assert "noaa_cpc" not in p.candidatas and "noaa_cpc" not in p.operacionais
        for mod in Modalidade:
            r = P.autorizar(p, ctx(mod, source_id="noaa_cpc"))
            assert not r.permitido and r.decisoes[0].motivo is Motivo.FONTE_DESCONHECIDA

    def test_divergencia_detectada_pelos_testes(self, tmp_path, configuracao):
        """A mesma verificacao usada pelo CI (cadastro explicito) acusa a lista divergente."""
        destino = tmp_path / "cfg"
        shutil.copytree(CONFIG, destino)
        arq = destino / P.ARQUIVO_PERMISSOES
        arq.write_text(arq.read_text("utf-8").replace("  - source_id: noaa_cpc\n", ""), "utf-8")
        cand = [f["source_id"] for f in yaml.safe_load((CONFIG / "fontes_candidatas.yaml").read_text("utf-8"))["fontes"]]
        ops = {sid: f.enabled for sid, f in configuracao.fontes.items()}
        with pytest.raises(ErroConfiguracao, match="ausentes"):
            P.carregar_permissoes(arq, operacionais=ops, candidatas=cand)

    # Elegibilidade cumulativa: cada condicao retirada isoladamente bloqueia.
    @pytest.mark.parametrize("falta", ["cadastro", "enabled", "nao_candidata", "politica", "autorizacoes"])
    def test_elegibilidade_cumulativa(self, falta):
        auts = tuple(P.Autorizacao.from_dict(a) for a in COMPLETA)
        politicas = {FONTE: P.PoliticaFonte(FONTE, P.CategoriaFonte.OPERACIONAL, auts)}
        ops, cand = {FONTE: True}, set()
        if falta == "cadastro":
            ops, politicas = {}, {}
        elif falta == "enabled":
            ops = {FONTE: False}
        elif falta == "nao_candidata":
            ops = {}
            cand = {FONTE}
            politicas = {FONTE: P.PoliticaFonte(FONTE, P.CategoriaFonte.CANDIDATA, auts)}
        elif falta == "politica":
            politicas = {}
        elif falta == "autorizacoes":
            politicas = {FONTE: P.PoliticaFonte(FONTE, P.CategoriaFonte.OPERACIONAL)}
        assert P.autorizar(_pol_direta(politicas, ops, cand), ctx()).permitido is False
        completo = _pol_direta({FONTE: P.PoliticaFonte(FONTE, P.CategoriaFonte.OPERACIONAL, auts)},
                               {FONTE: True}, set())
        assert P.autorizar(completo, ctx()).permitido

    def test_pacote_nao_le_cadastro_de_candidatas(self):
        assert "fontes_candidatas" not in Path(P.__file__).read_text("utf-8")


# --------------------------------------------------------------------------
# J - composicao: avaliar() isolado x autorizar() cumulativo
# --------------------------------------------------------------------------


class TestComposicao:
    def test_avaliar_favoravel_nao_implica_composta(self):
        pol = politica([aut()])
        assert P.avaliar(pol, ctx()).permitido
        assert not P.autorizar(pol, ctx()).permitido

    def test_trechos_nao_implicam_integral(self):
        pol = politica([aut(campos=["titulo", "link", "trecho", "texto_integral"]), aut("uso_profissional")])
        assert P.autorizar(pol, ctx()).permitido
        for mod in (Modalidade.COLETA_INTEGRAL, Modalidade.ENVIO_IA_INTEGRAL):
            c = ctx(mod, campos=("texto_integral",), metodo=CollectionMethod.RSS if mod is Modalidade.COLETA_INTEGRAL else None)
            assert not P.autorizar(pol, c).permitido

    def test_metadados_nao_servem_de_fallback_para_trechos(self):
        pol = politica([aut("coleta_outros_metadados", campos=["titulo", "data"]), aut("uso_profissional")])
        assert P.autorizar(pol, ctx(Modalidade.COLETA_OUTROS_METADADOS, campos=("data",))).permitido
        r = P.autorizar(pol, ctx())
        assert not r.permitido and r.bloqueios[0].motivo is Motivo.AUTORIZACAO_AUSENTE
        assert [d.modalidade for d in r.decisoes] == ["coleta_trechos", "uso_profissional"]

    def test_coleta_nao_implica_transferencia_ia(self):
        pol = politica(COMPLETA)
        for mod in (Modalidade.ENVIO_IA_METADADOS, Modalidade.ENVIO_IA_TRECHOS):
            r = P.autorizar(pol, ctx(mod, metodo=None))
            assert not r.permitido and r.bloqueios[0].modalidade == mod.value

    def test_p15_ausente_bloqueia_todas(self):
        auts = [aut(m.value) for m in Modalidade if m is not Modalidade.USO_PROFISSIONAL]
        pol = politica(auts)
        for m in Modalidade:
            if m is not Modalidade.USO_PROFISSIONAL:
                r = P.autorizar(pol, ctx(m))
                assert not r.permitido and "uso_profissional" in [d.modalidade for d in r.bloqueios]

    def test_requisitos_publicacao_titulos(self):
        M = Modalidade
        assert P.requisitos(M.PUBLICACAO_TITULOS_LINKS) == (M.PUBLICACAO_TITULOS_LINKS, M.COLETA_TITULOS_LINKS,
                                                            M.USO_PROFISSIONAL)

    def test_requisitos_sem_ciclos_nem_implicacao_inversa(self):
        for m in Modalidade:
            for r in P.requisitos(m)[1:]:
                assert m not in P.requisitos(r)


# --------------------------------------------------------------------------
# K - finalidades
# --------------------------------------------------------------------------


class TestFinalidades:
    def test_identificadores(self):
        assert [f.value for f in Finalidade] == ["briefing_interno", "publicacao_publica_nao_monetizada"]

    def test_p15_precisa_da_mesma_finalidade(self):
        pub = "publicacao_publica_nao_monetizada"
        auts = [aut(finalidades=["briefing_interno", pub]), aut("uso_profissional")]  # P15 so interno
        c = ctx(finalidade=Finalidade.PUBLICACAO_PUBLICA_NAO_MONETIZADA)
        r = P.autorizar(politica(auts), c)
        assert not r.permitido
        assert [(d.modalidade, d.motivo) for d in r.bloqueios] == [("uso_profissional", Motivo.FINALIDADE_INCOMPATIVEL)]

    def test_modalidade_sem_a_finalidade(self):
        pub = "publicacao_publica_nao_monetizada"
        auts = [aut(), aut("uso_profissional", finalidades=["briefing_interno", pub])]
        r = P.autorizar(politica(auts), ctx(finalidade=Finalidade.PUBLICACAO_PUBLICA_NAO_MONETIZADA))
        assert [(d.modalidade, d.motivo) for d in r.bloqueios] == [("coleta_trechos", Motivo.FINALIDADE_INCOMPATIVEL)]

    def test_finalidade_desconhecida_rejeitada(self):
        assert "finalidades" in _erro(dados([aut(finalidades=["comercial"])]))


# --------------------------------------------------------------------------
# L - imutabilidade da politica (auditoria independente da PR #6)
# --------------------------------------------------------------------------


class TestImutabilidade:
    def _pol(self):
        ops = {FONTE: True}
        pols = {FONTE: P.PoliticaFonte(FONTE, P.CategoriaFonte.OPERACIONAL,
                                       tuple(P.Autorizacao.from_dict(a) for a in COMPLETA))}
        return P.PoliticaPermissoes(1, pols, ops, frozenset({CANDIDATA})), ops, pols

    def test_inserir(self):
        pol, _, pols = self._pol()
        with pytest.raises(TypeError):
            pol.politicas["intrusa"] = pols[FONTE]  # type: ignore[index]

    def test_remover(self):
        pol, _, _ = self._pol()
        with pytest.raises(TypeError):
            del pol.politicas[FONTE]  # type: ignore[attr-defined]
        with pytest.raises(AttributeError):
            pol.politicas.pop(FONTE)  # type: ignore[attr-defined]

    def test_substituir(self):
        pol, _, _ = self._pol()
        with pytest.raises(TypeError):
            pol.politicas[FONTE] = P.PoliticaFonte(FONTE, P.CategoriaFonte.OPERACIONAL)  # type: ignore[index]
        with pytest.raises(FrozenInstanceError):
            pol.politicas = {}  # type: ignore[misc]

    def test_habilitacao(self):
        pol, _, _ = self._pol()
        with pytest.raises(TypeError):
            pol.operacionais[FONTE] = False  # type: ignore[index]
        with pytest.raises(AttributeError):
            pol.operacionais.update({FONTE: False})  # type: ignore[attr-defined]

    def test_originais_nao_afetam(self):
        pol, ops, pols = self._pol()
        antes = P.autorizar(pol, ctx()).permitido
        ops[FONTE] = False
        pols.clear()
        ops["intrusa"] = True
        assert pol.operacionais == {FONTE: True} and FONTE in pol.politicas and "intrusa" not in pol.operacionais
        assert P.autorizar(pol, ctx()).permitido is antes is True

    def test_contrato_mapping(self):
        from collections.abc import Mapping
        pol, _, _ = self._pol()
        assert isinstance(pol.politicas, Mapping) and isinstance(pol.operacionais, Mapping)
        assert dict(pol.operacionais) == {FONTE: True} and list(pol.politicas) == [FONTE]

    def test_real_imutavel_e_bloqueada(self, real):
        with pytest.raises(TypeError):
            real.operacionais["reuters"] = True  # type: ignore[index]
        with pytest.raises(TypeError):
            real.politicas["reuters"] = real.politicas["noaa_cpc"]  # type: ignore[index]
        d1 = [P.autorizar(real, ctx(m, source_id=s)).permitido for s, m in real.combinacoes()]
        d2 = [P.autorizar(real, ctx(m, source_id=s)).permitido for s, m in real.combinacoes()]
        assert d1 == d2 and len(d1) == 750 and not any(d1)


# --------------------------------------------------------------------------
# M - UTF-8 estrito nos bytes codificados das URLs
# --------------------------------------------------------------------------

UTF8_VALIDOS = [("i_agudo", "%C3%AD"), ("e_agudo", "%C3%A9"), ("euro", "%E2%82%AC"),
                ("quatro_bytes", "%F0%9F%8C%B3"), ("maiusc_minusc", "%c3%a9"), ("dois_chars", "%C3%A7%C3%A3o")]
UTF8_INVALIDOS = [("ff", "%FF"), ("continuacao", "%80"), ("longa_ponto", "%C0%AE"), ("longa_barra", "%C0%AF"),
                  ("truncada", "%E2%82"), ("surrogate", "%ED%A0%80"), ("acima_max", "%F4%90%80%80"),
                  ("truncada_4", "%F0%9F%8C"), ("inicio_sem_cont", "%C3a"), ("cont_extra", "%C3%A9%A9"),
                  ("fe", "%FE"), ("longa_3", "%E0%80%AF"), ("cont_quebrada", "%E2%82a%AC")]


class TestUtf8Urls:
    @pytest.mark.parametrize("cod", [c for _, c in UTF8_VALIDOS], ids=[i for i, _ in UTF8_VALIDOS])
    def test_valido_aceito(self, cod):
        url = f"https://fonte.example/noticias/a{cod}"
        assert P.EscopoUrl(url).abrange(url)
        assert P.EscopoUrl("https://fonte.example/noticias", P.TipoEscopo.SUBARVORE_CAMINHO).abrange(url)
        assert P.EscopoUrl(f"https://fonte.example/api?q={cod}").abrange(f"https://fonte.example/api?q={cod}")

    @pytest.mark.parametrize("cod", [c for _, c in UTF8_INVALIDOS], ids=[i for i, _ in UTF8_INVALIDOS])
    @pytest.mark.parametrize("tipo", list(P.TipoEscopo), ids=lambda t: t.value)
    def test_escopo_invalido(self, cod, tipo):
        with pytest.raises(ErroValidacao, match="UTF-8"):
            P.EscopoUrl(f"https://fonte.example/noticias/a{cod}", tipo)

    @pytest.mark.parametrize("cod", [c for _, c in UTF8_INVALIDOS], ids=[i for i, _ in UTF8_INVALIDOS])
    def test_consulta_invalida(self, cod):
        with pytest.raises(ErroValidacao, match="UTF-8"):
            P.EscopoUrl(f"https://fonte.example/api?q={cod}")

    @pytest.mark.parametrize("cod", [c for _, c in UTF8_INVALIDOS], ids=[i for i, _ in UTF8_INVALIDOS])
    def test_contexto_invalido_bloqueado(self, cod):
        sub = P.EscopoUrl("https://fonte.example/noticias", P.TipoEscopo.SUBARVORE_CAMINHO)
        assert not sub.abrange(f"https://fonte.example/noticias/a{cod}")
        pol = politica([aut(escopo_urls=[{"url": "https://fonte.example/noticias", "tipo": "subarvore_caminho"}]),
                        aut("uso_profissional")])
        d = P.avaliar(pol, ctx(url=f"https://fonte.example/noticias/a{cod}"))
        assert not d.permitido and d.motivo is Motivo.ESCOPO_INCOMPATIVEL

    def test_invalido_bloqueia_mesmo_com_produto(self):
        a = aut("geracao_resumos", escopo_urls=[], produtos=["briefing_diario"], campos=["resumo"])
        c = ctx(Modalidade.GERACAO_RESUMOS, metodo=None, url="https://fonte.example/x%C0%AE", campos=("resumo",))
        d = P.avaliar(politica([a]), c)
        assert not d.permitido and d.motivo is Motivo.ESCOPO_INCOMPATIVEL

    def test_comparacao_continua_literal(self):
        e = P.EscopoUrl("https://fonte.example/noticias/caf%C3%A9")
        assert e.abrange("https://fonte.example/noticias/caf%C3%A9")
        assert not e.abrange("https://fonte.example/noticias/caf%c3%a9")

    def test_validacao_no_yaml(self):
        assert "UTF-8" in _erro(dados([aut(escopo_urls=["https://fonte.example/feed/x%C0%AF"])]))
