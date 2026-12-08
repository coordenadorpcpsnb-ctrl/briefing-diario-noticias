"""Testes OFFLINE do grupo ampliacao_complementar (Fase 1B.1B.2E).

O grupo seleciona SOMENTE os 8 endpoints de fontes candidatas descobertos
(rel=alternate ou redirecionamento) no diagnostico real de 08/12/2026 dos
grupos de ampliacao originais. Nenhum teste acessa a rede: a execucao usa
transporte simulado.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("diagnosticar_fontes_ampl_compl", RAIZ / "scripts" / "diagnosticar_fontes.py")
D = importlib.util.module_from_spec(_spec)
sys.modules["diagnosticar_fontes_ampl_compl"] = D
_spec.loader.exec_module(D)  # type: ignore[union-attr]

from briefing.configuracao import carregar_configuracao  # noqa: E402

CONFIG = RAIZ / "config"
CONFIG_DIAG = CONFIG / "diagnostico_fontes.yaml"
WORKFLOW = RAIZ / ".github" / "workflows" / "diagnostico_fontes.yml"
OPERACIONAL = carregar_configuracao(CONFIG)
FONTES = tuple(OPERACIONAL.fontes)
IP_PUBLICO = "93.184.216.34"
GRUPO = "ampliacao_complementar"

# Proveniencia literal confirmada nos artefatos validados da Fase 1B.1B.2D:
# id curto -> (url, source_id, tipo, origem, run_id, endpoint_origem)
ESPERADO = {
    "sif_noticias_feed": ("https://sif.org.br/noticias/feed/", "sif", "rss", "rel_alternate", 48064894471,
                          "https://sif.org.br/noticias/"),
    "sif_feed": ("https://sif.org.br/feed/", "sif", "rss", "rel_alternate", 48064894471, "https://sif.org.br/noticias/"),
    "worldsteel_feed": ("https://worldsteel.org/feed/", "worldsteel", "rss", "rel_alternate", 48065291245,
                        "https://worldsteel.org/media/press-releases/2026/"),
    "worldsteel_2026_feed": ("https://worldsteel.org/media/press-releases/2026/feed/", "worldsteel", "rss",
                             "rel_alternate", 48065291245, "https://worldsteel.org/media/press-releases/2026/"),
    "ipea_rss": ("https://www.ipea.gov.br/portal/noticias?format=feed&type=rss", "ipea", "rss", "rel_alternate",
                 48065688931, "https://www.ipea.gov.br/portal/noticias"),
    "ipea_atom": ("https://www.ipea.gov.br/portal/noticias?format=feed&type=atom", "ipea", "atom", "rel_alternate",
                  48065688931, "https://www.ipea.gov.br/portal/noticias"),
    "msr_feed": ("https://www.microsoft.com/en-us/research/feed/", "microsoft_research", "rss", "rel_alternate",
                 48066916093, "https://www.microsoft.com/en-us/research/blog/"),
    "antaq_destino": ("https://www.gov.br/antaq/pt-br/central-de-conteudos/noticias/2026", "antaq", "pagina_html",
                      "redirecionamento", 48065688931, "https://www.gov.br/antaq/pt-br/noticias/2026"),
}
URLS = {v[0] for v in ESPERADO.values()}
HOSTS = {"sif.org.br", "worldsteel.org", "www.ipea.gov.br", "www.microsoft.com", "www.gov.br"}
DEPENDENTES_DO_ANO = {"worldsteel_2026_feed", "antaq_destino"}
GRUPOS_ANTERIORES = tuple(g for g in D.GRUPOS_VALIDOS if g != GRUPO)
TAMANHOS_ANTERIORES = {
    "florestal": 10, "oficial_brasileiro": 14, "imprensa_nacional": 9, "imprensa_internacional": 7, "completo": 54,
    "complementar_florestal": 2, "complementar_oficial_brasileiro": 8, "complementar_imprensa_nacional": 4,
    "ampliacao_ia": 5, "ampliacao_pesquisa_florestal": 6, "ampliacao_aco_carvao": 4,
    "ampliacao_custos_infraestrutura": 7, "ampliacao_clima": 3,
}
# Impressoes digitais calculadas com o codigo e a configuracao da main 521fbba
# (antes desta fase): selecao exata (membros + endpoints) dos 13 grupos, os 79
# registros anteriores e a allowlist de 51 hosts.
SHA_GRUPOS_BASELINE = "1f51cdef66bcc87f8f4d1ea7d3e11db6234620f0b8c8a14ed45526117106f497"
SHA_REGISTROS_BASELINE = "ad602b3ccaa0cef2bfc8ebccfc39821234df68cdf97c28d54d328575afd8c468"
SHA_HOSTS_BASELINE = "f907371f8a6401fe90e3c2f1b89d312488430e2ebbccc5114ed8aa8477f548d5"


def cfg():
    return D.carregar_config_diagnostico(CONFIG_DIAG, FONTES)


def diag_base() -> dict:
    return yaml.safe_load(CONFIG_DIAG.read_text(encoding="utf-8"))


def cfg_de(dados: dict, tmp_path: Path):
    p = tmp_path / "diag.yaml"
    p.write_text(yaml.safe_dump(dados, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return D.carregar_config_diagnostico(p, FONTES)


def registro(d: dict, chave: str) -> dict:
    url = ESPERADO[chave][0]
    return next(x for x in d["endpoints"] if x["url"] == url)


def reordenar(d: dict, modo: str) -> None:
    """Reordena SOMENTE os registros de candidatas. A validacao dos complementares
    OPERACIONAIS (Fase 1B.1B.1) depende da ordem relativa entre eles (registrado
    no backlog); a ordem relativa dos operacionais e, por isso, mantida."""
    ops = [x for x in d["endpoints"] if x["source_id"] in set(FONTES)]
    cands = [x for x in d["endpoints"] if x["source_id"] not in set(FONTES)]
    if modo == "invertida":
        d["endpoints"] = ops + cands[::-1]
    elif modo == "complementares_primeiro":
        compl = [x for x in cands if x.get("grupo_ampliacao") == GRUPO]
        d["endpoints"] = compl + ops + [x for x in cands if x not in compl]
    elif modo == "embaralhada":
        random.Random(20261208).shuffle(cands)
        d["endpoints"] = ops + cands
    else:
        assert modo == "original"


def original_de(d: dict, source_id: str) -> dict:
    return next(x for x in d["endpoints"] if x["source_id"] == source_id
                and x.get("grupo_ampliacao") in D.GRUPOS_AMPLIACAO_ORIGINAIS)


# ============================================================ A. cadastro
def test_contagens_finais():
    c = cfg()
    operacionais = set(c.fontes_cadastradas)
    historicos = [e for e in c.endpoints if e.source_id in operacionais]
    originais = [e for e in c.endpoints if e.grupo_ampliacao in D.GRUPOS_AMPLIACAO_ORIGINAIS]
    complementares = [e for e in c.endpoints if e.grupo_ampliacao == GRUPO]
    assert (len(historicos), len(originais), len(complementares), len(c.endpoints)) == (54, 25, 8, 87)
    assert len(c.hosts_autorizados) == 51 and len({e.host for e in c.endpoints}) == 51
    assert len(D.GRUPOS_VALIDOS) == 14 and set(c.grupos) == set(D.GRUPOS_VALIDOS)
    assert len(c.fontes_cadastradas) == 25 and len(c.fontes_candidatas) == 25
    assert len(OPERACIONAL.temas) == 7 and len(OPERACIONAL.regras.regras) == 33
    assert sum(f.enabled for f in OPERACIONAL.fontes.values()) == 0


def test_hosts_e_registros_anteriores_inalterados():
    c = cfg()
    assert hashlib.sha256(json.dumps(list(c.hosts_autorizados)).encode()).hexdigest() == SHA_HOSTS_BASELINE
    recs = [[e.source_id, e.url, e.tipo, e.natureza, e.proveniencia, e.host, e.grupo_complementar, e.grupo_ampliacao,
             json.dumps(e.evidencia, sort_keys=True), e.prioridade, e.justificativa, e.restricoes]
            for e in c.endpoints if e.grupo_ampliacao != GRUPO]
    assert len(recs) == 79
    assert hashlib.sha256(json.dumps(recs, ensure_ascii=False).encode()).hexdigest() == SHA_REGISTROS_BASELINE


@pytest.mark.parametrize("chave", sorted(ESPERADO))
def test_proveniencia_literal(chave):
    url, sid, tipo, origem, run_id, endpoint_origem = ESPERADO[chave]
    e = next(x for x in cfg().endpoints if x.url == url)
    assert (e.source_id, e.tipo, e.grupo_ampliacao, e.grupo_complementar, e.prioridade) == (sid, tipo, GRUPO, None, None)
    assert e.proveniencia == "descoberto_em_diagnostico_anterior" and e.estado == "nao_confirmado"
    # Formato ESPERADO apenas: nenhuma utilidade jornalistica atribuida.
    assert e.natureza == "natureza_desconhecida"
    ev = dict(e.evidencia)
    assert set(ev) == {"origem", "run_id", "endpoint_origem", "data", "limitacoes"}
    assert (ev["origem"], ev["run_id"], ev["endpoint_origem"], ev["data"]) == (origem, run_id, endpoint_origem,
                                                                               "2026-12-08")
    assert type(ev["run_id"]) is int
    lim = ev["limitacoes"]
    for trecho in ("Descoberta registrada no diagnostico anterior", "endereco nao consultado",
                   "validade estrutural nao confirmada", "utilidade e metadados temporais nao confirmados",
                   "autorizacao juridica pendente"):
        assert trecho in lim
    assert ("dependente do ano de 2026" in lim) == (chave in DEPENDENTES_DO_ANO)


def test_conjunto_exato_tipos_e_fontes():
    c = cfg()
    sel = D.endpoints_do_grupo(c, GRUPO)
    assert {e.url for e in sel} == URLS and len(sel) == 8
    assert sorted(e.tipo for e in sel) == ["atom"] + ["pagina_html"] + ["rss"] * 6
    assert c.grupos[GRUPO] == ("sif", "worldsteel", "ipea", "microsoft_research", "antaq")
    assert {e.host for e in sel} == HOSTS
    assert set(c.grupos[GRUPO]) <= set(c.fontes_candidatas)
    assert not set(c.grupos[GRUPO]) & set(c.fontes_cadastradas)


def test_sem_novas_fontes_nem_exclusoes_declaradas():
    c = cfg()
    assert {e.source_id for e in c.endpoints} == set(c.fontes_cadastradas) | set(c.fontes_candidatas)
    # NVIDIA e o feed do IBA (fora da lista fechada) nao entram na nova selecao nem em
    # nenhum endpoint de candidata (iba.org segue apenas como host operacional historico).
    novos = {e.host for e in D.endpoints_do_grupo(c, GRUPO)}
    candidatas = [e for e in c.endpoints if e.source_id in set(c.fontes_candidatas)]
    assert not any("nvidia" in e.url.lower() or e.host == "iba.org" for e in candidatas)
    assert "iba.org" not in novos and not any("nvidia" in h for h in c.hosts_autorizados)
    excluidas = {"https://sif.org.br/comments/feed/", "https://sif.org.br/web-stories/feed/",
                 "https://worldsteel.org/comments/feed/"}
    assert not excluidas & {e.url for e in c.endpoints}


def test_origens_pertencem_aos_grupos_originais():
    c = cfg()
    indice = {e.url: e for e in c.endpoints}
    for url, sid, _t, _o, _r, endpoint_origem in ESPERADO.values():
        origem = indice[endpoint_origem]
        assert origem.source_id == sid and origem.grupo_ampliacao in D.GRUPOS_AMPLIACAO_ORIGINAIS
        assert origem.url != url


# ============================================================ B. proveniencia
_DOCUMENTAL = {"origem": "busca_documental", "titulo": "t", "classificacao": "resultado_busca_dominio_oficial",
               "data": "2026-12-08", "limitacoes": "x"}


@pytest.mark.parametrize("campo,valor,trecho", [
    ("origem", "busca_documental", "rel_alternate ou redirecionamento"),
    ("origem", "inspecao_direta", "rel_alternate ou redirecionamento"),
    ("origem", ["rel_alternate"], "rel_alternate ou redirecionamento"),
    ("origem", None, "rel_alternate ou redirecionamento"),
    ("run_id", True, "run_id deve ser inteiro positivo"),
    ("run_id", False, "run_id deve ser inteiro positivo"),
    ("run_id", 48064894471.0, "run_id deve ser inteiro positivo"),
    ("run_id", "48064894471", "run_id deve ser inteiro positivo"),
    ("run_id", 0, "run_id deve ser inteiro positivo"),
    ("run_id", -1, "run_id deve ser inteiro positivo"),
    ("run_id", None, "run_id deve ser inteiro positivo"),
    ("run_id", [48064894471], "run_id deve ser inteiro positivo"),
    ("run_id", {"id": 48064894471}, "run_id deve ser inteiro positivo"),
    ("endpoint_origem", "", "endpoint_origem deve ser texto"),
    ("endpoint_origem", "   ", "endpoint_origem deve ser texto"),
    ("endpoint_origem", None, "endpoint_origem deve ser texto"),
    ("endpoint_origem", 1, "endpoint_origem deve ser texto"),
    ("endpoint_origem", ["https://sif.org.br/noticias/"], "endpoint_origem deve ser texto"),
    ("endpoint_origem", {"url": "https://sif.org.br/noticias/"}, "endpoint_origem deve ser texto"),
    ("data", "2026-13-01", "data deve ser"),
    ("data", "2026-02-30", "data deve ser"),
    ("data", "08/12/2026", "data deve ser"),
    ("data", "2026-12-8", "data deve ser"),
    ("data", 20261208, "data deve ser"),
    ("data", None, "data deve ser"),
    ("data", ["2026-12-08"], "data deve ser"),
    ("limitacoes", "", "limitacoes obrigatorio"),
    ("limitacoes", "  ", "limitacoes obrigatorio"),
    ("limitacoes", None, "limitacoes obrigatorio"),
    ("limitacoes", 1, "limitacoes obrigatorio"),
    ("limitacoes", ["x"], "limitacoes obrigatorio"),
], ids=["origem_documental", "origem_desconhecida", "origem_lista", "origem_nula",
        "run_true", "run_false", "run_float", "run_texto", "run_zero", "run_negativo", "run_nulo", "run_lista",
        "run_dict", "eo_vazio", "eo_espacos", "eo_nulo", "eo_numero", "eo_lista", "eo_dict",
        "data_mes_13", "data_30_fev", "data_br", "data_sem_zero", "data_numero", "data_nula", "data_lista",
        "lim_vazio", "lim_espacos", "lim_nulo", "lim_numero", "lim_lista"])
def test_tipos_da_evidencia(tmp_path, campo, valor, trecho):
    d = diag_base()
    registro(d, "sif_noticias_feed")["evidencia"][campo] = valor
    with pytest.raises(D.ErroDiagnostico, match=trecho):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("evidencia", [
    dict(_DOCUMENTAL),
    {"origem": "rel_alternate", "run_id": 48064894471, "endpoint_origem": "https://sif.org.br/noticias/",
     "data": "2026-12-08"},
    {"origem": "rel_alternate", "run_id": 48064894471, "endpoint_origem": "https://sif.org.br/noticias/",
     "data": "2026-12-08", "limitacoes": "x", "titulo": "t"},
    None, [], "rel_alternate",
], ids=["esquema_documental", "sem_limitacoes", "campo_inesperado", "nula", "lista", "texto"])
def test_esquema_da_evidencia_complementar(tmp_path, evidencia):
    d = diag_base()
    registro(d, "sif_noticias_feed")["evidencia"] = evidencia
    with pytest.raises(D.ErroDiagnostico, match="exatamente origem, run_id, endpoint_origem, data e limitacoes"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("prov", ["documentacao_oficial_via_busca", "hipotese_padrao_url", "cadastro_fontes_yaml"])
def test_proveniencia_do_grupo_complementar(tmp_path, prov):
    d = diag_base()
    registro(d, "ipea_atom")["proveniencia"] = prov
    with pytest.raises(D.ErroDiagnostico, match="exige proveniencia descoberto_em_diagnostico_anterior"):
        cfg_de(d, tmp_path)


def test_campo_inesperado_no_endpoint(tmp_path):
    d = diag_base()
    registro(d, "msr_feed")["prioridade"] = "alta"
    with pytest.raises(D.ErroDiagnostico, match="campos esperados"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("valor", ["ampliacao_total", "complementar_florestal", ["ampliacao_complementar"],
                                   {"g": "ampliacao_complementar"}, None],
                         ids=["inexistente", "grupo_operacional", "lista", "dict", "nulo"])
def test_grupo_ampliacao_invalido(tmp_path, valor):
    d = diag_base()
    registro(d, "antaq_destino")["grupo_ampliacao"] = valor
    with pytest.raises(D.ErroDiagnostico, match="grupo_ampliacao invalido"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("modo", ["descoberta_com_proveniencia_documental", "descoberta_com_proveniencia_nova"])
def test_grupos_originais_rejeitam_evidencia_de_descoberta(tmp_path, modo):
    d = diag_base()
    e = original_de(d, "openai")
    e["evidencia"] = {"origem": "rel_alternate", "run_id": 48066916093, "endpoint_origem": "https://openai.com/x",
                      "data": "2026-12-08", "limitacoes": "x"}
    if modo.endswith("nova"):
        e["proveniencia"] = "descoberto_em_diagnostico_anterior"
    with pytest.raises(D.ErroDiagnostico, match="exige proveniencia documentacao_oficial_via_busca|evidencia de ampliacao"):
        cfg_de(d, tmp_path)


def test_grupo_complementar_rejeita_proveniencia_documental_completa(tmp_path):
    d = diag_base()
    e = registro(d, "sif_feed")
    e["proveniencia"], e["evidencia"] = "documentacao_oficial_via_busca", dict(_DOCUMENTAL)
    with pytest.raises(D.ErroDiagnostico, match="exige proveniencia descoberto_em_diagnostico_anterior"):
        cfg_de(d, tmp_path)


def _origem_operacional(d: dict) -> str:
    return next(x["url"] for x in d["endpoints"] if x["source_id"] in set(FONTES))


@pytest.mark.parametrize("caso,trecho", [
    ("inexistente", "inexistente no cadastro"),
    ("outra_fonte", "outra fonte candidata"),
    ("operacional", "fonte operacional"),
    ("cadeia", "cadeia de descobertas"),
    ("autorreferencia", "proprio endpoint"),
])
@pytest.mark.parametrize("ordem", ["original", "invertida"])
def test_validacao_da_origem(tmp_path, caso, trecho, ordem):
    d = diag_base()
    e = registro(d, "sif_feed")
    e["evidencia"]["endpoint_origem"] = {
        "inexistente": "https://sif.org.br/nao-cadastrado/",
        "outra_fonte": "https://worldsteel.org/media/press-releases/2026/",
        "operacional": _origem_operacional(d),
        "cadeia": ESPERADO["sif_noticias_feed"][0],
        "autorreferencia": ESPERADO["sif_feed"][0],
    }[caso]
    reordenar(d, ordem)
    with pytest.raises(D.ErroDiagnostico, match=trecho):
        cfg_de(d, tmp_path)


def test_referencia_circular_rejeitada(tmp_path):
    d = diag_base()
    a, b = registro(d, "ipea_rss"), registro(d, "ipea_atom")
    a["evidencia"]["endpoint_origem"], b["evidencia"]["endpoint_origem"] = b["url"], a["url"]
    with pytest.raises(D.ErroDiagnostico, match="cadeia de descobertas"):
        cfg_de(d, tmp_path)


def test_origem_de_grupo_complementar_operacional_rejeitada(tmp_path):
    d = diag_base()
    op = next(x for x in d["endpoints"] if "grupo_complementar" in x)
    registro(d, "sif_feed")["evidencia"]["endpoint_origem"] = op["url"]
    with pytest.raises(D.ErroDiagnostico, match="fonte operacional"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("caso", ["mesma_fonte_complementar", "mesma_fonte_origem", "outra_fonte"])
@pytest.mark.parametrize("ordem", ["original", "invertida"])
def test_url_duplicada(tmp_path, caso, ordem):
    d = diag_base()
    if caso == "mesma_fonte_complementar":
        registro(d, "sif_feed")["url"] = ESPERADO["sif_noticias_feed"][0]
    elif caso == "mesma_fonte_origem":
        registro(d, "sif_feed")["url"] = ESPERADO["sif_feed"][5]
    else:  # mesmo host www.gov.br, fonte candidata diferente (ANTT)
        registro(d, "antaq_destino")["url"] = original_de(d, "antt")["url"]
    reordenar(d, ordem)
    with pytest.raises(D.ErroDiagnostico, match="duplicad"):
        cfg_de(d, tmp_path)


def _impressao(c) -> dict:
    return {g: sorted((e.source_id, e.url, json.dumps(e.evidencia, sort_keys=True)) for e in D.endpoints_do_grupo(c, g))
            for g in D.GRUPOS_VALIDOS}


@pytest.mark.parametrize("ordem", ["invertida", "complementares_primeiro", "embaralhada"])
def test_ordem_dos_registros_irrelevante(tmp_path, ordem):
    d = diag_base()
    reordenar(d, ordem)
    assert [x["url"] for x in d["endpoints"]] != [x["url"] for x in diag_base()["endpoints"]]
    c = cfg_de(d, tmp_path)
    assert _impressao(c) == _impressao(cfg())
    assert set(c.grupos[GRUPO]) == set(cfg().grupos[GRUPO])


# ============================================================ C. selecao e isolamento
def _sha_grupos(c) -> str:
    snap = {g: {"membros": list(c.grupos[g]), "endpoints": [[e.source_id, e.url] for e in D.endpoints_do_grupo(c, g)]}
            for g in GRUPOS_ANTERIORES}
    return hashlib.sha256(json.dumps(snap, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def test_grupos_anteriores_identicos_a_baseline():
    c = cfg()
    assert len(GRUPOS_ANTERIORES) == 13
    assert _sha_grupos(c) == SHA_GRUPOS_BASELINE
    assert {g: len(D.endpoints_do_grupo(c, g)) for g in GRUPOS_ANTERIORES} == TAMANHOS_ANTERIORES


@pytest.mark.parametrize("grupo", GRUPOS_ANTERIORES)
def test_grupo_anterior_nao_seleciona_os_novos(grupo):
    assert not {e.url for e in D.endpoints_do_grupo(cfg(), grupo)} & URLS


def test_completo_sem_candidatas():
    c = cfg()
    sel = D.endpoints_do_grupo(c, "completo")
    assert len(sel) == 54 and all(e.source_id in set(c.fontes_cadastradas) for e in sel)
    assert all(e.grupo_ampliacao is None for e in sel) and c.grupos["completo"] == c.fontes_cadastradas


def test_fonte_operacional_no_novo_grupo_rejeitada(tmp_path):
    d = diag_base()
    op = next(x for x in d["endpoints"] if x["source_id"] in set(FONTES) and "grupo_complementar" not in x)
    op["grupo_ampliacao"] = GRUPO
    op["evidencia"] = dict(registro(d, "sif_feed")["evidencia"])
    with pytest.raises(D.ErroDiagnostico, match="grupo_ampliacao somente para fontes candidatas"):
        cfg_de(d, tmp_path)


def test_candidata_com_grupo_complementar_rejeitada(tmp_path):
    d = diag_base()
    e = registro(d, "sif_feed")
    e["grupo_complementar"], e["prioridade"] = "complementar_florestal", "alta"
    with pytest.raises(D.ErroDiagnostico, match="candidata nao pode pertencer a grupo complementar"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("grupo", ["florestal", "completo"])
def test_candidata_em_grupo_historico_rejeitada(tmp_path, grupo):
    d = diag_base()
    alvo = "florestal" if grupo == "completo" else grupo
    d["grupos"][alvo] = list(d["grupos"][alvo]) + ["sif"]
    with pytest.raises(D.ErroDiagnostico, match="candidata nao pode integrar grupo historico"):
        cfg_de(d, tmp_path)


# ============================================================ execucao simulada (transporte falso)
class Relogio:
    def __init__(self) -> None:
        self.t = 1000.0

    def agora(self) -> float:
        return self.t

    def dormir(self, s: float) -> None:
        self.t += s


class RespFalsa:
    def __init__(self, status, ctype, corpo):
        self.status, self._ct, self._corpo, self._pos = status, ctype, corpo, 0

    def getheaders(self):
        return [("content-type", self._ct)]

    def read(self, n):
        b = self._corpo[self._pos:self._pos + n]
        self._pos += len(b)
        return b

    def close(self):
        pass


_RSS = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
        b"<item><title>a</title><link>https://exemplo.invalid/a</link><description>d</description>"
        b"<pubDate>Mon, 07 Dec 2026 15:00:00 -0300</pubDate></item>"
        b"<item><title>b</title><link>https://exemplo.invalid/b</link><description>d</description>"
        b"<pubDate>Sun, 06 Dec 2026 10:00:00 -0300</pubDate></item></channel></rss>")
_ATOM = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>'
         b'<entry><title>a</title><link href="https://exemplo.invalid/a"/><updated>2026-12-07T15:00:00-03:00</updated>'
         b"<summary>s</summary></entry></feed>")
# Pagina que ANUNCIA outros enderecos: nenhum pode ser seguido automaticamente.
_HTML = (b'<html><head><link rel="alternate" type="application/rss+xml" href="https://www.gov.br/antaq/feed/">'
         b'</head><body><a href="https://www.gov.br/antaq/outra">x</a><p>noticias</p></body></html>')


class Rede:
    def __init__(self):
        self.pedidos: list[tuple[str, str]] = []

    def resposta(self, caminho: str):
        if caminho == "/robots.txt":
            return 200, "text/plain", b"User-agent: *\nAllow: /\n"
        if caminho.endswith("type=atom"):
            return 200, "application/atom+xml", _ATOM
        if "feed" in caminho:
            return 200, "application/rss+xml", _RSS
        return 200, "text/html; charset=utf-8", _HTML

    def abrir(self, host, ip, limites, prazo, relogio):
        rede = self

        class Conexao:
            def connect(self):
                pass

            def request(self, metodo, caminho, headers):
                rede.pedidos.append((host, caminho))
                self._r = rede.resposta(caminho)

            def getresponse(self):
                return RespFalsa(*self._r)

            def close(self):
                pass

        return Conexao()


def _diagnostico(persistir=None):
    c = cfg()
    rede, rel = Rede(), Relogio()
    cliente = D.ClienteSeguro(c.hosts_autorizados, c.limites, c.user_agent, resolver=lambda h, t: [IP_PUBLICO],
                              abrir_conexao=rede.abrir, relogio=rel.agora, dormir=rel.dormir, agora_epoch=lambda: 1.8e9)
    agora = lambda: datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)  # noqa: E731
    return D.Diagnostico(c, cliente, agora, persistir=persistir), rede


def _esperados_na_rede() -> set[tuple[str, str]]:
    pares = set()
    for url in URLS:
        host, caminho = D.validar_url_destino(url, HOSTS)
        pares.add((host, caminho))
    return pares | {(h, "/robots.txt") for h in HOSTS}


@pytest.fixture(scope="module")
def execucao():
    d, rede = _diagnostico()
    rel = d.executar(GRUPO, "t", "r", "s")
    return d, rede, rel


def test_execucao_simulada_13_requisicoes(execucao):
    _d, rede, rel = execucao
    assert len(rede.pedidos) == 13 and len(set(rede.pedidos)) == 13
    assert set(rede.pedidos) == _esperados_na_rede()
    assert rel["execucao"]["estado"] == "completo" and rel["grupo"] == GRUPO
    c = rel["contagens"]
    assert (c["fontes_previstas"], c["endpoints_candidatos"], c["endpoints_tentados"]) == (5, 8, 8)
    assert c["endpoints_com_resposta_http"] == 8 and c["requisicoes_realizadas"] == 13
    assert c["feeds_validos_com_itens"] == 7 and c["endpoints_nao_consultados"] == 0


def test_execucao_simulada_sem_habilitacao(execucao):
    _d, _rede, rel = execucao
    D.validar_relatorio(rel)
    assert [r["source_id"] for r in rel["resultados"]] == ["sif", "worldsteel", "ipea", "microsoft_research", "antaq"]
    assert all(r["origem_cadastral"] == "candidata_em_investigacao" for r in rel["resultados"])
    assert rel["contagens"]["fontes_operacionalmente_habilitadas"] == 0
    assert rel["contagens"]["endpoints_autorizacao_confirmada"] == 0
    eps = [e for r in rel["resultados"] for e in r["endpoints"]]
    assert len(eps) == 8 and all(e["dimensoes"]["habilitacao"] == "nao_habilitada" for e in eps)
    assert all(e["dimensoes"]["autorizacao"] == "pendente_avaliacao_humana" for e in eps)
    md = D.gerar_markdown(rel)
    assert "NAO habilitadas, sem autorizacao de uso" in md


def test_enderecos_anunciados_nao_seguidos(execucao):
    _d, rede, _rel = execucao
    caminhos = {p for _h, p in rede.pedidos}
    assert "/antaq/feed/" not in caminhos and "/antaq/outra" not in caminhos


def test_relatorios_persistidos_validos(tmp_path):
    persistencia = D.Persistencia(tmp_path)
    d, rede = _diagnostico(persistir=persistencia)
    d.executar(GRUPO, "t", "r", "s")
    rel = json.loads(persistencia.json.read_text(encoding="utf-8"))
    D.validar_relatorio(rel)
    assert rel["execucao"]["estado"] == "completo" and rel["execucao"]["sequencia_checkpoint"] >= 2
    assert persistencia.md.read_text(encoding="utf-8") == D.gerar_markdown(rel)
    assert len(rede.pedidos) == 13


# ============================================================ D. seguranca (guarda de URLs)
def _rejeitada_sem_transporte(d, rede, url):
    n = len(rede.pedidos)
    with pytest.raises(D.ErroSeguranca, match="nao declarada"):
        d._requisitar(url)
    assert len(rede.pedidos) == n


def test_guarda_inicialmente_vazia():
    d, rede = _diagnostico()
    assert d._urls_permitidas == frozenset()
    for url in sorted(URLS) + sorted(f"https://{h}/robots.txt" for h in HOSTS):
        _rejeitada_sem_transporte(d, rede, url)
    assert rede.pedidos == []


def test_guarda_do_novo_grupo_exata(execucao):
    d, _rede, _rel = execucao
    assert d._urls_permitidas == URLS | {f"https://{h}/robots.txt" for h in HOSTS}
    assert len(d._urls_permitidas) == 13


def _anteriores() -> list:
    vistos: dict[str, int] = {}
    casos = []
    for e in diag_base()["endpoints"]:
        if e.get("grupo_ampliacao") == GRUPO:
            continue
        n = vistos[e["source_id"]] = vistos.get(e["source_id"], 0) + 1
        casos.append(pytest.param(e["url"], id=f"{e['source_id']}_{n}"))
    return casos


ANTERIORES = _anteriores()


def test_anteriores_sao_79():
    assert len(ANTERIORES) == 79 and not {p.values[0] for p in ANTERIORES} & URLS


@pytest.mark.parametrize("url", ANTERIORES)
def test_novo_grupo_rejeita_endpoint_anterior(execucao, url):
    d, rede, _rel = execucao
    _rejeitada_sem_transporte(d, rede, url)


@pytest.mark.parametrize("grupo", GRUPOS_ANTERIORES)
def test_grupo_anterior_rejeita_os_oito(grupo):
    d, rede = _diagnostico()
    d.executar(grupo, "t", "r", "s")
    assert not {f"https://{h}{p}" for h, p in rede.pedidos} & URLS
    for url in sorted(URLS):
        _rejeitada_sem_transporte(d, rede, url)


@pytest.mark.parametrize("url", [
    "https://sif.org.br/", "https://sif.org.br/noticias/feed", "https://sif.org.br/noticias/feed/?x=1",
    "https://sif.org.br/feed/#f", "https://sif.org.br:443/feed/", "https://sif.org.br:8443/feed/",
    "http://sif.org.br/feed/", "https://SIF.org.br/feed/", "https://sif.org.br/comments/feed/",
    "https://sif.org.br/web-stories/feed/", "https://worldsteel.org/comments/feed/",
    "https://worldsteel.org/media/press-releases/2025/feed/", "https://worldsteel.org/feed",
    "https://www.ipea.gov.br/portal/noticias?type=rss&format=feed",
    "https://www.ipea.gov.br/portal/noticias?format=feed&type=rss&x=1",
    "https://www.ipea.gov.br/portal/noticias?format=feed", "https://ipea.gov.br/portal/noticias?format=feed&type=rss",
    "https://www.microsoft.com/en-us/research/feed", "https://www.microsoft.com/en-us/research/feed/?x=1",
    "https://www.gov.br/antaq/pt-br/central-de-conteudos/noticias/2027",
    "https://www.gov.br/antaq/pt-br/central-de-conteudos/noticias/2026/", "https://www.gov.br/antaq/feed/",
    "https://sif.org.br/ROBOTS.txt", "https://sif.org.br//robots.txt", "https://www.gov.br/robots.txt/",
    "https://www.gov.br/robots.txt?x=1", "https://www.gov.br:443/robots.txt", "https://www.gov.br/antaq/robots.txt",
    "https://openai.com/robots.txt",
], ids=["sif_raiz", "sif_sem_barra", "sif_query", "sif_fragmento", "sif_porta_443", "sif_porta_8443", "sif_http",
        "sif_maiuscula", "sif_comments", "sif_web_stories", "ws_comments", "ws_ano_2025", "ws_sem_barra",
        "ipea_params_invertidos", "ipea_param_extra", "ipea_sem_type", "ipea_sem_www", "msr_sem_barra",
        "msr_query", "antaq_2027", "antaq_barra_final", "antaq_anunciado", "robots_maiuscula", "robots_barra_dupla",
        "robots_barra_final", "robots_query", "robots_porta", "robots_subcaminho", "robots_outro_host"])
def test_variantes_nao_autorizadas(execucao, url):
    d, rede, _rel = execucao
    _rejeitada_sem_transporte(d, rede, url)


# ============================================================ F. compatibilidade
def test_workflow_oferece_o_novo_grupo():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    gatilhos = wf.get("on", wf.get(True))
    assert set(gatilhos) == {"workflow_dispatch"}
    entrada = gatilhos["workflow_dispatch"]["inputs"]["grupo"]
    opcoes = tuple(entrada["options"])
    assert opcoes == D.GRUPOS_VALIDOS and opcoes[:13] == GRUPOS_ANTERIORES and opcoes[13] == GRUPO
    assert opcoes.count(GRUPO) == 1 and entrada["default"] == "florestal"
    assert wf["permissions"] == {"contents": "read"}


def test_constantes_distinguem_os_tres_tipos_de_grupo():
    assert D.GRUPOS_AMPLIACAO_ORIGINAIS == ("ampliacao_ia", "ampliacao_pesquisa_florestal", "ampliacao_aco_carvao",
                                            "ampliacao_custos_infraestrutura", "ampliacao_clima")
    assert D.GRUPO_AMPLIACAO_COMPLEMENTAR == GRUPO and GRUPO not in D.GRUPOS_COMPLEMENTARES
    assert D.GRUPOS_AMPLIACAO == D.GRUPOS_AMPLIACAO_ORIGINAIS + (GRUPO,)
    assert D.GRUPOS_VALIDOS[:13] == GRUPOS_ANTERIORES


@pytest.mark.parametrize("grupo", D.GRUPOS_AMPLIACAO_ORIGINAIS)
def test_relatorio_de_ampliacao_original_continua_valido(grupo):
    d, _rede = _diagnostico()
    rel = d.executar(grupo, "t", "r", "s")
    D.validar_relatorio(json.loads(json.dumps(rel)))
    assert all(r["origem_cadastral"] == "candidata_em_investigacao" for r in rel["resultados"])


def test_relatorio_historico_sem_origem_cadastral_valido(execucao):
    _d, _rede, rel = execucao
    historico = json.loads(json.dumps(rel))
    historico["grupo"] = "florestal"
    for r in historico["resultados"]:
        r.pop("origem_cadastral")
    D.validar_relatorio(historico)


def test_node_ids_deste_modulo_dentro_do_limite(request):
    ids = [i.nodeid for i in request.session.items if "test_ampliacao_complementar.py" in i.nodeid]
    assert ids and max(map(len, ids)) <= 200
