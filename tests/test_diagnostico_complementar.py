"""Testes OFFLINE dos grupos complementares do diagnostico (Fase 1B.1B.1).

Nenhum teste acessa a rede: DNS, conexoes e relogio sao simulados.
"""

from __future__ import annotations

import copy
import dataclasses
import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("diagnosticar_fontes_compl", RAIZ / "scripts" / "diagnosticar_fontes.py")
D = importlib.util.module_from_spec(_spec)
sys.modules["diagnosticar_fontes_compl"] = D
_spec.loader.exec_module(D)  # type: ignore[union-attr]

from briefing.configuracao import carregar_configuracao  # noqa: E402

CONFIG_DIAG = RAIZ / "config" / "diagnostico_fontes.yaml"
WORKFLOW = RAIZ / ".github" / "workflows" / "diagnostico_fontes.yml"
FONTES = tuple(carregar_configuracao(RAIZ / "config").fontes)
IP_PUBLICO = "93.184.216.34"

ESPERADO = {
    "complementar_florestal": {
        "https://www.forestsnews.org/pt-br/feed",
        "https://www.embrapa.br/en/busca-de-noticias/-/noticia/rss",
    },
    "complementar_oficial_brasileiro": {
        "https://www.gov.br/mdic/pt-br/assuntos/noticias/ultimas-noticias/RSS",
        "https://www.gov.br/mdic/pt-br/assuntos/noticias/ultimas-noticias/rss.xml",
        "https://www.gov.br/mdic/pt-br/assuntos/noticias/ultimas-noticias/atom.xml",
        "https://www.gov.br/fazenda/RSS",
        "https://www.gov.br/mma/pt-br/noticias/",
        "https://www.acobrasil.org.br/site/",
        "https://www.acobrasil.org.br/site/en/industry-data/",
        "https://iba.org/en/communications/press-room/",
    },
    "complementar_imprensa_nacional": {
        "https://valor.globo.com/rss/valor",
        "https://www.estadao.com.br/arc/outboundfeeds/feeds/rss/sections/geral/?body=%7B%22layout%22%3A%22google-news%22%7D",
        "https://oglobo.globo.com/rss/oglobo",
        "https://www.infomoney.com.br/feed/",
    },
}
ORIGINAIS_POR_GRUPO = {"florestal": 10, "oficial_brasileiro": 14, "imprensa_nacional": 9, "imprensa_internacional": 7}
DESCARTADOS = (  # anunciados nos diagnosticos, mas NAO adicionados
    "https://maisfloresta.com.br/comments/feed/",
    "https://www.forestsnews.org/pt-br/comments/feed",
    "https://www.infomoney.com.br/comments/feed/",
    "https://www.infomoney.com.br/web-stories/feed/",
)


def cfg():
    return D.carregar_config_diagnostico(CONFIG_DIAG, FONTES)


def dados_base() -> dict:
    return yaml.safe_load(CONFIG_DIAG.read_text(encoding="utf-8"))


