"""Testes OFFLINE do cadastro isolado de fontes candidatas e dos grupos de
ampliacao do diagnostico (Fase 1B.1B.2B). Nenhum teste acessa a rede.
"""

from __future__ import annotations

import copy
import dataclasses
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("diagnosticar_fontes_cand", RAIZ / "scripts" / "diagnosticar_fontes.py")
D = importlib.util.module_from_spec(_spec)
sys.modules["diagnosticar_fontes_cand"] = D
_spec.loader.exec_module(D)  # type: ignore[union-attr]

from briefing.configuracao import carregar_configuracao  # noqa: E402

CONFIG = RAIZ / "config"
CONFIG_DIAG = CONFIG / "diagnostico_fontes.yaml"
CANDIDATAS = CONFIG / "fontes_candidatas.yaml"
WORKFLOW = RAIZ / ".github" / "workflows" / "diagnostico_fontes.yml"
OPERACIONAL = carregar_configuracao(CONFIG)
FONTES = tuple(OPERACIONAL.fontes)
TEMAS = tuple(OPERACIONAL.temas)
IP_PUBLICO = "93.184.216.34"

ESPERADO_AMPLIACAO = {
    "ampliacao_ia": {
        "https://openai.com/news/rss.xml",
        "https://deepmind.google/blog/rss.xml",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "https://www.anthropic.com/news",
        "https://www.microsoft.com/en-us/research/blog/",
    },
    "ampliacao_pesquisa_florestal": {
        "https://www.iufro.org/news/rss/",
        "https://sif.org.br/noticias/",
        "https://www.ipef.br/publicacoes/ipefnoticias/",
        "https://www.inpe.br/noticias/?chave=queimadas",
        "https://www.fao.org/feeds/fao-newsroom-rss",
        "https://www.itto.int/news/",
    },
    "ampliacao_aco_carvao": {
        "https://worldsteel.org/media/press-releases/2026/",
        "https://spglobal.com/commodityinsights/en/rss-feed/metals",
        "https://www.steelorbis.com/other-services/rss.htm",
        "https://www.abmbrasil.com.br/noticias/pagina/3",
    },
    "ampliacao_custos_infraestrutura": {
        "https://www.gov.br/conab/pt-br",
        "https://www.ipea.gov.br/portal/noticias",
        "https://www.epe.gov.br/pt",
        "https://www.ons.org.br/",
        "https://www.ccee.org.br/web/guest/sala-de-imprensa",
        "https://www.gov.br/antt/pt-br/assuntos/ultimas-noticias",
        "https://www.gov.br/antaq/pt-br/noticias/2026",
    },
    "ampliacao_clima": {
        "https://portal.inmet.gov.br/noticias/results",
        "https://community.wmo.int/site/knowledge-hub/programmes-and-initiatives/climate-services/wmo-el-ninola-nina-updates",
        "https://www.cpc.ncep.noaa.gov/products/analysis_monitoring/enso_advisory/ensodisc.shtml",
    },
}
NOVOS_HOSTS = {
    "openai.com", "deepmind.google", "www.technologyreview.com", "www.anthropic.com", "www.microsoft.com",
    "www.iufro.org", "sif.org.br", "www.ipef.br", "www.inpe.br", "www.fao.org", "www.itto.int", "worldsteel.org",
    "spglobal.com", "www.steelorbis.com", "www.abmbrasil.com.br", "www.ipea.gov.br", "www.epe.gov.br",
    "www.ons.org.br", "www.ccee.org.br", "portal.inmet.gov.br", "community.wmo.int", "www.cpc.ncep.noaa.gov",
}
HISTORICOS = {"florestal": 10, "oficial_brasileiro": 14, "imprensa_nacional": 9, "imprensa_internacional": 7,
              "complementar_florestal": 2, "complementar_oficial_brasileiro": 8, "complementar_imprensa_nacional": 4}


def cfg():
    return D.carregar_config_diagnostico(CONFIG_DIAG, FONTES)


def candidatas_base() -> dict:
    return yaml.safe_load(CANDIDATAS.read_text(encoding="utf-8"))


def carregar_candidatas_de(dados: dict | str, tmp_path: Path):
    p = tmp_path / "cand.yaml"
    texto = dados if isinstance(dados, str) else yaml.safe_dump(dados, allow_unicode=True, sort_keys=False)
    p.write_text(texto, encoding="utf-8")
    return D.carregar_fontes_candidatas(p, FONTES, TEMAS)


def diag_base() -> dict:
    return yaml.safe_load(CONFIG_DIAG.read_text(encoding="utf-8"))


def cfg_de(dados: dict, tmp_path: Path):
    p = tmp_path / "diag.yaml"
    p.write_text(yaml.safe_dump(dados, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return D.carregar_config_diagnostico(p, FONTES)


# ------------------------------------------------------------ cadastro de candidatas
def test_cadastro_valido_com_25_candidatas_isoladas():
    cand = D.carregar_fontes_candidatas(CANDIDATAS, FONTES, TEMAS)
    assert len(cand) == 25 and len(FONTES) == 25
    assert not set(cand) & set(FONTES)
    assert all(f.confirmation_status == "nao_confirmado" for f in cand.values())
    assert all(f.evidence["classification"] == "resultado_busca_dominio_oficial" for f in cand.values())
    assert all(f.investigation_date == "2026-12-02" for f in cand.values())
    assert sorted(f.evidence_class for f in cand.values()).count("E2") == 7  # 7 E2 + 18 E3 (sem NVIDIA)
    assert sum(f.evidence_class == "E3" for f in cand.values()) == 18


def test_nvidia_ausente_do_cadastro_executavel():
    c = cfg()
    texto = (CANDIDATAS.read_text(encoding="utf-8") + CONFIG_DIAG.read_text(encoding="utf-8")).lower()
    assert "blogs.nvidia.com" not in texto and "nvidianews" not in texto
    assert not any("nvidia" in s for s in c.fontes_candidatas) and "blogs.nvidia.com" not in c.hosts_autorizados


def test_candidata_sem_campos_de_habilitacao():
    campos = {f.name for f in dataclasses.fields(D.FonteCandidata)}
    assert not campos & set(D.CAMPOS_HABILITACAO_PROIBIDOS)
    assert "enabled" not in CANDIDATAS.read_text(encoding="utf-8")


@pytest.mark.parametrize("alteracao,trecho", [
    (lambda f: f.update(enabled=True), "habilitacao operacional proibido"),
    (lambda f: f.update(mandatory=True), "habilitacao operacional proibido"),
    (lambda f: f.update(extra="x"), "campos esperados"),
    (lambda f: f.pop("evidence"), "campos esperados"),
    (lambda f: f.update(source_id=""), "source_id vazio ou invalido"),
    (lambda f: f.update(source_id="Com Espaco"), "source_id vazio ou invalido"),
    (lambda f: f.update(source_id="reuters"), "colide com fonte operacional"),
    (lambda f: f.update(family="corporate"), "family nao reconhecida"),
    (lambda f: f.update(themes=["energia"]), "tema inexistente"),
    (lambda f: f.update(themes=[]), "themes"),
    (lambda f: f.update(themes="inteligencia_artificial"), "themes"),
    (lambda f: f.update(subthemes=["Com Espaco"]), "subthemes"),
    (lambda f: f.update(nature="propria"), "nature invalido"),
    (lambda f: f.update(relevance="altissima"), "relevance invalido"),
    (lambda f: f.update(evidence_class="E1"), "evidence_class invalido"),
    (lambda f: f.update(legal_status="autorizada"), "legal_status invalido"),
    (lambda f: f.update(confirmation_status="confirmado"), "nao_confirmado"),
    (lambda f: f["evidence"].update(url="http://openai.com/x"), "evidence.url"),
    (lambda f: f["evidence"].update(url="https://u:p@openai.com/x"), "evidence.url"),
    (lambda f: f["evidence"].update(classification="inspecao_direta"), "classification"),
    (lambda f: f["evidence"].update(title=""), "evidence.title"),
    (lambda f: f.update(investigation_date="02/12/2026"), "investigation_date"),
    (lambda f: f.update(investigation_date="2026-02-30"), "investigation_date"),
    (lambda f: f.update(country="Brasil"), "country"),
    (lambda f: f.update(language="por"), "language"),
    (lambda f: f.update(notes=""), "notes"),
])
def test_validacoes_negativas_do_contrato(tmp_path, alteracao, trecho):
    d = candidatas_base()
    alteracao(d["fontes"][0])
    with pytest.raises(D.ErroDiagnostico, match=trecho):
        carregar_candidatas_de(d, tmp_path)


def test_source_id_duplicado_e_versao(tmp_path):
    d = candidatas_base()
    d["fontes"].append(copy.deepcopy(d["fontes"][0]))
    with pytest.raises(D.ErroDiagnostico, match="duplicado"):
        carregar_candidatas_de(d, tmp_path)
    d = candidatas_base()
    d["versao"] = 2
    with pytest.raises(D.ErroDiagnostico, match="versao"):
        carregar_candidatas_de(d, tmp_path)


def test_yaml_inseguro_e_chave_duplicada_rejeitados(tmp_path):
    with pytest.raises(D.ErroDiagnostico, match="inseguro|invalido"):
        carregar_candidatas_de("versao: 1\nfontes: !!python/object/apply:os.system ['true']\n", tmp_path)
    texto = CANDIDATAS.read_text(encoding="utf-8").replace("    country: US\n", "    country: US\n    country: US\n", 1)
    with pytest.raises(D.ErroDiagnostico, match="duplicada"):
        carregar_candidatas_de(texto, tmp_path)


# ------------------------------------------------------------ isolamento
def test_carregador_operacional_nao_reconhece_candidatas():
    cand = D.carregar_fontes_candidatas(CANDIDATAS, FONTES, TEMAS)
    assert len(OPERACIONAL.fontes) == 25 and not set(cand) & set(OPERACIONAL.fontes)
    assert sum(f.enabled for f in OPERACIONAL.fontes.values()) == 0
    for arq in (RAIZ / "src" / "briefing").rglob("*.py"):
        assert "fontes_candidatas" not in arq.read_text(encoding="utf-8"), arq.name


def test_endpoint_de_candidata_exige_grupo_e_operacional_nao_aceita_grupo(tmp_path):
    d = diag_base()
    e = next(x for x in d["endpoints"] if x.get("grupo_ampliacao"))
    e.pop("grupo_ampliacao")
    e.pop("evidencia")
    with pytest.raises(D.ErroDiagnostico, match="exige grupo_ampliacao"):
        cfg_de(d, tmp_path)
    d = diag_base()
    op = next(x for x in d["endpoints"] if x["source_id"] == "bbc")
    op["grupo_ampliacao"] = "ampliacao_ia"
    op["evidencia"] = {"origem": "busca_documental", "titulo": "t", "classificacao": "resultado_busca_dominio_oficial",
                       "data": "2026-12-02", "limitacoes": "l"}
    with pytest.raises(D.ErroDiagnostico, match="somente para fontes candidatas"):
        cfg_de(d, tmp_path)


def test_referencia_a_fonte_inexistente_e_candidata_sem_endpoint(tmp_path):
    d = diag_base()
    next(x for x in d["endpoints"] if x.get("grupo_ampliacao"))["source_id"] = "fonte_inexistente"
    with pytest.raises(D.ErroDiagnostico, match="fonte desconhecida"):
        cfg_de(d, tmp_path)
    d = diag_base()
    d["endpoints"] = [x for x in d["endpoints"] if x["source_id"] != "abm"]
    d["hosts_autorizados"].remove("www.abmbrasil.com.br")
    with pytest.raises(D.ErroDiagnostico, match="sem endpoint associado"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("alteracao,trecho", [
    (lambda e: e.update(grupo_ampliacao="ampliacao_total"), "grupo_ampliacao invalido"),
    (lambda e: e.update(proveniencia="hipotese_padrao_url"), "proveniencia"),
    (lambda e: e["evidencia"].update(origem="inspecao_direta"), "busca_documental"),
    (lambda e: e["evidencia"].update(classificacao="pagina_oficial_inspecionada"), "classificacao"),
    (lambda e: e["evidencia"].update(data="2026-13-01"), "AAAA-MM-DD"),
    (lambda e: e["evidencia"].update(titulo=""), "evidencia.titulo"),
    (lambda e: e["evidencia"].pop("limitacoes"), "evidencia de ampliacao"),
    (lambda e: e.update(estado="confirmado"), "nao_confirmado"),
])
def test_proveniencia_documental_obrigatoria(tmp_path, alteracao, trecho):
    d = diag_base()
    alteracao(next(x for x in d["endpoints"] if x.get("grupo_ampliacao")))
    with pytest.raises(D.ErroDiagnostico, match=trecho):
        cfg_de(d, tmp_path)


def test_host_nao_autorizado_rejeitado(tmp_path):
    d = diag_base()
    next(x for x in d["endpoints"] if x["source_id"] == "openai")["url"] = "https://blogs.nvidia.com/feed/"
    with pytest.raises(D.ErroDiagnostico, match="host nao autorizado"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("inverter", [False, True], ids=["historico_primeiro", "candidato_primeiro"])
def test_url_duplicada_rejeitada_em_qualquer_ordem(tmp_path, inverter):
    d = diag_base()
    cand = next(x for x in d["endpoints"] if x["source_id"] == "ipea")
    hist = next(x for x in d["endpoints"] if x["source_id"] == "ministerio_fazenda" and "RSS" in x["url"])
    cand["url"] = hist["url"]  # mesmo host (www.gov.br), fontes diferentes
    # Fase 1B.1B.2E: os endpoints complementares do Ipea tambem usam www.ipea.gov.br
    # e citam a URL original como origem; saem do cenario para o host ficar sem uso.
    d["endpoints"] = [x for x in d["endpoints"]
                      if not (x["source_id"] == "ipea" and x.get("grupo_ampliacao") == "ampliacao_complementar")]
    if inverter:
        d["endpoints"].remove(cand)
        d["endpoints"].insert(0, cand)
    d["hosts_autorizados"].remove("www.ipea.gov.br")
    with pytest.raises(D.ErroDiagnostico, match="duplicad|repete"):
        cfg_de(d, tmp_path)


@pytest.mark.parametrize("inverter", [False, True], ids=["ordem_original", "ordem_invertida"])
def test_url_duplicada_entre_candidatas_rejeitada(tmp_path, inverter):
    d = diag_base()
    a = next(x for x in d["endpoints"] if x["source_id"] == "antt")
    b = next(x for x in d["endpoints"] if x["source_id"] == "antaq")
    b["url"] = a["url"]
    if inverter:
        d["endpoints"].remove(b)
        d["endpoints"].insert(0, b)
    with pytest.raises(D.ErroDiagnostico, match="URL duplicada"):
        cfg_de(d, tmp_path)


# ------------------------------------------------------------ grupos e contagens
def test_contagens_globais_e_historicas():
    c = cfg()
    assert len(c.endpoints) == 87 and len(c.hosts_autorizados) == 51  # 54 + 25 + 8 (Fase 1B.1B.2E)
    assert NOVOS_HOSTS <= set(c.hosts_autorizados) and len(NOVOS_HOSTS) == 22
    assert c.hosts_autorizados.count("www.gov.br") == 1
    assert len(D.endpoints_do_grupo(c, "completo")) == 54
    assert all(e.source_id in set(c.fontes_cadastradas) for e in D.endpoints_do_grupo(c, "completo"))
    assert len(c.fontes_candidatas) == 25 and len(c.fontes_cadastradas) == 25


@pytest.mark.parametrize("grupo", sorted(HISTORICOS))
def test_grupos_historicos_preservados(grupo):
    sel = D.endpoints_do_grupo(cfg(), grupo)
    assert len(sel) == HISTORICOS[grupo] and all(e.grupo_ampliacao is None for e in sel)


@pytest.mark.parametrize("grupo", sorted(ESPERADO_AMPLIACAO))
def test_selecao_exata_dos_grupos_de_ampliacao(grupo):
    c = cfg()
    sel = D.endpoints_do_grupo(c, grupo)
    assert [e.url for e in sel if e.url in ESPERADO_AMPLIACAO[grupo]] == [e.url for e in sel]
    assert {e.url for e in sel} == ESPERADO_AMPLIACAO[grupo] and len(sel) == len(ESPERADO_AMPLIACAO[grupo])
    assert all(e.source_id in set(c.fontes_candidatas) for e in sel)
    outros = set().union(*(v for k, v in ESPERADO_AMPLIACAO.items() if k != grupo))
    assert not {e.url for e in sel} & outros


def test_tamanhos_dos_grupos_de_ampliacao():
    c = cfg()
    assert [len(D.endpoints_do_grupo(c, g)) for g in D.GRUPOS_AMPLIACAO_ORIGINAIS] == [5, 6, 4, 7, 3]
    assert D.GRUPOS_AMPLIACAO == D.GRUPOS_AMPLIACAO_ORIGINAIS + ("ampliacao_complementar",)
    assert len(D.endpoints_do_grupo(c, "ampliacao_complementar")) == 8


# ------------------------------------------------------------ execucao simulada
class Relogio:
    def __init__(self) -> None:
        self.t = 1000.0

    def agora(self) -> float:
        return self.t

    def dormir(self, s: float) -> None:
        self.t += s


class RespFalsa:
    def __init__(self, status, corpo):
        self.status, self._corpo, self._pos = status, corpo, 0

    def getheaders(self):
        return [("content-type", "text/html")]

    def read(self, n):
        b = self._corpo[self._pos:self._pos + n]
        self._pos += len(b)
        return b

    def close(self):
        pass


class Rede:
    def __init__(self):
        self.pedidos: list[tuple[str, str]] = []

    def abrir(self, host, ip, limites, prazo, relogio):
        rede = self

        class Conexao:
            def connect(self):
                pass

            def request(self, metodo, caminho, headers):
                rede.pedidos.append((host, caminho))
                self._r = (404, b"") if caminho == "/robots.txt" else (200, b"<html><body>x</body></html>")

            def getresponse(self):
                return RespFalsa(*self._r)

            def close(self):
                pass

        return Conexao()


def _diagnostico():
    c = cfg()
    rede, rel = Rede(), Relogio()
    cliente = D.ClienteSeguro(c.hosts_autorizados, c.limites, c.user_agent, resolver=lambda h, t: [IP_PUBLICO],
                              abrir_conexao=rede.abrir, relogio=rel.agora, dormir=rel.dormir, agora_epoch=lambda: 1.8e9)
    agora = lambda: datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)  # noqa: E731
    return D.Diagnostico(c, cliente, agora), rede


@pytest.mark.parametrize("grupo", sorted(ESPERADO_AMPLIACAO))
def test_execucao_simulada_de_cada_grupo(grupo):
    d, rede = _diagnostico()
    rel = d.executar(grupo, "t", "r", "s")
    D.validar_relatorio(rel)
    conteudo = {f"https://{h}{p}" for h, p in rede.pedidos if p != "/robots.txt"}
    assert conteudo == ESPERADO_AMPLIACAO[grupo]
    robots_hosts = {h for h, p in rede.pedidos if p == "/robots.txt"}
    assert robots_hosts == {u.split("/")[2] for u in ESPERADO_AMPLIACAO[grupo]}
    assert all(r["origem_cadastral"] == "candidata_em_investigacao" for r in rel["resultados"])
    assert rel["contagens"]["fontes_operacionalmente_habilitadas"] == 0
    assert rel["contagens"]["endpoints_autorizacao_confirmada"] == 0
    assert all(e["dimensoes"]["habilitacao"] == "nao_habilitada" for r in rel["resultados"] for e in r["endpoints"])
    md = D.gerar_markdown(rel)
    assert "NAO habilitadas, sem autorizacao de uso" in md
    texto = (json.dumps(rel, ensure_ascii=False) + md).lower()
    assert "autorizada" not in texto.replace("nao_autorizada", "")


def test_grupo_historico_registra_origem_operacional_e_nao_consulta_candidatas():
    d, rede = _diagnostico()
    rel = d.executar("imprensa_internacional", "t", "r", "s")
    assert all(r["origem_cadastral"] == "operacional_cadastrada" for r in rel["resultados"])
    todos = set().union(*ESPERADO_AMPLIACAO.values())
    assert not {f"https://{h}{p}" for h, p in rede.pedidos} & todos


def test_url_nao_declarada_rejeitada_mesmo_em_host_autorizado():
    d, rede = _diagnostico()
    d.executar("ampliacao_ia", "t", "r", "s")
    n = len(rede.pedidos)
    for url in ("https://openai.com/outro-caminho", "https://www.microsoft.com/", "https://www.anthropic.com/news/x"):
        with pytest.raises(D.ErroSeguranca, match="nao declarada"):
            d._requisitar(url)
    assert len(rede.pedidos) == n  # nenhuma requisicao foi feita


# ------------------------------------------------------------ guarda de URLs (Fase 1B.1B.2B.1)
# Referencia: grupo ampliacao_ia. Toda URL abaixo deve ser recusada ANTES do
# transporte simulado (nenhum pedido novo em Rede.pedidos).
def _outros_endpoints() -> list:
    vistos: dict[str, int] = {}
    casos = []
    for e in diag_base()["endpoints"]:
        if e.get("grupo_ampliacao") == "ampliacao_ia":
            continue
        n = vistos[e["source_id"]] = vistos.get(e["source_id"], 0) + 1
        casos.append(pytest.param(e["url"], id=f"{e['source_id']}_{n}"))
    return casos


OUTROS_ENDPOINTS = _outros_endpoints()
_BASE = "https://deepmind.google/blog/rss.xml"
VARIANTES_REJEITADAS = [
    # 13 variantes de normalizacao investigadas na auditoria da PR #4
    pytest.param(_BASE + "?x=1", id="query"),
    pytest.param(_BASE + "#f", id="fragmento"),
    pytest.param(_BASE + "/", id="barra_final"),
    pytest.param("HTTPS://deepmind.google/blog/rss.xml", id="esquema_maiusculo"),
    pytest.param("https://DEEPMIND.GOOGLE/blog/rss.xml", id="host_maiusculo"),
    pytest.param("https://deepmind.google:443/blog/rss.xml", id="porta_443_explicita"),
    pytest.param("https://deepmind.google./blog/rss.xml", id="host_ponto_final"),
    pytest.param("http://deepmind.google/blog/rss.xml", id="http"),
    pytest.param(_BASE + "%2F", id="barra_codificada"),
    pytest.param(" " + _BASE, id="espaco_inicial"),
    pytest.param("https://deepmind.google/blog/rss.xml/../rss.xml", id="ponto_ponto"),
    pytest.param("https://deepmind.google/robots.txt?x", id="robots_query"),
    pytest.param("https://deepmind.google//robots.txt", id="robots_barra_dupla"),
    # caminhos nao declarados em hosts autorizados
    pytest.param("https://openai.com/outro-caminho", id="caminho_nao_declarado"),
    pytest.param("https://openai.com/", id="raiz_do_host"),
    pytest.param("https://www.anthropic.com/news/x", id="subcaminho"),
    pytest.param("https://openai.com/news/RSS.xml", id="caminho_maiusculo"),
    pytest.param("https://openai.com/news/rss%2Exml", id="caractere_codificado"),
    pytest.param("https://www.openai.com/news/rss.xml", id="host_com_www"),
    # variacoes indevidas de robots.txt
    pytest.param("http://openai.com/robots.txt", id="robots_http"),
    pytest.param("https://openai.com/ROBOTS.TXT", id="robots_maiusculo"),
    pytest.param("https://openai.com:443/robots.txt", id="robots_porta"),
    pytest.param("https://openai.com/robots.txt#x", id="robots_fragmento"),
    pytest.param("https://openai.com/sub/robots.txt", id="robots_subdiretorio"),
    pytest.param("https://www.fao.org/robots.txt", id="robots_de_outro_grupo"),
    # protocolos, portas, parametros, credenciais e espacos
    pytest.param("ftp://openai.com/news/rss.xml", id="ftp"),
    pytest.param("https://openai.com:8443/news/rss.xml", id="porta_8443"),
    pytest.param("https://openai.com/news/rss.xml?utm_source=x", id="parametro_utm"),
    pytest.param("https://u:p@openai.com/news/rss.xml", id="credenciais"),
    pytest.param("https://openai.com/news/rss.xml ", id="espaco_final"),
    pytest.param("https://openai.com/news/rss.xml\n", id="quebra_de_linha"),
]


@pytest.fixture(scope="module")
def diag_ia():
    d, rede = _diagnostico()
    d.executar("ampliacao_ia", "t", "r", "s")
    return d, rede


def test_conjunto_permitido_e_exatamente_o_declarado(diag_ia):
    d, _ = diag_ia
    hosts = {u.split("/")[2] for u in ESPERADO_AMPLIACAO["ampliacao_ia"]}
    assert d._urls_permitidas == ESPERADO_AMPLIACAO["ampliacao_ia"] | {f"https://{h}/robots.txt" for h in hosts}
    assert len(d._urls_permitidas) == 10 and isinstance(d._urls_permitidas, frozenset)


def _assert_rejeitada_sem_transporte(d, rede, url):
    n = len(rede.pedidos)
    with pytest.raises(D.ErroSeguranca, match="nao declarada"):
        d._requisitar(url)
    assert len(rede.pedidos) == n


@pytest.mark.parametrize("url", OUTROS_ENDPOINTS)
def test_endpoint_de_outro_grupo_rejeitado(diag_ia, url):
    _assert_rejeitada_sem_transporte(*diag_ia, url)


@pytest.mark.parametrize("url", VARIANTES_REJEITADAS)
def test_variante_nao_declarada_rejeitada(diag_ia, url):
    _assert_rejeitada_sem_transporte(*diag_ia, url)


def test_cobertura_das_urls_rejeitadas():
    # 74 endpoints anteriores + 8 do grupo ampliacao_complementar (Fase 1B.1B.2E)
    assert len(OUTROS_ENDPOINTS) == 82 and len(VARIANTES_REJEITADAS) == 31
    complementares = {e["url"] for e in diag_base()["endpoints"] if e.get("grupo_ampliacao") == "ampliacao_complementar"}
    assert len(complementares) == 8 and complementares <= {p.values[0] for p in OUTROS_ENDPOINTS}
    urls = [p.values[0] for p in OUTROS_ENDPOINTS + VARIANTES_REJEITADAS]
    assert len(set(urls)) == len(urls) and not set(urls) & ESPERADO_AMPLIACAO["ampliacao_ia"]


def test_falha_segura_antes_da_inicializacao():
    d, rede = _diagnostico()
    assert d._urls_permitidas == frozenset()
    for url in sorted(ESPERADO_AMPLIACAO["ampliacao_ia"]) + ["https://openai.com/robots.txt"]:
        with pytest.raises(D.ErroSeguranca, match="nao declarada"):
            d._requisitar(url)
    with pytest.raises(D.ErroSeguranca, match="nao declarada"):
        d._robots("openai.com")
    e = next(x for x in cfg().endpoints if x.source_id == "openai")
    with pytest.raises(D.ErroSeguranca, match="nao declarada"):
        d._diagnosticar_endpoint(e)
    assert rede.pedidos == [] and d.tentativas == 0


def test_rejeicao_da_guarda_interrompe_a_execucao(monkeypatch):
    d, rede = _diagnostico()
    monkeypatch.setattr(d, "_diagnosticar_endpoint", lambda e: d._requisitar(e.url + "?desvio=1"))
    with pytest.raises(D.ErroSeguranca, match="nao declarada"):
        d.executar("ampliacao_ia", "t", "r", "s")  # propagada; nunca convertida em sucesso
    assert rede.pedidos == []


# ------------------------------------------------------------ isolamento dos grupos (Fase 1B.1B.2B.1)
@pytest.mark.parametrize("grupo", D.GRUPOS_ORIGINAIS)
def test_candidata_em_grupo_historico_rejeitada_na_carga(tmp_path, grupo):
    d = diag_base()
    d["grupos"][grupo].append("openai")
    with pytest.raises(D.ErroDiagnostico, match=f"grupos.{grupo}: fonte candidata nao pode integrar grupo historico"):
        cfg_de(d, tmp_path)


def test_membro_nao_textual_em_grupo_historico_rejeitado(tmp_path):
    d = diag_base()
    d["grupos"]["florestal"].append(["openai"])
    with pytest.raises(D.ErroDiagnostico, match="identificadores textuais"):
        cfg_de(d, tmp_path)


def test_candidata_em_grupo_complementar_rejeitada(tmp_path):
    d = diag_base()
    e = next(x for x in d["endpoints"] if x["source_id"] == "openai")
    e.pop("grupo_ampliacao")
    e.update(grupo_complementar="complementar_florestal", prioridade="alta",
             evidencia={"origem": "busca_documental", "run_id": None, "endpoint_origem": None, "data": "2026-12-02"})
    with pytest.raises(D.ErroDiagnostico, match="candidata nao pode pertencer a grupo complementar"):
        cfg_de(d, tmp_path)


def test_grupos_isolados_por_cadastro():
    c = cfg()
    operacionais, candidatas = set(c.fontes_cadastradas), set(c.fontes_candidatas)
    brutos = diag_base()["grupos"]
    for g in D.GRUPOS_ORIGINAIS:
        assert c.grupos[g] == tuple(brutos[g]) and set(c.grupos[g]) <= operacionais
    for g in D.GRUPOS_COMPLEMENTARES:
        assert set(c.grupos[g]) <= operacionais
        assert all(e.source_id in operacionais for e in D.endpoints_do_grupo(c, g))
    for g in D.GRUPOS_AMPLIACAO:
        assert set(c.grupos[g]) <= candidatas
        assert all(e.source_id in candidatas for e in D.endpoints_do_grupo(c, g))
    assert c.grupos["completo"] == c.fontes_cadastradas
    assert all(e.grupo_ampliacao is None for e in c.endpoints if e.source_id in operacionais)


# ------------------------------------------------------------ validacao estrita (Fase 1B.1B.2B.1)
@pytest.mark.parametrize("versao", [1.0, True, False, "1", None, 0, 2, -1],
                         ids=["float_1_0", "true", "false", "texto_1", "nulo", "zero", "dois", "menos_um"])
def test_versao_exige_inteiro_1(tmp_path, versao):
    d = candidatas_base()
    d["versao"] = versao
    with pytest.raises(D.ErroDiagnostico, match="versao: somente o inteiro 1"):
        carregar_candidatas_de(d, tmp_path)


@pytest.mark.parametrize("campo,valor,trecho", [
    ("family", ["government"], "family nao reconhecida"),
    ("family", {"a": 1}, "family nao reconhecida"),
    ("themes", [["inteligencia_artificial"]], "themes:"),
    ("themes", [{"a": 1}], "themes:"),
    ("themes", [1], "themes:"),
    ("subthemes", [["gpt"]], "subthemes:"),
    ("source_id", ["openai"], "source_id vazio ou invalido"),
], ids=["family_lista", "family_dict", "themes_lista_aninhada", "themes_dict", "themes_numero",
        "subthemes_lista_aninhada", "source_id_lista"])
def test_tipos_invalidos_geram_erro_controlado(tmp_path, campo, valor, trecho):
    d = candidatas_base()
    d["fontes"][0][campo] = valor
    with pytest.raises(D.ErroDiagnostico, match=trecho):
        carregar_candidatas_de(d, tmp_path)


@pytest.mark.parametrize("campo,valor", [
    ("source_id", "openai\n"), ("source_id", "openai\t"), ("source_id", "open ai"), ("source_id", "openai\x00"),
    ("source_id", "OpenAI"), ("source_id", "openai-x"),
    ("subthemes", ["gpt\n"]), ("subthemes", ["a b"]), ("subthemes", ["x\x01"]), ("subthemes", ["Modelos"]),
], ids=["sid_quebra_final", "sid_tab", "sid_espaco", "sid_nulo", "sid_maiuscula", "sid_hifen",
        "sub_quebra_final", "sub_espaco", "sub_controle", "sub_maiuscula"])
def test_identificadores_exigem_correspondencia_integral(tmp_path, campo, valor):
    d = candidatas_base()
    d["fontes"][0][campo] = valor
    with pytest.raises(D.ErroDiagnostico, match=campo):
        carregar_candidatas_de(d, tmp_path)


def test_identificadores_validos_preservados():
    cand = D.carregar_fontes_candidatas(CANDIDATAS, FONTES, TEMAS)
    assert all(D._ID_FONTE_RE.fullmatch(s) for s in cand)
    assert all(D._ETIQUETA_RE.fullmatch(t) for f in cand.values() for t in f.subthemes)
    assert len(cand) == 25


def test_relatorio_historico_sem_origem_cadastral_continua_valido():
    d, _ = _diagnostico()
    rel = d.executar("ampliacao_clima", "t", "r", "s")
    historico = json.loads(json.dumps(rel))
    for r in historico["resultados"]:
        r.pop("origem_cadastral")
    D.validar_relatorio(historico)  # artefatos anteriores (sem o campo) permanecem validos
    assert "candidatas em investigacao" not in D.gerar_markdown(historico)
    ruim = json.loads(json.dumps(rel))
    ruim["resultados"][0]["origem_cadastral"] = "habilitada"
    with pytest.raises(D.ErroDiagnostico, match="origem_cadastral"):
        D.validar_relatorio(ruim)


# ------------------------------------------------------------ seguranca e workflow
def test_limites_de_seguranca_inalterados():
    assert dataclasses.asdict(cfg().limites) == dataclasses.asdict(D.Limites())


def test_workflow_oferece_os_grupos_de_ampliacao():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    entrada = wf.get("on", wf.get(True))["workflow_dispatch"]["inputs"]["grupo"]
    assert tuple(entrada["options"]) == D.GRUPOS_VALIDOS and entrada["default"] == "florestal"
    assert set(D.GRUPOS_AMPLIACAO) <= set(entrada["options"])
    assert "ampliacao_total" not in entrada["options"]


def test_node_ids_deste_modulo_dentro_do_limite(request):
    ids = [i.nodeid for i in request.session.items if "test_fontes_candidatas.py" in i.nodeid]
    assert ids and max(map(len, ids)) <= 200