def cfg_de(dados: dict, tmp_path: Path):
    p = tmp_path / "diag.yaml"
    p.write_text(yaml.safe_dump(dados, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return D.carregar_config_diagnostico(p, FONTES)


def _primeiro_complementar(dados: dict, grupo: str = "complementar_imprensa_nacional") -> dict:
    return next(e for e in dados["endpoints"] if e.get("grupo_complementar") == grupo)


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


def executar(grupo: str):
    c = cfg()
    rede, rel = Rede(), Relogio()
    cliente = D.ClienteSeguro(c.hosts_autorizados, c.limites, c.user_agent, resolver=lambda h, t: [IP_PUBLICO],
                              abrir_conexao=rede.abrir, relogio=rel.agora, dormir=rel.dormir, agora_epoch=lambda: 1.8e9)
    agora = lambda: datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)  # noqa: E731
    relatorio = D.Diagnostico(c, cliente, agora).executar(grupo, "t", "r", "s")
    D.validar_relatorio(relatorio)
    return relatorio, rede


def _url(host_caminho: tuple[str, str]) -> str:
    return f"https://{host_caminho[0]}{host_caminho[1]}"


# ------------------------------------------------------------ configuracao
def test_configuracao_complementar_valida():
    c = cfg()
    compl = [e for e in c.endpoints if e.grupo_complementar]
    historicos = [e for e in c.endpoints if e.source_id in set(c.fontes_cadastradas)]
    assert len(compl) == 14 and len(historicos) == 54
    for e in compl:
        assert e.estado == "nao_confirmado" and e.prioridade in D.PRIORIDADES
        assert set(e.evidencia) == {"origem", "run_id", "endpoint_origem", "data"}
    # A Fase 1B.1B.1 nao adicionou hosts: os historicos continuam 29.
    assert len({e.host for e in historicos}) == 29
    # Totais apos a Fase 1B.1B.2E: 54 historicos + 25 de ampliacao original + 8 do
    # grupo ampliacao_complementar (candidatas) = 87 endpoints; hosts seguem 51.
    assert len(c.endpoints) == 87 and len(c.hosts_autorizados) == 51
    assert sum(e.grupo_ampliacao in D.GRUPOS_AMPLIACAO_ORIGINAIS for e in c.endpoints) == 25
    assert sum(e.grupo_ampliacao == "ampliacao_complementar" for e in c.endpoints) == 8


@pytest.mark.parametrize("grupo", sorted(ESPERADO))
def test_selecao_exata_dos_grupos_complementares(grupo):
    sel = D.endpoints_do_grupo(cfg(), grupo)
    assert {e.url for e in sel} == ESPERADO[grupo]
    assert all(e.grupo_complementar == grupo for e in sel)


@pytest.mark.parametrize("grupo", sorted(ORIGINAIS_POR_GRUPO))
def test_grupos_originais_preservados(grupo):
    sel = D.endpoints_do_grupo(cfg(), grupo)
    assert len(sel) == ORIGINAIS_POR_GRUPO[grupo]
    assert all(e.grupo_complementar is None for e in sel)


def test_grupo_completo_consulta_todos_os_endpoints():
    c = cfg()
    sel = D.endpoints_do_grupo(c, "completo")
    assert len(sel) == 54 and set(c.grupos["completo"]) == set(FONTES)
    assert sum(e.grupo_complementar is not None for e in sel) == 14


def test_sem_sobreposicao_entre_originais_e_complementares():
    c = cfg()
    originais = {e.url for e in c.endpoints if e.grupo_complementar is None}
    complementares = [e.url for e in c.endpoints if e.grupo_complementar]
    assert len(complementares) == len(set(complementares)) and not originais & set(complementares)
    assert not set(DESCARTADOS) & {e.url for e in c.endpoints}


@pytest.mark.parametrize("grupo", sorted(ESPERADO))
def test_execucao_consulta_somente_os_endpoints_previstos(grupo):
    rel, rede = executar(grupo)
    conteudo = {_url(p) for p in rede.pedidos if p[1] != "/robots.txt"}
    assert conteudo == ESPERADO[grupo]
    originais = {e.url for e in cfg().endpoints if e.grupo_complementar is None}
    assert not conteudo & originais  # nenhuma repeticao involuntaria
    assert rel["contagens"]["endpoints_candidatos"] == len(ESPERADO[grupo])
    assert rel["contagens"]["fontes_operacionalmente_habilitadas"] == 0
    assert rel["contagens"]["endpoints_autorizacao_confirmada"] == 0


def test_execucao_de_grupo_original_nao_consulta_complementares():
    _, rede = executar("imprensa_nacional")
    conteudo = {_url(p) for p in rede.pedidos if p[1] != "/robots.txt"}
    assert not conteudo & ESPERADO["complementar_imprensa_nacional"]


# ------------------------------------------------------------ rejeicoes
def test_grupo_desconhecido_e_url_livre_rejeitados():
    with pytest.raises(D.ErroDiagnostico, match="grupo invalido"):
        D.endpoints_do_grupo(cfg(), "complementar_internacional")
    for arg in ("complementar_x", "https://www.gov.br/fazenda/RSS"):
        with pytest.raises(SystemExit):
            D.main(["--grupo", arg, "--saida", "x"])


@pytest.mark.parametrize("alteracao,trecho", [
    (lambda e: e.update(grupo_complementar="complementar_internacional"), "grupo_complementar invalido"),
    (lambda e: e.update(source_id="bbc"), "nao pertence ao grupo"),
    (lambda e: e.update(prioridade="urgente"), "prioridade invalida"),
    (lambda e: e.update(url="https://outro.example.com/feed"), "host nao autorizado"),
    (lambda e: e.update(url="https://oglobo.globo.com/"), "repete endpoint"),  # original de outra fonte
    (lambda e: e.update(estado="confirmado"), "nao_confirmado"),
    (lambda e: e.pop("evidencia"), "campos esperados"),
    (lambda e: e.pop("prioridade"), "campos esperados"),
    (lambda e: e["evidencia"].update(run_id=None), "run_id"),
    (lambda e: e["evidencia"].update(run_id=True), "run_id"),
    (lambda e: e["evidencia"].update(data="02/12/2026"), "AAAA-MM-DD"),
    (lambda e: e["evidencia"].update(data="2026-13-40"), "data invalida"),
    (lambda e: e["evidencia"].update(origem="palpite"), "origem invalida"),
    (lambda e: e["evidencia"].update(endpoint_origem="https://oglobo.globo.com/"), "mesma fonte"),
    (lambda e: e["evidencia"].update(endpoint_origem="https://valor.globo.com/inexistente"), "mesma fonte"),
    (lambda e: e.update(proveniencia="hipotese_padrao_url"), "proveniencia"),
    (lambda e: e["evidencia"].pop("data"), "evidencia deve ter"),
])
def test_proveniencia_e_regras_complementares_validadas(tmp_path, alteracao, trecho):
    d = dados_base()
    alteracao(_primeiro_complementar(d))
    with pytest.raises(D.ErroDiagnostico, match=trecho):
        cfg_de(d, tmp_path)


def test_busca_documental_nao_aceita_run_nem_endpoint_de_origem(tmp_path):
    d = dados_base()
    e = next(x for x in d["endpoints"] if x.get("evidencia", {}).get("origem") == "busca_documental")
    e["evidencia"]["run_id"] = 46892292218
    with pytest.raises(D.ErroDiagnostico, match="busca documental"):
        cfg_de(d, tmp_path)


def test_complementar_duplicado_rejeitado(tmp_path):
    d = dados_base()
    d["endpoints"].append(copy.deepcopy(_primeiro_complementar(d)))
    with pytest.raises(D.ErroDiagnostico, match="duplicado"):
        cfg_de(d, tmp_path)


def test_grupo_complementar_vazio_rejeitado(tmp_path):
    d = dados_base()
    d["endpoints"] = [e for e in d["endpoints"] if e.get("grupo_complementar") != "complementar_florestal"]
    with pytest.raises(D.ErroDiagnostico, match="sem endpoints"):
        cfg_de(d, tmp_path)


def test_grupos_originais_nao_podem_declarar_complementares_em_grupos(tmp_path):
    d = dados_base()
    d["grupos"]["complementar_florestal"] = ["forests_news"]
    with pytest.raises(D.ErroDiagnostico, match="grupos esperados"):
        cfg_de(d, tmp_path)


# ------------------------------------------------------------ seguranca e workflow
def test_limites_de_seguranca_preservados():
    assert dataclasses.asdict(cfg().limites) == dataclasses.asdict(D.Limites())


def test_nenhuma_habilitacao_operacional():
    assert sum(f.enabled for f in carregar_configuracao(RAIZ / "config").fontes.values()) == 0


def test_workflow_oferece_somente_grupos_declarados():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    entrada = wf.get("on", wf.get(True))["workflow_dispatch"]["inputs"]
    assert set(entrada) == {"grupo"} and entrada["grupo"]["type"] == "choice"
    assert tuple(entrada["grupo"]["options"]) == D.GRUPOS_VALIDOS
    assert set(D.GRUPOS_COMPLEMENTARES) <= set(entrada["grupo"]["options"])


def test_node_ids_deste_modulo_dentro_do_limite(request):
    ids = [i.nodeid for i in request.session.items if "test_diagnostico_complementar.py" in i.nodeid]
    assert ids and max(map(len, ids)) <= 200
