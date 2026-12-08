"""Testes OFFLINE do diagnostico de fontes (Fases 1B.1A e 1B.1A.1).

Nenhum teste acessa a rede: resolucao DNS, conexoes, relogio e pausas sao
simulados (o grupo H usa apenas socketpair local e processos auxiliares
locais que NAO resolvem nomes). Grupos: A (configuracao), B (seguranca),
C (classificacao HTTP), D (formatos), E (relatorios), F (workflow),
G (orcamento global), H (prazo efetivo), I (persistencia), J (sanitizacao),
K (injecao), L (classificacao multidimensional), M (compressao, Crawl-delay,
Retry-After), N (workflow 1B.1A.1), O (DTD).
"""

from __future__ import annotations

import email.utils
import gzip
import http.client
import importlib.util
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("diagnosticar_fontes", RAIZ / "scripts" / "diagnosticar_fontes.py")
D = importlib.util.module_from_spec(_spec)
sys.modules["diagnosticar_fontes"] = D
_spec.loader.exec_module(D)  # type: ignore[union-attr]

from briefing.configuracao import carregar_configuracao  # noqa: E402

CONFIG_DIAG = RAIZ / "config" / "diagnostico_fontes.yaml"
WORKFLOW = RAIZ / ".github" / "workflows" / "diagnostico_fontes.yml"
FONTES = tuple(carregar_configuracao(RAIZ / "config").fontes)
IP_PUBLICO = "93.184.216.34"
FLORESTAIS = {"mais_floresta", "malinovski", "imaflora", "embrapa_florestas", "forests_news"}
EPOCH_FIXO = 1_796_040_000.0  # 2026-11-30T12:00:00Z


# ============================================================ utilitarios
class Relogio:
    def __init__(self) -> None:
        self.t = 1000.0
        self.pausas: list[float] = []

    def agora(self) -> float:
        return self.t

    def dormir(self, s: float) -> None:
        self.pausas.append(s)
        self.t += s


class RespFalsa:
    def __init__(self, status, cabecalhos, corpo):
        self.status = status
        self._cab = list(cabecalhos.items())
        self._corpo = corpo
        self._pos = 0
        self.fechada = False

    def getheaders(self):
        return self._cab

    def read(self, n):
        if isinstance(self._corpo, BaseException):
            raise self._corpo
        bloco = self._corpo[self._pos:self._pos + n]
        self._pos += len(bloco)
        return bloco

    def close(self):
        self.fechada = True


class Rede:
    """Servidor falso: respostas por (host, caminho); registra conexoes.

    Uma resposta pode ser uma excecao (levantada em getresponse). ``custo_s``
    avanca o relogio simulado a cada requisicao.
    """

    def __init__(self, respostas=None, padrao=(404, {}, b""), relogio=None, custo_s=0.0):
        self.respostas = respostas or {}
        self.padrao = padrao
        self.conexoes: list[tuple[str, str]] = []
        self.pedidos: list[tuple[str, str, dict]] = []
        self.erro_por_host: dict[str, BaseException] = {}
        self.prazos: list[tuple[float, float]] = []
        self.relogio = relogio
        self.custo_s = custo_s
        self.respostas_abertas: list[RespFalsa] = []

    def abrir(self, host, ip, limites, prazo, relogio):
        self.conexoes.append((host, ip))
        self.prazos.append((relogio(), prazo))
        rede = self

        class Conexao:
            def connect(self):
                pass

            def request(self, metodo, caminho, headers):
                if host in rede.erro_por_host:
                    raise rede.erro_por_host[host]
                rede.pedidos.append((host, caminho, headers))
                if rede.relogio is not None and rede.custo_s:
                    rede.relogio.t += rede.custo_s
                self._r = rede.respostas.get((host, caminho), rede.padrao)

            def getresponse(self):
                if isinstance(self._r, BaseException):
                    raise self._r
                st, cab, corpo = self._r
                r = RespFalsa(st, cab, corpo)
                rede.respostas_abertas.append(r)
                return r

            def close(self):
                pass

        return Conexao()


def resolver_publico(h, t):
    return [IP_PUBLICO]


def cliente(rede: Rede, hosts=("exemplo.org",), resolver=None, limites=None, relogio=None, orcamento=None):
    r = relogio or rede.relogio or Relogio()
    return D.ClienteSeguro(
        hosts, limites or D.Limites(), "agente-teste/1.0", orcamento=orcamento,
        resolver=resolver or resolver_publico, abrir_conexao=rede.abrir,
        relogio=r.agora, dormir=r.dormir, agora_epoch=lambda: EPOCH_FIXO,
    )


def cfg_real():
    return D.carregar_config_diagnostico(CONFIG_DIAG, FONTES)


def cfg_de(dados: dict, tmp_path: Path):
    p = tmp_path / "diag.yaml"
    p.write_text(yaml.safe_dump(dados, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return D.carregar_config_diagnostico(p, FONTES)


def dados_base() -> dict:
    return yaml.safe_load(CONFIG_DIAG.read_text(encoding="utf-8"))


def agora_fixo():
    return datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _natureza_padrao(tipo):
    return "feed_jornalistico" if tipo in ("rss", "atom") else ("natureza_desconhecida" if tipo == "feed_desconhecido" else "pagina_noticias")


def _cfg_minima(hosts, endpoints, grupos=None, limites=None):
    eps = []
    for item in endpoints:
        s, u, t = item[:3]
        nat = item[3] if len(item) > 3 else _natureza_padrao(t)
        eps.append(D.EndpointCandidato(source_id=s, url=u, tipo=t, natureza=nat, proveniencia="cadastro_fontes_yaml",
                                       estado="nao_confirmado", justificativa="j", restricoes="r", host=u.split("/")[2]))
    g = {"florestal": ("mais_floresta",), "oficial_brasileiro": ("agencia_brasil",), "imprensa_nacional": ("g1",),
         "imprensa_internacional": ("reuters",), "completo": FONTES}
    g.update(grupos or {})
    return D.ConfigDiagnostico(limites or D.Limites(), "agente-teste/1.0", tuple(hosts), g, "florestal", tuple(eps), FONTES)


def rodar(cfg, rede, **kw):
    c = kw.pop("cli", None) or cliente(rede, hosts=cfg.hosts_autorizados, **kw)
    return D.Diagnostico(cfg, c, agora_fixo).executar("florestal", "t", "r", "s"), c


def ep_unico(corpo, ct, tipo="rss", natureza=None, extra_cab=None, status=200):
    rede = Rede({
        ("exemplo.org", "/robots.txt"): (404, {}, b""),
        ("exemplo.org", "/f"): (status, {"content-type": ct, **(extra_cab or {})}, corpo),
    })
    item = ("mais_floresta", "https://exemplo.org/f", tipo) + ((natureza,) if natureza else ())
    cfg = _cfg_minima(["exemplo.org"], [item])
    rel, _ = rodar(cfg, rede)
    D.validar_relatorio(rel)
    return rel["resultados"][0]["endpoints"][0], rel, rede


RSS_OK = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Canal</title>
<item><title>TITULO_SIGILOSO</title><link>https://exemplo.org/a</link><guid>a1</guid>
<pubDate>Thu, 26 Nov 2026 19:08:00 -0300</pubDate><dc:creator>Autor</dc:creator>
<description>TEXTO_INTEGRAL_DA_NOTICIA</description><category>economia</category></item>
<item><title>Outro</title><link>https://exemplo.org/b</link><pubDate>Thu, 26 Nov 2026 19:08:00 -0000</pubDate></item>
</channel></rss>"""

RSS_DATAS_OK = b"""<rss version="2.0"><channel><title>C</title>
<item><title>A</title><link>https://exemplo.org/a</link><pubDate>Thu, 26 Nov 2026 19:08:00 -0300</pubDate></item>
<item><title>B</title><link>https://exemplo.org/b</link><pubDate>Thu, 26 Nov 2026 20:08:00 GMT</pubDate></item>
</channel></rss>"""

ATOM_OK = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>F</title>
<entry><title>E1</title><link href="https://exemplo.org/e1"/><id>urn:e1</id>
<published>2026-11-26T10:00:00-03:00</published><updated>2026-11-27T09:00:00Z</updated>
<author><name>Fulana</name></author><summary>Resumo</summary></entry>
</feed>"""


PADROES_AGREGADORES = ("feeder", "feedspot", "follow.it", "rss.app")
HOSTS_AGREGADORES_HIPOTETICOS = (
    "news.google.com", "news.google.com.br", "pt.news.google.com", "news.google.co.uk",  # Google News
    "google.com", "www.google.com.br", "feeds.google.com", "googlenews.example", "blog.google",  # outros "google"
    "feeder.co", "app.feedspot.com", "follow.it", "rss.app",  # agregadores originalmente proibidos
)


def _violacoes_agregadores(hosts_historicos, hosts_totais) -> list[str]:
    """Regra contra agregadores (Fase 1B.1B.2B.1). Historicos: regra original
    integral (qualquer 'google' proibido). Total: somente a excecao individual
    'deepmind.google' pode conter 'google'; demais padroes sempre proibidos."""
    violacoes = [h for h in hosts_historicos if "google" in h or any(p in h for p in PADROES_AGREGADORES)]
    violacoes += [h for h in hosts_totais if "google" in h and h != "deepmind.google"]
    violacoes += [h for h in hosts_totais if any(p in h for p in PADROES_AGREGADORES)]
    return sorted(set(violacoes))


def celulas_md(linha: str) -> int:
    """Numero de separadores de coluna NAO escapados numa linha de tabela."""
    return len(re.findall(r"(?<!\\)\|", linha))


# ============================================================ Grupo A
class TestGrupoAConfiguracao:
    def test_config_real_valida(self):
        c = cfg_real()
        assert set(c.grupos) == set(D.GRUPOS_VALIDOS)
        assert c.grupo_padrao == "florestal"
        assert set(c.grupos["florestal"]) == FLORESTAIS
        assert len(c.grupos["completo"]) == 25 and set(c.grupos["completo"]) == set(FONTES)
        assert all(e.estado == "nao_confirmado" for e in c.endpoints)
        assert all(e.proveniencia in D.PROVENIENCIAS for e in c.endpoints)
        assert all(e.natureza in D.NATUREZAS for e in c.endpoints)
        # 40 candidatos originais (Fase 1B.1A) + 14 complementares (Fase 1B.1B.1) = 54 historicos
        historicos = [e for e in c.endpoints if e.source_id in set(c.fontes_cadastradas)]
        assert sum(e.grupo_complementar is None for e in historicos) == 40 and len(historicos) == 54
        # + 25 de fontes candidatas (Fase 1B.1B.2B) + 8 complementares de candidatas (Fase 1B.1B.2E) = 87
        assert len(c.endpoints) == 87 and sum(e.grupo_ampliacao is not None for e in c.endpoints) == 33
        assert sum(e.grupo_ampliacao in D.GRUPOS_AMPLIACAO_ORIGINAIS for e in c.endpoints) == 25

    def test_florestais_tem_candidatos(self):
        ids = {e.source_id for e in cfg_real().endpoints}
        assert FLORESTAIS <= ids

    def test_alice_marcado_como_repositorio_tecnico(self):
        alice = [e for e in cfg_real().endpoints if "alice.cnptia" in e.url]
        assert alice and "NAO feed jornalistico" in alice[0].restricoes
        assert alice[0].natureza == "repositorio_cientifico"

    def test_sem_google_news_nem_agregadores(self):
        c = cfg_real()
        # Regra historica preservada integralmente sobre os hosts das fontes operacionais.
        historicos = {e.host for e in c.endpoints if e.source_id in set(c.fontes_cadastradas)}
        assert len(historicos) == 29
        assert not any("google" in h or "feeder" in h or "feedspot" in h or "follow.it" in h or "rss.app" in h for h in historicos)
        # Conjunto total (Fase 1B.1B.2B.1): "deepmind.google" e uma EXCECAO INDIVIDUAL,
        # nao uma autorizacao generica de dominios Google.
        assert _violacoes_agregadores(historicos, c.hosts_autorizados) == []
        assert {h for h in c.hosts_autorizados if "google" in h} == {"deepmind.google"}
        # A regra detecta a introducao hipotetica de agregadores (sem alterar a configuracao real).
        for hipotetico in HOSTS_AGREGADORES_HIPOTETICOS:
            assert hipotetico not in c.hosts_autorizados
            assert _violacoes_agregadores(historicos, set(c.hosts_autorizados) | {hipotetico}), hipotetico
            assert _violacoes_agregadores(historicos | {hipotetico}, c.hosts_autorizados), hipotetico

    def test_configuracao_operacional_intacta(self):
        cfg = carregar_configuracao(RAIZ / "config")
        assert sum(f.enabled for f in cfg.fontes.values()) == 0
        assert len(cfg.fontes) == 25 and len(cfg.temas) == 7 and len(cfg.regras.regras) == 33

    def test_grupo_invalido(self):
        d = D.Diagnostico(cfg_real(), cliente(Rede()), agora_fixo)
        with pytest.raises(D.ErroDiagnostico, match="grupo invalido"):
            d.executar("qualquer", "x", "r", "s")
        with pytest.raises(SystemExit):
            D.main(["--grupo", "https://evil.example"])

    def test_hosts_duplicados(self, tmp_path):
        d = dados_base()
        d["hosts_autorizados"].append(d["hosts_autorizados"][0])
        with pytest.raises(D.ErroDiagnostico, match="duplicados"):
            cfg_de(d, tmp_path)

    @pytest.mark.parametrize("url", ["http://maisfloresta.com.br/", "https://maisfloresta.com.br:8443/", "ftp://maisfloresta.com.br/", "https://user:pw@maisfloresta.com.br/"])
    def test_url_invalida(self, tmp_path, url):
        d = dados_base()
        d["endpoints"][0]["url"] = url
        with pytest.raises(D.ErroDiagnostico):
            cfg_de(d, tmp_path)

    def test_host_nao_autorizado(self, tmp_path):
        d = dados_base()
        d["endpoints"][0]["url"] = "https://nao-autorizado.example.com/"
        with pytest.raises(D.ErroDiagnostico, match="host nao autorizado"):
            cfg_de(d, tmp_path)

    @pytest.mark.parametrize("valor", ["", "inventada", None])
    def test_endpoint_sem_proveniencia(self, tmp_path, valor):
        d = dados_base()
        d["endpoints"][0]["proveniencia"] = valor
        with pytest.raises(D.ErroDiagnostico, match="proveniencia"):
            cfg_de(d, tmp_path)

    def test_fonte_desconhecida(self, tmp_path):
        d = dados_base()
        d["endpoints"][0]["source_id"] = "fonte_inexistente"
        with pytest.raises(D.ErroDiagnostico, match="fonte desconhecida"):
            cfg_de(d, tmp_path)
        d = dados_base()
        d["grupos"]["florestal"].append("fonte_inexistente")
        with pytest.raises(D.ErroDiagnostico, match="fontes desconhecidas"):
            cfg_de(d, tmp_path)

    def test_candidato_nao_pode_nascer_confirmado(self, tmp_path):
        d = dados_base()
        d["endpoints"][0]["estado"] = "confirmado"
        with pytest.raises(D.ErroDiagnostico, match="nao_confirmado"):
            cfg_de(d, tmp_path)

    def test_endpoint_duplicado_e_host_orfao(self, tmp_path):
        d = dados_base()
        d["endpoints"].append(dict(d["endpoints"][0]))
        with pytest.raises(D.ErroDiagnostico, match="duplicado"):
            cfg_de(d, tmp_path)
        d = dados_base()
        d["hosts_autorizados"].append("sobrando.example.com")
        with pytest.raises(D.ErroDiagnostico, match="sem endpoint"):
            cfg_de(d, tmp_path)

    @pytest.mark.parametrize("campo,valor", [("max_requisicoes_por_host", 7), ("intervalo_min_host_s", 1.0), ("max_bytes_resposta", 3 * 1024 * 1024), ("timeout_conexao_s", 0), ("timeout_leitura_s", True)])
    def test_limites_conservadores(self, tmp_path, campo, valor):
        d = dados_base()
        d["limites"][campo] = valor
        with pytest.raises(D.ErroDiagnostico):
            cfg_de(d, tmp_path)

    def test_cli_validar_config_sem_rede(self, capsys):
        assert D.main(["--validar-config"]) == 0
        assert "endpoints candidatos" in capsys.readouterr().out

    def test_cli_sem_saida_falha_explicitamente(self):
        assert D.main(["--grupo", "florestal"]) == 2


# ============================================================ Grupo B
class TestGrupoBSeguranca:
    @pytest.mark.parametrize("url,trecho", [
        ("http://exemplo.org/", "esquema"),
        ("https://exemplo.org:8443/", "porta"),
        ("https://u:p@exemplo.org/", "credenciais"),
        ("https://outro.org/", "nao autorizado"),
        ("https://93.184.216.34/", "IP literal"),
        ("javascript:alert(1)", "esquema"),
        ("file:///etc/passwd", "esquema"),
        ("data:text/html,x", "esquema"),
    ])
    def test_urls_recusadas(self, url, trecho):
        with pytest.raises(D.ErroSeguranca, match=trecho):
            D.validar_url_destino(url, ["exemplo.org"])

    @pytest.mark.parametrize("ip", [
        "127.0.0.1", "10.0.0.1", "172.16.5.4", "192.168.1.1", "100.64.0.1", "0.0.0.0",
        "169.254.1.1", "169.254.169.254", "224.0.0.1", "240.0.0.1", "255.255.255.255",
        "::1", "fc00::1", "fd00:ec2::254", "fe80::1", "ff02::1", "::",
        "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254", "2002:0a00:0001::1",
        "nao-e-ip",
    ])
    def test_ips_nao_publicos(self, ip):
        assert not D.ip_e_publico(ip)

    @pytest.mark.parametrize("ip", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111", "::ffff:8.8.8.8"])
    def test_ips_publicos(self, ip):
        assert D.ip_e_publico(ip)

    def test_resolucao_publica_e_privada_simultanea(self):
        rede = Rede()
        c = cliente(rede, resolver=lambda h, t: [IP_PUBLICO, "10.0.0.5"])
        with pytest.raises(D.ErroSeguranca, match="nao publico"):
            c.obter("https://exemplo.org/")
        assert rede.conexoes == []  # nenhuma conexao aberta

    def test_dns_rebinding_resolucao_unica_e_ip_fixado(self):
        chamadas = []

        def resolver(h, t):
            chamadas.append(h)
            return [IP_PUBLICO] if len(chamadas) == 1 else ["127.0.0.1"]

        rede = Rede({("exemplo.org", "/"): (200, {"content-type": "text/html"}, b"<html></html>")})
        c = cliente(rede, resolver=resolver)
        c.obter("https://exemplo.org/")
        assert chamadas == ["exemplo.org"]  # uma resolucao por requisicao
        assert rede.conexoes == [("exemplo.org", IP_PUBLICO)]  # conecta ao IP validado
        with pytest.raises(D.ErroSeguranca):  # segunda resolucao maliciosa recusada
            c.obter("https://exemplo.org/")
        assert len(rede.conexoes) == 1

    def test_conexao_fixada_usa_ip_validado_e_sni_do_host(self, monkeypatch):
        capturado = {}

        class SockFalso:
            def __init__(self, par):
                self.par = par

            def getpeername(self):
                return (self.par, 443)

            def settimeout(self, t):
                capturado["timeout_handshake"] = t

            def close(self):
                capturado["fechado"] = True

        class TlsFalso:
            def do_handshake(self):
                capturado["handshake"] = True

            def settimeout(self, t):
                capturado.setdefault("timeouts_operacao", []).append(t)

        class CtxFalso:
            def wrap_socket(self, sock, server_hostname, do_handshake_on_connect=True):
                capturado["sni"] = server_hostname
                capturado["handshake_automatico"] = do_handshake_on_connect
                return TlsFalso()

        def criar(endereco, timeout):
            capturado["endereco"] = endereco
            capturado["timeout_conexao"] = timeout
            return SockFalso(endereco[0])

        monkeypatch.setattr(D.socket, "create_connection", criar)
        lim = D.Limites()
        rel = Relogio()
        conn = D._ConexaoFixada("exemplo.org", IP_PUBLICO, lim, CtxFalso(), rel.t + 20.0, rel.agora)
        conn.connect()
        assert capturado["endereco"] == (IP_PUBLICO, 443)
        assert capturado["sni"] == "exemplo.org" and capturado["handshake_automatico"] is False
        assert capturado["handshake"] is True
        assert (capturado["timeout_conexao"], capturado["timeout_handshake"]) == (5.0, 10.0)
        assert isinstance(conn.sock, D._SocketComPrazo)

        monkeypatch.setattr(D.socket, "create_connection", lambda e, timeout: SockFalso("10.9.9.9"))
        with pytest.raises(D.ErroSeguranca, match="difere"):
            D._ConexaoFixada("exemplo.org", IP_PUBLICO, lim, CtxFalso(), rel.t + 20.0, rel.agora).connect()

    def test_prefere_ipv4_e_exige_todos_publicos(self):
        assert D.escolher_ip(["2606:4700:4700::1111", "93.184.216.34", "104.16.0.1"]) == "104.16.0.1"
        assert D.escolher_ip(["2606:4700:4700::1111"]) == "2606:4700:4700::1111"
        rede = Rede(padrao=(200, {}, b""))
        cliente(rede, resolver=lambda h, t: ["2606:4700:4700::1111", IP_PUBLICO]).obter("https://exemplo.org/")
        assert rede.conexoes == [("exemplo.org", IP_PUBLICO)]
        with pytest.raises(D.ErroSeguranca):
            cliente(Rede(), resolver=lambda h, t: [IP_PUBLICO, "fe80::1"]).obter("https://exemplo.org/")

    def test_contexto_tls_verifica_certificado_e_host(self):
        ctx = D.contexto_tls()
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
        assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2

    def test_tls_invalido_classificado(self):
        rede = Rede()
        rede.erro_por_host["exemplo.org"] = ssl.SSLCertVerificationError("certificado invalido")
        c = cliente(rede)
        with pytest.raises(ssl.SSLError) as exc:
            c.obter("https://exemplo.org/")
        assert D.classificar_excecao(exc.value) is D.Classe.ERRO_TLS

    def test_resposta_grande_por_content_length(self):
        rede = Rede({("exemplo.org", "/"): (200, {"content-length": str(3 * 1024 * 1024)}, b"x")})
        with pytest.raises(D.LimiteExcedido) as exc:
            cliente(rede).obter("https://exemplo.org/")
        assert exc.value.tipo == "resposta"

    def test_resposta_grande_sem_content_length(self):
        rede = Rede({("exemplo.org", "/"): (200, {}, b"x" * (2 * 1024 * 1024 + 1))})
        with pytest.raises(D.LimiteExcedido) as exc:
            cliente(rede).obter("https://exemplo.org/")
        assert exc.value.tipo == "resposta"

    def test_bomba_de_compressao(self):
        bomba = gzip.compress(b"\0" * (20 * 1024 * 1024))
        assert len(bomba) < 2 * 1024 * 1024
        rede = Rede({("exemplo.org", "/"): (200, {"content-encoding": "gzip"}, bomba)})
        with pytest.raises(D.LimiteExcedido, match="descomprimido") as exc:
            cliente(rede).obter("https://exemplo.org/")
        assert exc.value.tipo == "descompressao"

    def test_gzip_legitimo(self):
        rede = Rede({("exemplo.org", "/"): (200, {"content-encoding": "gzip"}, gzip.compress(RSS_OK))})
        resp, _ = cliente(rede).obter("https://exemplo.org/")
        assert resp.corpo == RSS_OK

    def test_xml_entidade_externa(self):
        xml = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&x;</title></item></channel></rss>'
        with pytest.raises(D.XmlInseguro):
            D.inspecionar_feed(xml, D.Limites())

    def test_xml_expansao_de_entidades(self):
        xml = (b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
               b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><rss><channel><item><title>&c;</title></item></channel></rss>')
        with pytest.raises(D.XmlInseguro):
            D.inspecionar_feed(xml, D.Limites())

    def test_xml_profundidade(self):
        xml = b"<rss>" + b"<a>" * 100 + b"</a>" * 100 + b"</rss>"
        with pytest.raises(D.XmlInseguro, match="profundidade"):
            D.inspecionar_feed(xml, D.Limites())

    def test_redacao(self):
        r = D.redigir_url("https://usuario:SEGREDO@exemplo.org/x?token=ABC&api_key=K&pagina=2")
        assert "SEGREDO" not in r and "usuario" not in r and "ABC" not in r and "=K" not in r
        assert "pagina=2" in r and "***@exemplo.org" in r

    def test_redirecionamento_nao_e_seguido(self):
        rede = Rede({
            ("exemplo.org", "/robots.txt"): (404, {}, b""),
            ("exemplo.org", "/"): (302, {"location": "http://malicioso.example/x?token=T", "content-type": "text/html"}, b""),
        })
        cfg = _cfg_minima(["exemplo.org"], [("mais_floresta", "https://exemplo.org/", "pagina_html")])
        rel, _ = rodar(cfg, rede)
        ep = rel["resultados"][0]["endpoints"][0]
        assert ep["classe"] == "redirecionamento"
        assert ep["redirecionamento"]["host_autorizado"] is False
        assert ep["redirecionamento"]["acao"] == "registrado_nao_seguido"
        assert ep["redirecionamento"]["destino"]["inerte"] is True
        assert "T" not in ep["redirecionamento"]["destino"]["texto"].split("token=")[1]
        assert [p[1] for p in rede.pedidos] == ["/robots.txt", "/"]  # destino nunca acessado

    def test_resposta_sempre_fechada(self):
        rede = Rede({("exemplo.org", "/"): (200, {}, b"abc")})
        cliente(rede).obter("https://exemplo.org/")
        assert rede.respostas_abertas and all(r.fechada for r in rede.respostas_abertas)


# ============================================================ Grupo C
class TestGrupoCClassificacao:
    @pytest.mark.parametrize("status,classe", [
        (200, "sucesso_http"), (301, "redirecionamento"), (302, "redirecionamento"),
        (401, "autenticacao_requerida"), (403, "bloqueio_acesso"), (404, "endpoint_nao_encontrado"),
        (429, "rate_limit"), (500, "erro_servidor"), (503, "erro_servidor"),
    ])
    def test_status(self, status, classe):
        assert D.classificar_status(status).value == classe

    def test_503_com_retry_after(self):
        assert D.classificar_status(503, {"retry-after": "10"}) is D.Classe.SERVICO_INDISPONIVEL

    def test_403_nao_e_paywall(self):
        assert D.classificar_status(403) is D.Classe.BLOQUEIO_ACESSO
        assert "paywall" not in D.Classe.BLOQUEIO_ACESSO.value

    @pytest.mark.parametrize("exc,classe", [
        (TimeoutError("t"), "timeout"),
        (socket.timeout("t"), "timeout"),
        (D.TimeoutDNS("t"), "timeout"),
        (socket.gaierror("dns"), "erro_dns"),
        (ssl.SSLError("tls"), "erro_tls"),
        (ConnectionRefusedError(), "erro_conexao"),
        (D.LimiteExcedido("resposta", "x"), "limite_resposta_excedido"),
        (D.LimiteExcedido("descompressao", "x"), "limite_descompressao_excedido"),
        (D.ConteudoComprimidoInvalido("x"), "conteudo_comprimido_invalido"),
        (D.CodificacaoNaoSuportada("x"), "codificacao_nao_suportada"),
        (http.client.IncompleteRead(b"x", 10), "resposta_truncada"),
        (http.client.BadStatusLine("x"), "resposta_invalida"),
        (D.ErroSeguranca("x"), "bloqueio_seguranca"),
        (RuntimeError("x"), "falha_infraestrutura"),
    ])
    def test_excecoes(self, exc, classe):
        assert D.classificar_excecao(exc).value == classe

    def test_limite_excedido_tipo_invalido(self):
        with pytest.raises(ValueError):
            D.LimiteExcedido("outro", "x")

    def test_429_interrompe_host_e_registra_retry_after(self):
        rede = Rede({("exemplo.org", "/"): (429, {"retry-after": "120"}, b"")})
        c = cliente(rede)
        resp, _ = c.obter("https://exemplo.org/")
        assert resp.status == 429 and c.retry_after["exemplo.org"]["tipo"] == "segundos"
        assert c.retry_after["exemplo.org"]["segundos"] == 120
        assert c.pode_consultar("exemplo.org") == "rate_limit_recebido_nesta_execucao"
        with pytest.raises(D.ErroSeguranca):
            c.obter("https://exemplo.org/")
        assert len(rede.conexoes) == 1

    def test_limite_por_host_e_intervalo(self):
        rede = Rede(padrao=(200, {"content-type": "text/html"}, b"<html></html>"))
        rel = Relogio()
        c = cliente(rede, relogio=rel)
        for _ in range(6):
            c.obter("https://exemplo.org/")
        assert c.pode_consultar("exemplo.org") == "limite_de_requisicoes_por_host"
        with pytest.raises(D.ErroSeguranca):
            c.obter("https://exemplo.org/")
        assert len(rede.conexoes) == 6
        assert len(rel.pausas) == 5 and all(abs(p - 2.0) < 1e-9 for p in rel.pausas)

    def test_sem_retry_automatico(self):
        rede = Rede({("exemplo.org", "/"): (500, {}, b"")})
        c = cliente(rede)
        c.obter("https://exemplo.org/")
        assert len(rede.conexoes) == 1

    def test_user_agent_e_sem_cookies_enviados(self):
        rede = Rede(padrao=(200, {}, b""))
        cliente(rede).obter("https://exemplo.org/")
        cab = rede.pedidos[0][2]
        assert cab["User-Agent"] == "agente-teste/1.0"
        assert not any(k.lower() in ("cookie", "authorization") for k in cab)


# ============================================================ Grupo D
class TestGrupoDFormatos:
    def test_rss_valido(self):
        f = D.inspecionar_feed(RSS_OK, D.Limites())
        assert f["formato"] == "rss2.0" and f["total_itens"] == 2
        i0 = f["itens_inspecionados"][0]
        assert i0["tem_titulo"] and i0["tem_link"] and i0["tem_identificador"] and i0["tem_autor"] and i0["tem_descricao"] and i0["tem_categorias"]
        assert i0["data_publicacao"]["formato"] == "rfc2822" and i0["data_publicacao"]["tem_fuso"] is True
        i1 = f["itens_inspecionados"][1]
        assert i1["data_publicacao"]["tem_fuso"] is False  # -0000 = fuso desconhecido
        assert not i1["tem_autor"] and not i1["tem_identificador"]

    def test_atom_valido_distingue_publicacao_e_atualizacao(self):
        f = D.inspecionar_feed(ATOM_OK, D.Limites())
        assert f["formato"] == "atom1.0" and f["total_itens"] == 1
        it = f["itens_inspecionados"][0]
        assert it["tem_link"] and it["tem_autor"] and it["tem_descricao"]
        assert it["data_publicacao"]["valor"]["texto"] == "2026-11-26T10:00:00-03:00"
        assert it["data_atualizacao"]["valor"]["texto"] == "2026-11-27T09:00:00Z"
        assert it["data_publicacao"]["formato"] == "iso8601_com_offset"

    def test_feed_vazio(self):
        f = D.inspecionar_feed(b"<rss version='2.0'><channel><title>x</title></channel></rss>", D.Limites())
        assert f["total_itens"] == 0 and f["itens_inspecionados"] == []

    def test_max_cinco_itens(self):
        itens = b"".join(b"<item><title>t</title></item>" for _ in range(9))
        f = D.inspecionar_feed(b"<rss><channel>" + itens + b"</channel></rss>", D.Limites())
        assert f["total_itens"] == 9 and len(f["itens_inspecionados"]) == 5

    def test_xml_invalido(self):
        with pytest.raises(D.XmlInvalido):
            D.inspecionar_feed(b"<rss><channel><item></channel>", D.Limites())

    def test_metadados_ausentes(self):
        f = D.inspecionar_feed(b"<rss><channel><item><title>t</title></item></channel></rss>", D.Limites())
        it = f["itens_inspecionados"][0]
        assert it["data_publicacao"]["formato"] == "ausente" and it["data_publicacao"]["valor"] is None
        assert not it["tem_link"]

    def test_xml_nao_feed(self):
        f = D.inspecionar_feed(b"<html><body/></html>", D.Limites())
        assert f["formato"] == "xml_nao_feed" and D._validade_feed(f) == "formato_inesperado"

    @pytest.mark.parametrize("texto,formato,horario,fuso", [
        ("Thu, 26 Nov 2026 19:08:00 -0300", "rfc2822", True, True),
        ("Thu, 26 Nov 2026 19:08:00 GMT", "rfc2822", True, True),
        ("26 Nov 2026 19:08:00", "rfc2822", True, False),
        ("Thu, 26 Nov 2026 19:08:00 -0000", "rfc2822", True, False),
        ("2026-11-26T19:08:00-03:00", "iso8601_com_offset", True, True),
        ("2026-11-26T22:08:00Z", "iso8601_com_offset", True, True),
        ("2026-11-26T19:08:00", "iso8601_sem_offset", True, False),
        ("2026-11-26", "data_sem_horario", False, False),
        ("26 de novembro de 2026", "texto_localizado", False, False),
        ("ontem", "desconhecido", False, False),
        (None, "ausente", False, False),
    ])
    def test_classificar_data(self, texto, formato, horario, fuso):
        r = D.classificar_data(texto)
        assert (r["formato"], r["tem_horario"], r["tem_fuso"]) == (formato, horario, fuso)

    @pytest.mark.parametrize("corpo,ct,esperado", [
        (RSS_OK, "application/rss+xml", "xml"),
        (b"<!DOCTYPE html><html></html>", "text/html", "html"),
        (b'{"a":1}', "application/json", "json"),
        (b"User-agent: *", "text/plain", "texto"),
    ], ids=["rss_xml", "html", "json", "texto_plano"])
    def test_detectar_formato(self, corpo, ct, esperado):
        assert D.detectar_formato(corpo, ct) == esperado

    def test_html_em_endpoint_rss(self):
        ep, _, _ = ep_unico(b"<!DOCTYPE html><html><body>x</body></html>", "text/html")
        assert ep["classe"] == "formato_inesperado"
        assert ep["dimensoes"]["validade_estrutural"] == "formato_inesperado"
        assert ep["dimensoes"]["utilidade_jornalistica"] == "desconhecida"

    def test_json_inesperado(self):
        ep, _, _ = ep_unico(b'{"erro": "x"}', "application/json")
        assert ep["classe"] == "formato_inesperado"

    def test_captcha_simulado(self):
        html = b"<html><head><title>Just a moment...</title></head><body><div class='cf-challenge'></div></body></html>"
        ep, _, _ = ep_unico(html, "text/html", tipo="pagina_html")
        assert ep["inspecao"]["indicio_captcha"] is True
        assert ep["dimensoes"]["acessibilidade"] == "captcha_identificado"
        assert ep["dimensoes"]["utilidade_jornalistica"] == "desconhecida"
        ep, _, _ = ep_unico(html, "text/html", tipo="rss")
        assert ep["inspecao"]["indicio_captcha"] is True
        assert ep["dimensoes"]["acessibilidade"] == "captcha_identificado"

    def test_feed_vazio_nao_e_util(self):
        ep, _, _ = ep_unico(b"<rss><channel></channel></rss>", "application/rss+xml")
        assert ep["inspecao"]["total_itens"] == 0
        assert ep["dimensoes"]["validade_estrutural"] == "rss_valido_vazio"
        assert ep["dimensoes"]["utilidade_jornalistica"] != "observada"

    def test_feed_com_itens_estruturalmente_valido(self):
        ep, _, _ = ep_unico(RSS_OK, "application/rss+xml")
        assert ep["classe"] == "sucesso_http"
        assert ep["dimensoes"]["validade_estrutural"] == "rss_valido_com_itens"
        assert ep["dimensoes"]["acessibilidade"] == "acessivel"

    def test_html_rel_alternate_jsonld_e_js(self):
        html = b"""<html><head><link rel="alternate" type="application/rss+xml" href="/feed/">
        <link rel="alternate" type="application/atom+xml" href="https://outro.example/atom">
        <link rel="canonical" href="https://exemplo.org/noticias">
        <script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","datePublished":"2026-11-26T10:00:00-03:00","dateModified":"2026-11-26"}]}</script>
        <script></script><script></script></head><body><noscript>Ative o JavaScript</noscript>
        <a href="/termos">Termos de uso</a></body></html>"""
        ep, _, rede = ep_unico(html, "text/html", tipo="pagina_html")
        h = ep["inspecao"]
        assert [a["url"]["texto"] for a in h["alternates_rss_atom"]] == ["https://exemplo.org/feed/", "https://outro.example/atom"]
        assert [a["host_autorizado"] for a in h["alternates_rss_atom"]] == [True, False]
        assert all(a["acao"] == "registrado_como_candidato_nao_seguido" and a["url"]["inerte"] for a in h["alternates_rss_atom"])
        assert h["jsonld_date_published"][0]["formato"] == "iso8601_com_offset"
        assert h["jsonld_date_modified"][0]["formato"] == "data_sem_horario"
        assert h["canonical"]["texto"] == "https://exemplo.org/noticias"
        assert "noscript_pede_javascript" in h["indicios_dependencia_js"]
        assert [x["texto"] for x in h["links_termos"]] == ["https://exemplo.org/termos"]
        assert [p[1] for p in rede.pedidos] == ["/robots.txt", "/f"]  # links nao seguidos


# ============================================================ Grupo E
class TestGrupoERelatorios:
    def _relatorio_misto(self):
        rede = Rede({
            ("a.org", "/robots.txt"): (200, {"content-type": "text/plain"}, b"User-agent: *\nDisallow: /privado\n"),
            ("a.org", "/feed"): (200, {"content-type": "application/rss+xml", "set-cookie": "sessao=COOKIE_SECRETO"}, RSS_OK),
            ("a.org", "/privado"): (200, {}, b"nunca"),
            ("b.org", "/robots.txt"): (404, {}, b""),
        })
        rede.erro_por_host["c.org"] = socket.gaierror("dns")
        cfg = _cfg_minima(
            ["a.org", "b.org", "c.org"],
            [("mais_floresta", "https://a.org/feed", "rss"), ("mais_floresta", "https://a.org/privado", "pagina_html"),
             ("malinovski", "https://b.org/nada", "rss"), ("imaflora", "https://c.org/x", "pagina_html")],
            {"florestal": ("mais_floresta", "malinovski", "imaflora", "embrapa_florestas")},
        )
        d = D.Diagnostico(cfg, cliente(rede, hosts=cfg.hosts_autorizados), agora_fixo)
        return d.executar("florestal", "exec-1", "org/repo", "a" * 40), rede

    def test_relatorio_valido_e_contagens(self, tmp_path):
        rel, rede = self._relatorio_misto()
        D.validar_relatorio(rel)
        assert rel["execucao"]["estado"] == "completo"
        c = rel["contagens"]
        assert c["fontes_previstas"] == 4
        assert c["fontes_consultadas"] + c["fontes_nao_consultadas"] == 4
        assert c["endpoints_candidatos"] == 4 and c["feeds_validos_com_itens"] == 1
        assert c["endpoints_autorizacao_confirmada"] == 0 and c["fontes_operacionalmente_habilitadas"] == 0
        res = {r["source_id"]: r for r in rel["resultados"]}
        assert res["embrapa_florestas"]["motivo"] == "sem_endpoint_candidato" and not res["embrapa_florestas"]["consultada"]
        assert res["mais_floresta"]["endpoints"][1]["classe"] == "bloqueado_por_robots"
        assert res["malinovski"]["endpoints"][0]["classe"] == "endpoint_nao_encontrado"
        assert res["imaflora"]["endpoints"][0]["classe"] == "nao_consultado"  # robots falhou -> conteudo nao acessado
        assert ("a.org", "/privado") not in [(h, p) for h, p, _ in rede.pedidos]
        pj, pm = D.gravar_relatorios(rel, tmp_path / "saida")
        assert json.loads(pj.read_text(encoding="utf-8"))["schema_version"] == "2.0"
        md = pm.read_text(encoding="utf-8")
        assert "| 4 |" in md and "mais\\_floresta" in md and "bloqueado\\_por\\_robots" in md

    def test_registro_de_sha_ambiente_e_horarios(self):
        rel, _ = self._relatorio_misto()
        assert rel["commit_sha"] == "a" * 40 and rel["repository"] == "org/repo" and rel["execution_id"] == "exec-1"
        assert rel["started_at"] == {"utc": "2026-11-30T12:00:00+00:00", "america_sao_paulo": "2026-11-30T09:00:00-03:00"}
        assert set(rel["ambiente"]) == {"github_actions", "runner_os", "python"}

    def test_sem_conteudo_integral_nem_dados_sensiveis(self):
        rel, _ = self._relatorio_misto()
        texto = json.dumps(rel, ensure_ascii=False) + D.gerar_markdown(rel)
        for proibido in ("TITULO_SIGILOSO", "TEXTO_INTEGRAL_DA_NOTICIA", "COOKIE_SECRETO", "<rss", "<item", "Disallow"):
            assert proibido not in texto

    def test_falha_total_de_conectividade(self):
        rede = Rede()
        cfg = _cfg_minima(["a.org"], [("mais_floresta", "https://a.org/", "pagina_html")])
        c = cliente(rede, hosts=cfg.hosts_autorizados, resolver=lambda h, t: (_ for _ in ()).throw(socket.gaierror("x")))
        rel = D.Diagnostico(cfg, c, agora_fixo).executar("florestal", "t", "r", "s")
        assert any("Falha total de conectividade" in e for e in rel["erros"])
        assert rel["robots"]["a.org"]["classe"] == "erro_dns" and rel["robots"]["a.org"]["etapa_falha"] == "dns"
        assert rel["resultados"][0]["endpoints"][0]["classe"] == "nao_consultado"
        assert rel["contagens"]["tentativas_de_requisicao"] == 1 and rel["contagens"]["requisicoes_realizadas"] == 1

    def test_validacao_rejeita_inconsistencias(self):
        rel, _ = self._relatorio_misto()
        ruim = json.loads(json.dumps(rel))
        ruim["contagens"]["endpoints_candidatos"] += 1
        with pytest.raises(D.ErroDiagnostico, match="inconsistente"):
            D.validar_relatorio(ruim)
        ruim = json.loads(json.dumps(rel))
        ruim["resultados"][0]["endpoints"][0]["corpo"] = "x"
        with pytest.raises(D.ErroDiagnostico, match="proibido"):
            D.validar_relatorio(ruim)
        ruim = json.loads(json.dumps(rel))
        ruim["erros"].append("x" * 3000)
        with pytest.raises(D.ErroDiagnostico, match="texto longo"):
            D.validar_relatorio(ruim)


# ============================================================ Grupo F
class TestGrupoFWorkflow:
    @pytest.fixture(scope="class")
    def wf(self):
        return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    @pytest.fixture(scope="class")
    def texto(self):
        return "\n".join(l.split(" #")[0] for l in WORKFLOW.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#"))

    def test_somente_manual(self, wf):
        gatilhos = wf.get("on", wf.get(True))
        assert set(gatilhos) == {"workflow_dispatch"}

    def test_input_somente_grupos_predefinidos(self, wf):
        inputs = wf.get("on", wf.get(True))["workflow_dispatch"]["inputs"]
        assert set(inputs) == {"grupo"}
        g = inputs["grupo"]
        assert g["type"] == "choice" and g["default"] == "florestal"
        assert tuple(g["options"]) == D.GRUPOS_VALIDOS

    def test_permissoes_somente_leitura(self, wf):
        assert wf["permissions"] == {"contents": "read"}
        assert all("permissions" not in j for j in wf["jobs"].values())

    def test_timeout_concorrencia_runner(self, wf):
        assert wf["concurrency"]["group"] == "diagnostico-fontes" and wf["concurrency"]["cancel-in-progress"] is False
        (job,) = wf["jobs"].values()
        assert job["timeout-minutes"] == 15 and job["runs-on"] == "ubuntu-24.04"
        assert "continue-on-error" not in job and all("continue-on-error" not in p for p in job["steps"])

    def test_actions_fixadas_por_sha(self):
        usos = re.findall(r"uses:\s*(\S+)\s*#\s*(v\d+\.\d+\.\d+)", WORKFLOW.read_text(encoding="utf-8"))
        assert {u for u, _ in usos} == {
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0",
            "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9",
        }
        assert len(re.findall(r"uses:", WORKFLOW.read_text(encoding="utf-8"))) == len(usos)

    def test_checkout_sem_credenciais_e_artefato(self, wf):
        (job,) = wf["jobs"].values()
        for p in job["steps"]:
            if str(p.get("uses", "")).startswith("actions/checkout@"):
                assert p["with"]["persist-credentials"] is False
            if str(p.get("uses", "")).startswith("actions/upload-artifact@"):
                assert p["with"]["retention-days"] == 7 and p["with"]["if-no-files-found"] == "error"

    def test_sem_secrets_publicacao_commits_ou_downloads(self, texto, wf):
        assert not re.search(r"\bsecrets\.|GITHUB_TOKEN|git\s+(push|commit)|gh-pages|deploy-pages|upload-pages-artifact|\bcurl\b|\bwget\b|schedule|pull_request", texto)
        for job in wf["jobs"].values():
            for p in job["steps"]:
                assert "${{" not in p.get("run", ""), "input interpolado em shell"

    def test_instalacao_por_hashes(self, wf):
        (job,) = wf["jobs"].values()
        linhas = [l for p in job["steps"] for l in p.get("run", "").splitlines() if "pip install" in l]
        assert linhas and all(("--require-hashes" in l) or ("--no-deps" in l and "-e ." in l) for l in linhas)


# ============================================================ Grupo G
class TestGrupoGOrcamento:
    def test_orcamento_padrao_dez_minutos_mais_reserva(self):
        rel = Relogio()
        o = D.Orcamento.criar(D.Limites(), rel.agora)
        assert o.prazo_requisicoes - rel.t == pytest.approx(600.0)  # 10 min de diagnostico
        assert o.prazo_final - o.prazo_requisicoes == pytest.approx(60.0)  # 1 min para relatorios
        assert o.detalhes["decorrido_no_job_ao_iniciar_s"] is None

    def test_orcamento_desconta_preparacao_do_job(self):
        rel = Relogio()
        o = D.Orcamento.criar(D.Limites(), rel.agora, agora_epoch=EPOCH_FIXO, inicio_job_epoch=EPOCH_FIXO - 200)
        assert o.prazo_final - rel.t == pytest.approx(580.0)  # 780 - 200
        assert o.restante_requisicoes() == pytest.approx(520.0)
        assert o.detalhes["decorrido_no_job_ao_iniciar_s"] == 200.0

    def test_preparacao_longa_esgota_orcamento(self):
        rel = Relogio()
        o = D.Orcamento.criar(D.Limites(), rel.agora, agora_epoch=EPOCH_FIXO, inicio_job_epoch=EPOCH_FIXO - 800)
        with pytest.raises(D.OrcamentoEsgotado):
            o.exigir(3.0, "x")

    def test_config_real_respeita_marco_do_job(self):
        lim = cfg_real().limites
        assert lim.orcamento_total_s - lim.reserva_relatorios_s == 600.0
        assert lim.marco_final_job_s + 120 <= 15 * 60  # 2 min para upload e margem

    @pytest.mark.parametrize("campo,valor", [("orcamento_total_s", 700), ("marco_final_job_s", 900),
                                             ("reserva_relatorios_s", 10), ("reserva_relatorios_s", 700),
                                             ("tempo_minimo_requisicao_s", 25), ("timeout_total_requisicao_s", 30)])
    def test_limites_de_orcamento_validados(self, campo, valor):
        with pytest.raises(D.ErroDiagnostico):
            D.Limites(**{campo: valor})

    def test_prazo_por_requisicao_e_minimo_entre_20s_e_restante(self):
        rel = Relogio()
        rede = Rede(padrao=(200, {}, b""))
        o = D.Orcamento(rel.t + 7.0, rel.t + 67.0, rel.agora)
        cliente(rede, relogio=rel, orcamento=o).obter("https://exemplo.org/")
        inicio, prazo = rede.prazos[0]
        assert prazo - inicio == pytest.approx(7.0)
        rede2 = Rede(padrao=(200, {}, b""))
        cliente(rede2, relogio=rel).obter("https://exemplo.org/")
        assert rede2.prazos[0][1] - rede2.prazos[0][0] == pytest.approx(20.0)

    def test_sem_tempo_minimo_nao_inicia_requisicao(self):
        rel = Relogio()
        rede = Rede(padrao=(200, {}, b""))
        o = D.Orcamento(rel.t + 2.0, rel.t + 62.0, rel.agora)
        with pytest.raises(D.OrcamentoEsgotado):
            cliente(rede, relogio=rel, orcamento=o).obter("https://exemplo.org/")
        assert rede.conexoes == []

    def test_pausa_que_excede_orcamento_nao_e_feita(self):
        rel = Relogio()
        rede = Rede(padrao=(200, {}, b""))
        o = D.Orcamento(rel.t + 4.0, rel.t + 64.0, rel.agora)
        c = cliente(rede, relogio=rel, orcamento=o)
        c.obter("https://exemplo.org/")
        with pytest.raises(D.OrcamentoEsgotado, match="intervalo"):
            c.obter("https://exemplo.org/")  # precisaria de 2 s de pausa + 3 s minimos
        assert rel.pausas == [] and len(rede.conexoes) == 1

    def test_diagnostico_encerra_parcial_sem_iniciar_apos_prazo(self):
        rel = Relogio()
        rede = Rede({("a.org", "/robots.txt"): (404, {}, b"")}, padrao=(200, {"content-type": "text/html"}, b"<html></html>"),
                    relogio=rel, custo_s=9.0)
        eps = [("mais_floresta", f"https://a.org/p{i}", "pagina_html") for i in range(5)]
        cfg = _cfg_minima(["a.org"], eps)
        o = D.Orcamento(rel.t + 30.0, rel.t + 90.0, rel.agora)
        relat, c = rodar(cfg, rede, relogio=rel, orcamento=o)
        D.validar_relatorio(relat)
        assert relat["execucao"]["estado"] == "parcial_orcamento_esgotado"
        assert "orcamento" in relat["execucao"]["motivo_encerramento"]["texto"]
        classes = [e["classe"] for e in relat["resultados"][0]["endpoints"]]
        motivos = [e.get("motivo") for e in relat["resultados"][0]["endpoints"]]
        assert classes.count("nao_consultado") >= 1 and "orcamento_esgotado" in motivos
        for inicio, _prazo in rede.prazos:  # nenhuma requisicao iniciada sem o tempo minimo
            assert inicio + 3.0 <= o.prazo_requisicoes + 1e-9
        assert relat["contagens"]["tentativas_de_requisicao"] == len(rede.conexoes)

    def test_inicio_job_epoch_de_ambiente(self, monkeypatch):
        monkeypatch.setenv("DIAG_INICIO_JOB_EPOCH", str(int(EPOCH_FIXO) - 60))
        assert D._inicio_job_epoch(EPOCH_FIXO) == EPOCH_FIXO - 60
        for ruim in ("abc", "1", str(int(EPOCH_FIXO) + 3600), str(int(EPOCH_FIXO) - 200000), "$(id)"):
            monkeypatch.setenv("DIAG_INICIO_JOB_EPOCH", ruim)
            assert D._inicio_job_epoch(EPOCH_FIXO) is None


# ============================================================ Grupo H
def _servidor(sock, partes, intervalo, parar):
    try:
        for parte in partes:
            if parar.is_set():
                return
            sock.sendall(parte)
            time.sleep(intervalo)
    except OSError:
        pass


class TestGrupoHPrazoEfetivo:
    def test_dns_lento_e_encerrado_sem_orfaos(self, monkeypatch):
        procs = []
        real = subprocess.Popen

        def popen(*a, **k):
            p = real(*a, **k)
            procs.append(p)
            return p

        monkeypatch.setattr(D.subprocess, "Popen", popen)
        inicio = time.monotonic()
        with pytest.raises(D.TimeoutDNS):
            D.resolver_com_prazo("exemplo.org", 0.5, codigo="import time\ntime.sleep(60)\n")
        assert time.monotonic() - inicio < 5
        assert len(procs) == 1 and procs[0].returncode is not None  # processo encerrado e coletado
        if sys.platform.startswith("linux"):
            assert not Path(f"/proc/{procs[0].pid}").exists() or "Z" not in Path(f"/proc/{procs[0].pid}/stat").read_text().split()[2]

    def test_dns_auxiliar_sucesso_falha_e_saida_invalida(self):
        assert D.resolver_com_prazo("exemplo.org", 10, codigo='import json\nprint(json.dumps(["93.184.216.34"]))\n') == [IP_PUBLICO]
        with pytest.raises(socket.gaierror):
            D.resolver_com_prazo("exemplo.org", 10, codigo="raise SystemExit(1)\n")
        with pytest.raises(socket.gaierror):
            D.resolver_com_prazo("exemplo.org", 10, codigo="print('nao json')\n")
        with pytest.raises(socket.gaierror):
            D.resolver_com_prazo("exemplo.org", 10, codigo="print('[1, 2]')\n")

    def test_dns_recusa_host_invalido_e_prazo_zero_sem_processo(self, monkeypatch):
        monkeypatch.setattr(D.subprocess, "Popen", lambda *a, **k: pytest.fail("processo nao deveria ser criado"))
        with pytest.raises(D.ErroSeguranca):
            D.resolver_com_prazo("exemplo.org; rm -rf /", 5)
        with pytest.raises(D.TimeoutDNS):
            D.resolver_com_prazo("exemplo.org", 0)

    def test_cliente_passa_tempo_restante_ao_dns(self):
        rel = Relogio()
        recebidos = []
        rede = Rede(padrao=(200, {}, b""))
        o = D.Orcamento(rel.t + 12.0, rel.t + 72.0, rel.agora)
        cliente(rede, relogio=rel, orcamento=o, resolver=lambda h, t: recebidos.append(t) or [IP_PUBLICO]).obter("https://exemplo.org/")
        assert recebidos == [pytest.approx(12.0)]

    def test_corpo_lento_respeita_prazo_absoluto(self):
        a, b = socket.socketpair()
        parar = threading.Event()
        partes = [b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n"] + [b"x"] * 1000
        t = threading.Thread(target=_servidor, args=(b, partes, 0.02, parar), daemon=True)
        t.start()
        inicio = time.monotonic()
        prazo = inicio + 0.6
        w = D._SocketComPrazo(a, prazo, time.monotonic, 10.0)
        try:
            resp = http.client.HTTPResponse(w)
            resp.begin()
            with pytest.raises(TimeoutError):
                D.ler_limitado(resp.read, 10**6, prazo, time.monotonic)
            assert time.monotonic() - inicio < 3.0  # sem o prazo absoluto levaria ~20 s
        finally:
            parar.set()
            w.close()
            b.close()
            t.join(5)

    def test_cabecalhos_lentos_respeitam_prazo_absoluto(self):
        a, b = socket.socketpair()
        parar = threading.Event()
        partes = [bytes([c]) for c in b"HTTP/1.1 200 OK\r\nX-Lento: " + b"a" * 2000]
        t = threading.Thread(target=_servidor, args=(b, partes, 0.01, parar), daemon=True)
        t.start()
        inicio = time.monotonic()
        w = D._SocketComPrazo(a, inicio + 0.5, time.monotonic, 10.0)
        try:
            with pytest.raises(TimeoutError):
                http.client.HTTPResponse(w).begin()
            assert time.monotonic() - inicio < 3.0
        finally:
            parar.set()
            w.close()
            b.close()
            t.join(5)

    def test_socket_com_prazo_vencido_nao_opera(self):
        a, b = socket.socketpair()
        try:
            w = D._SocketComPrazo(a, time.monotonic() - 1, time.monotonic, 10.0)
            with pytest.raises(TimeoutError):
                w.sendall(b"x")
            with pytest.raises(TimeoutError):
                w.recv(1)
            w.settimeout(None)  # ignorado: o prazo e interno
            with pytest.raises(ValueError):
                w.makefile("wb")
        finally:
            a.close()
            b.close()

    def test_conexao_e_tls_limitados_pelo_restante(self, monkeypatch):
        capt = {}

        class Sock:
            def getpeername(self):
                return (IP_PUBLICO, 443)

            def settimeout(self, t):
                capt["handshake"] = t

            def close(self):
                capt["fechado"] = True

        class Ctx:
            def wrap_socket(self, sock, server_hostname, do_handshake_on_connect=True):
                class T:
                    def do_handshake(self):
                        raise socket.timeout("handshake lento")
                return T()

        monkeypatch.setattr(D.socket, "create_connection", lambda e, timeout: capt.setdefault("conexao", timeout) and Sock())
        rel = Relogio()
        with pytest.raises(socket.timeout):
            D._ConexaoFixada("exemplo.org", IP_PUBLICO, D.Limites(), Ctx(), rel.t + 3.0, rel.agora).connect()
        assert capt["conexao"] == pytest.approx(3.0) and capt["handshake"] == pytest.approx(3.0)
        assert capt["fechado"] is True
        monkeypatch.setattr(D.socket, "create_connection", lambda e, timeout: pytest.fail("nao deveria conectar"))
        with pytest.raises(TimeoutError):
            D._ConexaoFixada("exemplo.org", IP_PUBLICO, D.Limites(), Ctx(), rel.t - 1.0, rel.agora).connect()

    @pytest.mark.parametrize("onde,etapa", [("request", "envio"), ("getresponse", "cabecalhos"), ("read", "corpo")])
    def test_etapa_da_falha_registrada(self, onde, etapa):
        rede = Rede({("exemplo.org", "/robots.txt"): (404, {}, b"")})
        if onde == "request":
            rede.erro_por_host["exemplo.org"] = TimeoutError("lento")
            rede.respostas[("exemplo.org", "/robots.txt")] = (404, {}, b"")
        elif onde == "getresponse":
            rede.respostas[("exemplo.org", "/f")] = TimeoutError("lento")
        else:
            rede.respostas[("exemplo.org", "/f")] = (200, {}, TimeoutError("lento"))
        c = cliente(rede)
        if onde == "request":
            with pytest.raises(TimeoutError):
                c.obter("https://exemplo.org/f")
            assert c.ultima_etapa == etapa
            return
        cfg = _cfg_minima(["exemplo.org"], [("mais_floresta", "https://exemplo.org/f", "pagina_html")])
        rel, _ = rodar(cfg, rede)
        ep = rel["resultados"][0]["endpoints"][0]
        assert ep["classe"] == "timeout" and ep["etapa_falha"] == etapa
        assert ep["dimensoes"]["acessibilidade"] == "timeout"


# ============================================================ Grupo I
class TestGrupoIPersistencia:
    def _cfg3(self):
        return _cfg_minima(["a.org"], [("mais_floresta", f"https://a.org/p{i}", "pagina_html") for i in range(3)])

    def _rede(self):
        return Rede({("a.org", "/robots.txt"): (404, {}, b"")}, padrao=(200, {"content-type": "text/html"}, b"<html></html>"))

    def test_checkpoints_incrementais_atomicos(self, tmp_path):
        estados = []
        pers = D.Persistencia(tmp_path)

        def persistir(rel):
            pers(rel)
            estados.append((rel["execucao"]["sequencia_checkpoint"], rel["execucao"]["estado"]))
            D.validar_diretorio_relatorio(tmp_path)  # cada checkpoint em disco e valido

        relat = D.Diagnostico(self._cfg3(), cliente(self._rede(), hosts=("a.org",)), agora_fixo, persistir).executar("florestal", "t", "r", "s")
        assert estados == [(1, "em_andamento"), (2, "em_andamento"), (3, "em_andamento"), (4, "em_andamento"), (5, "completo")]
        assert relat["execucao"]["estado"] == "completo"
        assert not list(tmp_path.glob(".tmp-*"))
        rel_disco, regenerado = D.validar_diretorio_relatorio(tmp_path)
        assert rel_disco["execucao"]["sequencia_checkpoint"] == 5 and regenerado is False

    def test_falha_de_replace_preserva_ultimo_checkpoint(self, tmp_path, monkeypatch):
        real = os.replace
        chamadas = {"n": 0}

        def replace(a, b):
            chamadas["n"] += 1
            if chamadas["n"] == 5:  # JSON do 3o checkpoint
                raise OSError(28, "sem espaco")
            return real(a, b)

        monkeypatch.setattr(D.os, "replace", replace)
        d = D.Diagnostico(self._cfg3(), cliente(self._rede(), hosts=("a.org",)), agora_fixo, D.Persistencia(tmp_path))
        with pytest.raises(D.ErroPersistencia):
            d.executar("florestal", "t", "r", "s")
        monkeypatch.setattr(D.os, "replace", real)
        rel, regenerado = D.validar_diretorio_relatorio(tmp_path)
        assert rel["execucao"]["sequencia_checkpoint"] == 2 and rel["execucao"]["estado"] == "em_andamento"
        assert regenerado is False and not list(tmp_path.glob(".tmp-*"))

    def test_falha_entre_json_e_md_e_reconciliada(self, tmp_path, monkeypatch):
        real = os.replace
        chamadas = {"n": 0}

        def replace(a, b):
            chamadas["n"] += 1
            if chamadas["n"] == 4:  # Markdown do 2o checkpoint
                raise OSError(5, "erro de E/S")
            return real(a, b)

        monkeypatch.setattr(D.os, "replace", replace)
        d = D.Diagnostico(self._cfg3(), cliente(self._rede(), hosts=("a.org",)), agora_fixo, D.Persistencia(tmp_path))
        with pytest.raises(D.ErroPersistencia):
            d.executar("florestal", "t", "r", "s")
        monkeypatch.setattr(D.os, "replace", real)
        rel, regenerado = D.validar_diretorio_relatorio(tmp_path)
        assert regenerado is True and rel["execucao"]["sequencia_checkpoint"] == 2
        assert (tmp_path / "diagnostico_fontes.md").read_text(encoding="utf-8") == D.gerar_markdown(rel)

    def test_interrupcao_preserva_parcial(self):
        rede = self._rede()
        rede.respostas[("a.org", "/p1")] = D.Interrompido("SIGTERM")
        relat, _ = rodar(self._cfg3(), rede)
        D.validar_relatorio(relat)
        eps = relat["resultados"][0]["endpoints"]
        assert relat["execucao"]["estado"] == "parcial_interrompido"
        assert eps[0]["classe"] == "sucesso_http"
        assert [e.get("motivo") for e in eps[1:]] == ["interrompido", "interrompido"]

    def test_falha_de_infraestrutura_preserva_parcial(self, monkeypatch):
        chamadas = {"n": 0}
        real = D.inspecionar_html

        def falha(*a, **k):
            chamadas["n"] += 1
            if chamadas["n"] == 2:
                raise RuntimeError("bug simulado")
            return real(*a, **k)

        monkeypatch.setattr(D, "inspecionar_html", falha)
        relat, _ = rodar(self._cfg3(), self._rede())
        D.validar_relatorio(relat)
        assert relat["execucao"]["estado"] == "parcial_falha_infraestrutura"
        assert [e.get("motivo") for e in relat["resultados"][0]["endpoints"]][1:] == [
            "nao_consultado_apos_falha_de_infraestrutura"] * 2
        assert any("RuntimeError" in e for e in relat["erros"])

    def test_relatorio_validado_em_cada_estado(self):
        rel, _ = rodar(self._cfg3(), self._rede())
        ruim = json.loads(json.dumps(rel))
        ruim["finished_at"] = None
        with pytest.raises(D.ErroDiagnostico, match="finished_at"):
            D.validar_relatorio(ruim)
        ruim = json.loads(json.dumps(rel))
        ruim["resultados"][0]["endpoints"][0]["motivo"] = "pendente"
        with pytest.raises(D.ErroDiagnostico, match="pendente"):
            D.validar_relatorio(ruim)
        ruim = json.loads(json.dumps(rel))
        ruim["execucao"]["estado"] = "concluido_com_sucesso"
        with pytest.raises(D.ErroDiagnostico, match="estado"):
            D.validar_relatorio(ruim)

    def test_validar_diretorio_rejeita_ausente_ou_corrompido(self, tmp_path):
        with pytest.raises(D.ErroDiagnostico):
            D.validar_diretorio_relatorio(tmp_path)
        (tmp_path / "diagnostico_fontes.json").write_text("{corrompido", encoding="utf-8")
        with pytest.raises(D.ErroDiagnostico):
            D.validar_diretorio_relatorio(tmp_path)
        assert D.main(["--validar-relatorio", str(tmp_path)]) == 2

    def test_cli_falha_configuracao_grava_relatorio(self, tmp_path):
        cfg = tmp_path / "cfg.yaml"
        cfg.write_text("versao: 1\n", encoding="utf-8")
        saida = tmp_path / "saida"
        assert D.main(["--grupo", "florestal", "--config", str(cfg), "--saida", str(saida)]) == 2
        rel, _ = D.validar_diretorio_relatorio(saida)
        assert rel["execucao"]["estado"] == "falha_configuracao" and rel["contagens"]["requisicoes_realizadas"] == 0

    def test_cli_ponta_a_ponta_sem_rede(self, tmp_path, monkeypatch, capsys):
        original = D.ClienteSeguro

        def fabrica(hosts, limites, ua, orcamento=None):
            return original(hosts, limites, ua, orcamento=orcamento,
                            resolver=lambda h, t: (_ for _ in ()).throw(socket.gaierror("offline")),
                            abrir_conexao=lambda *a: pytest.fail("sem conexoes"), dormir=lambda s: None)

        monkeypatch.setattr(D, "ClienteSeguro", fabrica)
        monkeypatch.setenv("DIAG_INICIO_JOB_EPOCH", str(int(time.time())))
        saida = tmp_path / "saida"
        import signal as _signal
        antes = _signal.getsignal(_signal.SIGTERM)
        assert D.main(["--grupo", "florestal", "--saida", str(saida)]) == 0
        assert _signal.getsignal(_signal.SIGTERM) is antes  # handler restaurado
        assert D.main(["--validar-relatorio", str(saida)]) == 0
        rel, _ = D.validar_diretorio_relatorio(saida)
        assert rel["execucao"]["estado"] == "completo"
        assert rel["execucao"]["orcamento"]["decorrido_no_job_ao_iniciar_s"] is not None
        assert rel["contagens"]["endpoints_autorizacao_confirmada"] == 0
        saida_txt = capsys.readouterr()
        for linha in (saida_txt.out + saida_txt.err).splitlines():
            assert linha.startswith("diagnostico: ") and "::" not in linha


# ============================================================ Grupo J
class TestGrupoJSanitizacao:
    @pytest.mark.parametrize("bruto,esperado", [
        ("a\x1b[31mvermelho\x1b[0m", "avermelho"),
        ("a‮b⁦c⁩d​e﻿", "abcde"),
        ("linha1\nlinha2\r\nlinha3 fim", "linha1 linha2 linha3 fim"),
        ("x\x00y\x07z\x7f", "xyz"),
        ("  muitos    espacos\t\t", "muitos espacos"),
        ("\x1b]8;;https://evil\x07link\x1b]8;;\x07", "link"),
    ])
    def test_sanitizar_remove_controle_ansi_bidi(self, bruto, esperado):
        assert D.sanitizar_texto(bruto, 100) == (esperado, False)

    def test_truncamento_deterministico_com_indicador(self):
        assert D.sanitizar_texto("a" * 50, 10) == ("a" * 10, True)
        assert D.sanitizar_texto(None, 10) == (None, False)
        assert D.campo_externo("b" * 200, D.LIM_CURTO) == {"texto": "b" * 128, "truncado": True}
        u = D.url_externa("https://exemplo.org/" + "c" * 2000)
        assert len(u["texto"]) == D.LIM_URL and u["truncado"] and u["inerte"]

    def test_href_de_10_kib_nao_aborta_relatorio(self, tmp_path):
        href = "/" + "h" * 10240
        html = f'<html><head><link rel="alternate" type="application/rss+xml" href="{href}"><link rel="canonical" href="{href}"></head><body><a href="{href}">Termos de uso</a></body></html>'.encode()
        ep, rel, _ = ep_unico(html, "text/html", tipo="pagina_html")
        alt = ep["inspecao"]["alternates_rss_atom"][0]["url"]
        assert len(alt["texto"]) == D.LIM_URL and alt["truncado"] is True
        assert ep["inspecao"]["canonical"]["truncado"] and ep["inspecao"]["links_termos"][0]["truncado"]
        D.gravar_relatorios(rel, tmp_path)
        D.validar_diretorio_relatorio(tmp_path)

    def test_cabecalhos_longos_truncados(self):
        ep, rel, _ = ep_unico(b"<html></html>", "text/html; " + "x" * 5000, tipo="pagina_html")
        assert len(ep["content_type"]["texto"]) == D.LIM_CURTO and ep["content_type"]["truncado"]

    def test_location_longa_truncada(self):
        rede = Rede({
            ("exemplo.org", "/robots.txt"): (404, {}, b""),
            ("exemplo.org", "/"): (301, {"location": "https://exemplo.org/" + "z" * 10000}, b""),
        })
        cfg = _cfg_minima(["exemplo.org"], [("mais_floresta", "https://exemplo.org/", "pagina_html")])
        rel, _ = rodar(cfg, rede)
        D.validar_relatorio(rel)
        dest = rel["resultados"][0]["endpoints"][0]["redirecionamento"]["destino"]
        assert len(dest["texto"]) == D.LIM_URL and dest["truncado"]

    def test_datas_longas_e_retry_after_longo(self):
        longa = "Thu, 26 Nov 2026 19:08:00 -0300" + " lixo" * 500
        xml = f"<rss><channel><item><title>t</title><pubDate>{longa}</pubDate></item></channel></rss>".encode()
        it = D.inspecionar_feed(xml, D.Limites())["itens_inspecionados"][0]
        assert it["data_publicacao"]["formato"] == "desconhecido"
        assert len(it["data_publicacao"]["valor"]["texto"]) <= D.LIM_DATA and it["data_publicacao"]["valor"]["truncado"]
        ra = D.interpretar_retry_after("x" * 5000, EPOCH_FIXO)
        assert ra["tipo"] == "invalido" and len(ra["valor"]["texto"]) == D.LIM_DATA

    def test_url_externa_e_redigida_antes_de_persistir(self):
        html = b'<html><head><link rel="alternate" type="application/rss+xml" href="https://u:SENHA@exemplo.org/f?token=SEGREDO"></head></html>'
        ep, rel, _ = ep_unico(html, "text/html", tipo="pagina_html")
        texto = json.dumps(rel) + D.gerar_markdown(rel)
        assert "SEGREDO" not in texto and "SENHA" not in texto

    def test_valor_interno_separado_da_representacao(self):
        # host_autorizado e decidido sobre o valor interno completo, mesmo quando a
        # representacao persistida e truncada.
        href = "https://exemplo.org/" + "q" * 3000
        h = D.inspecionar_html(f'<link rel="alternate" type="application/rss+xml" href="{href}">'.encode(),
                               "https://exemplo.org/", ["exemplo.org"])
        alt = h["alternates_rss_atom"][0]
        assert alt["host_autorizado"] is True and alt["url"]["truncado"] is True


# ============================================================ Grupo K
class TestGrupoKInjecao:
    MALICIOSO = "x)](javascript:alert(1)) | col | <script>alert(1)</script> ![img](https://evil.example/i.png) `code` **b** <!-- c --> &amp; @dono #1"

    def test_markdown_inerte_com_valores_maliciosos(self):
        rede = Rede({
            ("exemplo.org", "/robots.txt"): (404, {}, b""),
            ("exemplo.org", "/"): (302, {"location": "https://exemplo.org/" + self.MALICIOSO, "content-type": self.MALICIOSO}, b""),
            ("exemplo.org", "/f"): (200, {"content-type": self.MALICIOSO + "\n::error::injetado"}, b"<html></html>"),
        })
        cfg = _cfg_minima(["exemplo.org"], [("mais_floresta", "https://exemplo.org/", "pagina_html"),
                                            ("mais_floresta", "https://exemplo.org/f", "pagina_html")])
        rel, _ = rodar(cfg, rede)
        D.validar_relatorio(rel)
        md = D.gerar_markdown(rel)
        assert "<script" not in md and "<!--" not in md
        assert "](" not in md.replace("\\](", "").replace("\\]\\(", "")
        assert "://" not in md  # nenhuma URL auto-linkavel
        assert "javascript:" not in md
        assert "![" not in md.replace("!\\[", "")
        assert "@dono" not in md and "\n::" not in md
        linhas_tabela = [l for l in md.splitlines() if l.startswith("| mais\\_floresta")]
        assert linhas_tabela and all(celulas_md(l) == 12 for l in linhas_tabela)

    @pytest.mark.parametrize("valor", ["::error::x", "a\n::set-output name=x::y", "::add-mask::segredo", "%0A::warning::x",
                                       "\x1b[2J limpa", "a\r::stop-commands::tok"])
    def test_logs_sem_comandos_de_workflow(self, valor):
        linha = D.linha_log(valor)
        assert linha.startswith("diagnostico: ") and "\n" not in linha and "\r" not in linha
        assert "::" not in linha and "\x1b" not in linha

    def test_md_texto_e_md_url(self):
        assert D.md_texto("a|b") == "a\\|b"
        assert D.md_texto("<b>&") == "&lt;b&gt;&amp;"
        assert D.md_texto("https://x") == "https\\[\\:\\]//x"  # renderiza "https[:]//x"
        assert D.md_texto("www.x") == "www\\[\\.\\]x"
        u = D.md_url({"texto": "https://a.b/c@d", "truncado": True})
        assert "://" not in u and "a.b" not in u and "c@d" not in u
        assert "\\[\\.\\]" in u and "\\[\\@\\]" in u and u.endswith("(truncado)")
        assert D.md_texto(None) == "—"

    def test_json_sem_controles(self):
        rede = Rede({
            ("exemplo.org", "/robots.txt"): (404, {}, b""),
            ("exemplo.org", "/f"): (200, {"content-type": "text/html\x1b[31m‮\x00"}, b"<html></html>"),
        })
        cfg = _cfg_minima(["exemplo.org"], [("mais_floresta", "https://exemplo.org/f", "pagina_html")])
        rel, _ = rodar(cfg, rede)
        texto = json.dumps(rel, ensure_ascii=False)
        assert "\x1b" not in texto and "‮" not in texto and "\\u0000" not in texto


# ============================================================ Grupo L
class TestGrupoLClassificacao:
    def test_alice_repositorio_tecnico_nunca_util(self):
        ep, rel, _ = ep_unico(RSS_DATAS_OK, "application/rss+xml", natureza="repositorio_cientifico")
        d = ep["dimensoes"]
        assert d["validade_estrutural"] == "rss_valido_com_itens" and d["acessibilidade"] == "acessivel"
        assert d["utilidade_jornalistica"] == "inadequada"
        assert rel["contagens"]["endpoints_utilidade_jornalistica_observada"] == 0
        assert rel["contagens"]["feeds_validos_com_itens"] == 1  # contagens separadas

    def test_feed_jornalistico_observado_com_datas(self):
        ep, rel, _ = ep_unico(RSS_DATAS_OK, "application/rss+xml")
        d = ep["dimensoes"]
        assert d["utilidade_jornalistica"] == "observada"
        assert d["qualidade_temporal"]["adequada"] is True and d["qualidade_temporal"]["itens_avaliados"] == 2
        assert rel["contagens"]["endpoints_metadados_temporais_adequados"] == 1

    def test_feed_sem_datas_apenas_provavel(self):
        xml = b"<rss><channel><item><title>a</title><link>https://exemplo.org/a</link></item></channel></rss>"
        ep, _, _ = ep_unico(xml, "application/rss+xml")
        assert ep["dimensoes"]["utilidade_jornalistica"] == "provavel"
        q = ep["dimensoes"]["qualidade_temporal"]
        assert q["com_data_publicacao"] == 0 and q["data_publicacao_ausente_ou_invalida"] == 1 and q["adequada"] is False

    @pytest.mark.parametrize("natureza,esperado", [("pagina_noticias", "provavel"), ("pagina_institucional", "desconhecida"),
                                                   ("endpoint_descoberta", "desconhecida"), ("documentacao_tecnica", "inadequada")])
    def test_utilidade_por_natureza_de_pagina(self, natureza, esperado):
        ep, _, _ = ep_unico(b"<html><body>x</body></html>", "text/html", tipo="pagina_html", natureza=natureza)
        assert ep["dimensoes"]["validade_estrutural"] == "html_valido"
        assert ep["dimensoes"]["utilidade_jornalistica"] == esperado

    def test_inacessivel_nunca_util(self):
        ep, _, _ = ep_unico(b"", "text/html", status=403)
        assert ep["dimensoes"]["acessibilidade"] == "acesso_restrito"
        assert ep["dimensoes"]["utilidade_jornalistica"] == "desconhecida"
        assert ep["dimensoes"]["validade_estrutural"] == "nao_inspecionado"

    def test_qualidade_temporal_denominadores(self):
        f = D.inspecionar_feed(b"""<rss><channel>
            <item><pubDate>Thu, 26 Nov 2026 19:08:00 -0300</pubDate></item>
            <item><pubDate>2026-11-26</pubDate></item>
            <item><title>sem data</title></item></channel></rss>""", D.Limites())
        q = D.qualidade_temporal(f["itens_inspecionados"])
        assert q == {"itens_avaliados": 3, "com_data_publicacao": 2, "com_horario": 1, "com_fuso_explicito": 1,
                     "com_data_atualizacao": 0, "data_publicacao_ausente_ou_invalida": 1,
                     "temporalmente_interpretaveis": 1, "adequada": False}
        assert D.qualidade_temporal([])["adequada"] is None

    def test_autorizacao_e_habilitacao_fixas(self):
        ep, rel, _ = ep_unico(RSS_DATAS_OK, "application/rss+xml")
        assert ep["dimensoes"]["autorizacao"] == "pendente_avaliacao_humana"
        assert ep["dimensoes"]["habilitacao"] == "nao_habilitada"
        for campo, valor in (("autorizacao", "autorizada"), ("habilitacao", "habilitada")):
            ruim = json.loads(json.dumps(rel))
            ruim["resultados"][0]["endpoints"][0]["dimensoes"][campo] = valor
            with pytest.raises(D.ErroDiagnostico):
                D.validar_relatorio(ruim)
        ruim = json.loads(json.dumps(rel))
        ruim["resultados"][0]["endpoints"][0]["dimensoes"]["natureza_cadastrada"] = "repositorio_cientifico"
        with pytest.raises(D.ErroDiagnostico, match="natureza tecnica"):
            D.validar_relatorio(ruim)

    def test_schema_versionado_e_contagens_separadas(self):
        _, rel, _ = ep_unico(RSS_DATAS_OK, "application/rss+xml")
        assert rel["schema_version"] == "2.0"
        assert set(rel["contagens"]) == D._CHAVES_CONTAGENS and len(D._CHAVES_CONTAGENS) == 15
        ruim = json.loads(json.dumps(rel))
        ruim["schema_version"] = "1.0"
        with pytest.raises(D.ErroDiagnostico, match="schema"):
            D.validar_relatorio(ruim)

    @pytest.mark.parametrize("alteracao,trecho", [
        (lambda d: d.update(versao=1), "versao"),
        (lambda d: d["endpoints"][0].update(natureza="inventada"), "natureza"),
        (lambda d: d["endpoints"][0].pop("natureza"), "campos esperados"),
        (lambda d: d["endpoints"][0].update(natureza="feed_jornalistico"), "incompativel"),  # endpoint 0 e pagina_html
        (lambda d: d["endpoints"][1].update(natureza="pagina_noticias"), "incompativel"),  # endpoint 1 e rss
    ])
    def test_config_natureza_validada(self, tmp_path, alteracao, trecho):
        d = dados_base()
        alteracao(d)
        with pytest.raises(D.ErroDiagnostico, match=trecho):
            cfg_de(d, tmp_path)


# ============================================================ Grupo M
class TestGrupoMCompressaoCrawlRetry:
    def test_descomprimir_formatos_validos(self):
        dados = RSS_OK * 3
        assert D.descomprimir(gzip.compress(dados), "gzip", 10**6) == dados
        assert D.descomprimir(zlib.compress(dados), "deflate", 10**6) == dados
        bruto = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        assert D.descomprimir(bruto.compress(dados) + bruto.flush(), "deflate", 10**6) == dados
        assert D.descomprimir(gzip.compress(b"um-") + gzip.compress(b"dois"), "gzip", 10**6) == b"um-dois"
        assert D.descomprimir(dados, None, 10**6) == dados and D.descomprimir(dados, "identity", 10**6) == dados

    @pytest.mark.parametrize("corpo,cod,erro,trecho", [
        (b"\x1f\x8b\x08\x00corrompido" * 3, "gzip", "ConteudoComprimidoInvalido", "invalido"),
        (gzip.compress(b"x" * 5000)[:-12], "gzip", "ConteudoComprimidoInvalido", "truncado"),
        (b"nao e deflate", "deflate", "ConteudoComprimidoInvalido", "invalido"),
        (b"abc", "br", "CodificacaoNaoSuportada", "nao suportado"),
        (b"abc", "x-desconhecida", "CodificacaoNaoSuportada", "nao suportado"),
        (gzip.compress(b"\0" * (3 * 1024 * 1024)), "gzip", "LimiteExcedido", "excede"),
        (zlib.compress(b"\0" * (3 * 1024 * 1024)), "deflate", "LimiteExcedido", "excede"),
        (gzip.compress(b"a" * 100) + gzip.compress(b"\0" * (3 * 1024 * 1024)), "gzip", "LimiteExcedido", "excede"),
    ], ids=["gzip_corrompido", "gzip_truncado", "deflate_invalido", "codificacao_br", "codificacao_desconhecida",
            "bomba_gzip_3mib", "bomba_deflate_3mib", "gzip_multimembro_com_bomba"])
    def test_descomprimir_erros_distintos(self, corpo, cod, erro, trecho):
        with pytest.raises(getattr(D, erro), match=trecho):
            D.descomprimir(corpo, cod, 2 * 1024 * 1024)

    @pytest.mark.parametrize("cab,corpo,classe", [
        ({"content-encoding": "gzip"}, gzip.compress(b"\0" * (20 * 1024 * 1024)), "limite_descompressao_excedido"),
        ({}, b"x" * (2 * 1024 * 1024 + 1), "limite_resposta_excedido"),
        ({"content-encoding": "gzip"}, b"\x1f\x8bnao gzip", "conteudo_comprimido_invalido"),
        ({"content-encoding": "br"}, b"abc", "codificacao_nao_suportada"),
        ({}, http.client.IncompleteRead(b"parc", 100), "resposta_truncada"),
    ], ids=["bomba_gzip_20mib", "corpo_acima_do_limite_2mib", "gzip_invalido", "codificacao_br", "resposta_truncada"])
    def test_classes_de_compressao_no_relatorio(self, cab, corpo, classe):
        ep, _, _ = ep_unico(corpo, "text/html", tipo="pagina_html", extra_cab=cab)
        assert ep["classe"] == classe
        assert ep["dimensoes"]["acessibilidade"] in ("limite_excedido", "resposta_invalida")
        assert ep["etapa_falha"] in ("corpo", "descompressao", "cabecalhos")

    def _crawl(self, robots, n=2):
        rel_ = Relogio()
        rede = Rede({("a.org", "/robots.txt"): (200, {"content-type": "text/plain"}, robots)},
                    padrao=(200, {"content-type": "text/html"}, b"<html></html>"), relogio=rel_)
        cfg = _cfg_minima(["a.org"], [("mais_floresta", f"https://a.org/p{i}", "pagina_html") for i in range(n)])
        o = D.Orcamento(rel_.t + 600.0, rel_.t + 660.0, rel_.agora)
        relat, c = rodar(cfg, rede, relogio=rel_, orcamento=o)
        D.validar_relatorio(relat)
        return relat, rede, rel_

    def test_crawl_delay_maior_que_intervalo_e_respeitado(self):
        relat, rede, rel_ = self._crawl(b"User-agent: *\nCrawl-delay: 5\n")
        assert relat["robots"]["a.org"]["crawl_delay"]["aplicado_s"] == 5.0
        assert rel_.pausas == [5.0, 5.0]

    def test_crawl_delay_menor_usa_intervalo_minimo(self):
        relat, _, rel_ = self._crawl(b"User-agent: *\nCrawl-delay: 1\n")
        assert relat["robots"]["a.org"]["crawl_delay"]["aplicado_s"] == 2.0
        assert rel_.pausas == [2.0, 2.0]

    def test_crawl_delay_acima_do_orcamento_interrompe_host(self):
        relat, rede, rel_ = self._crawl(b"User-agent: *\nCrawl-delay: 100000\n")
        eps = relat["resultados"][0]["endpoints"]
        assert [e["motivo"] for e in eps] == ["crawl_delay_excede_orcamento"] * 2
        assert [p[1] for p in rede.pedidos] == ["/robots.txt"] and rel_.pausas == []

    def test_crawl_delay_invalido_e_ignorado_e_registrado(self):
        relat, _, rel_ = self._crawl(b"User-agent: *\nCrawl-delay: abc\n")
        cd = relat["robots"]["a.org"]["crawl_delay"]
        assert cd["declaracao_invalida_ignorada"] is True and cd["aplicado_s"] is None
        assert rel_.pausas == [2.0, 2.0]

    @pytest.mark.parametrize("valor,tipo,segundos", [
        ("120", "segundos", 120),
        (email.utils.formatdate(EPOCH_FIXO + 300, usegmt=True), "data_http", 300),
        ("amanha cedo", "invalido", None),
        ("-5", "invalido", None),
        (None, "ausente", None),
    ])
    def test_retry_after_tipos(self, valor, tipo, segundos):
        r = D.interpretar_retry_after(valor, EPOCH_FIXO)
        assert r["tipo"] == tipo and r["segundos"] == segundos

    def test_503_com_retry_after_bloqueia_host_sem_retry(self):
        rede = Rede({("a.org", "/robots.txt"): (404, {}, b""),
                     ("a.org", "/p0"): (503, {"retry-after": "30"}, b"")},
                    padrao=(200, {"content-type": "text/html"}, b"<html></html>"))
        cfg = _cfg_minima(["a.org"], [("mais_floresta", f"https://a.org/p{i}", "pagina_html") for i in range(2)])
        relat, c = rodar(cfg, rede)
        eps = relat["resultados"][0]["endpoints"]
        assert eps[0]["classe"] == "servico_indisponivel" and eps[0]["retry_after"]["tipo"] == "segundos"
        assert eps[1]["motivo"] == "servico_indisponivel_com_retry_after"
        assert [p[1] for p in rede.pedidos] == ["/robots.txt", "/p0"]  # sem retry

    def test_503_sem_retry_after_nao_bloqueia(self):
        rede = Rede({("a.org", "/robots.txt"): (404, {}, b""), ("a.org", "/p0"): (503, {}, b"")},
                    padrao=(200, {"content-type": "text/html"}, b"<html></html>"))
        cfg = _cfg_minima(["a.org"], [("mais_floresta", f"https://a.org/p{i}", "pagina_html") for i in range(2)])
        relat, _ = rodar(cfg, rede)
        eps = relat["resultados"][0]["endpoints"]
        assert eps[0]["classe"] == "erro_servidor" and eps[0]["retry_after"]["tipo"] == "ausente"
        assert eps[1]["classe"] == "sucesso_http"
        assert [p[1] for p in rede.pedidos] == ["/robots.txt", "/p0", "/p1"]

    def test_429_com_data_http(self):
        rede = Rede({("a.org", "/robots.txt"): (404, {}, b""),
                     ("a.org", "/p0"): (429, {"retry-after": email.utils.formatdate(EPOCH_FIXO + 60, usegmt=True)}, b"")})
        cfg = _cfg_minima(["a.org"], [("mais_floresta", f"https://a.org/p{i}", "pagina_html") for i in range(2)])
        relat, _ = rodar(cfg, rede)
        eps = relat["resultados"][0]["endpoints"]
        assert eps[0]["retry_after"]["tipo"] == "data_http" and eps[0]["retry_after"]["segundos"] == 60
        assert eps[1]["motivo"] == "rate_limit_recebido_nesta_execucao"


# ============================================================ Grupo N
class TestGrupoNWorkflowRobustez:
    @pytest.fixture(scope="class")
    def passos(self):
        wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        (job,) = wf["jobs"].values()
        return job["steps"]

    def _passo(self, passos, trecho):
        (p,) = [p for p in passos if trecho in p.get("name", "")]
        return p

    def test_marco_de_inicio_e_primeiro_passo(self, passos):
        assert "DIAG_INICIO_JOB_EPOCH=$(date +%s)" in passos[0]["run"] and '"$GITHUB_ENV"' in passos[0]["run"]

    def test_diagnostico_tem_timeout_proprio(self, passos):
        p = self._passo(passos, "Executar diagnóstico")
        assert p["timeout-minutes"] == 12
        assert "GITHUB_STEP_SUMMARY" not in p["run"]  # resumo so apos validacao

    def test_validacao_sempre_executa_antes_do_upload(self, passos):
        nomes = [p.get("name", "") for p in passos]
        iv = next(i for i, n in enumerate(nomes) if "Validar relatórios" in n)
        iu = next(i for i, p in enumerate(passos) if str(p.get("uses", "")).startswith("actions/upload-artifact@"))
        idg = next(i for i, n in enumerate(nomes) if "Executar diagnóstico" in n)
        assert idg < iv < iu
        v = passos[iv]
        assert v["id"] == "validar" and v["if"] == "always()" and "--validar-relatorio" in v["run"]
        assert v["run"].index("--validar-relatorio") < v["run"].index("GITHUB_STEP_SUMMARY")

    def test_upload_somente_de_artefatos_validados(self, passos):
        u = next(p for p in passos if str(p.get("uses", "")).startswith("actions/upload-artifact@"))
        assert u["if"] == "always() && steps.validar.outcome == 'success'"
        assert u["timeout-minutes"] == 2 and u["with"]["retention-days"] == 7

    def test_soma_dos_tempos_cabe_no_job(self, passos):
        lim = cfg_real().limites
        diag = self._passo(passos, "Executar diagnóstico")["timeout-minutes"]
        assert lim.orcamento_total_s <= diag * 60 <= 15 * 60
        assert lim.marco_final_job_s / 60 + 2 <= 15

    def test_diagnostico_nunca_roda_no_ci(self):
        ci = (RAIZ / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        assert "--grupo" not in ci and "diagnostico_fontes.yml" not in ci


# ============================================================ Grupo O
class TestGrupoODTD:
    @pytest.mark.parametrize("xml", [
        b'<?xml version="1.0"?><!DOCTYPE rss><rss version="2.0"><channel><item><title>t</title></item></channel></rss>',
        b'<!DOCTYPE rss [<!ELEMENT rss ANY>]><rss version="2.0"><channel/></rss>',
        b'<!DOCTYPE rss SYSTEM "https://evil.example/x.dtd"><rss version="2.0"><channel/></rss>',
        b'<!DOCTYPE rss PUBLIC "-//X//DTD X//EN" "https://evil.example/x.dtd"><rss/>',
    ])
    def test_dtd_sem_entidades_rejeitado(self, xml):
        with pytest.raises(D.XmlInseguro, match="DTD"):
            D.inspecionar_feed(xml, D.Limites())

    def test_dtd_no_relatorio(self):
        xml = b'<?xml version="1.0"?><!DOCTYPE rss><rss version="2.0"><channel><item><title>t</title></item></channel></rss>'
        ep, _, rede = ep_unico(xml, "application/rss+xml")
        assert ep["dimensoes"]["validade_estrutural"] == "xml_recusado_seguranca"
        assert ep["classe"] == "resposta_invalida" and ep["dimensoes"]["utilidade_jornalistica"] == "desconhecida"
        assert [p[1] for p in rede.pedidos] == ["/robots.txt", "/f"]  # DTD externo nunca buscado

    def test_entidade_rejeitada_mesmo_sem_handler_de_dtd(self, monkeypatch):
        # Camadas independentes: com o handler de DTD neutralizado, a
        # declaracao de entidade continua recusada.
        original = D.expat.ParserCreate

        class Proxy:
            def __init__(self, p):
                object.__setattr__(self, "_p", p)

            def __setattr__(self, nome, valor):
                if nome == "StartDoctypeDeclHandler":
                    return
                setattr(self._p, nome, valor)

            def __getattr__(self, nome):
                return getattr(self._p, nome)

        monkeypatch.setattr(D.expat, "ParserCreate", lambda *a, **k: Proxy(original(*a, **k)))
        with pytest.raises(D.XmlInseguro, match="entidade"):
            D.inspecionar_feed(b'<!DOCTYPE r [<!ENTITY a "x">]><rss>&a;</rss>', D.Limites())
        assert D.inspecionar_feed(b"<rss><channel/></rss>", D.Limites())["formato"] == "rss2.0"


# ============================================================ complementos (itens explicitos do pedido)
class TestGrupoGOrcamentoCenarios:
    def _cfg(self):
        return _cfg_minima(["a.org", "b.org"], [("mais_floresta", "https://a.org/p0", "pagina_html"),
                                                ("mais_floresta", "https://a.org/p1", "pagina_html"),
                                                ("malinovski", "https://b.org/p0", "pagina_html")],
                           {"florestal": ("mais_floresta", "malinovski")})

    def _rede(self, rel, custo):
        return Rede({("a.org", "/robots.txt"): (404, {}, b""), ("b.org", "/robots.txt"): (404, {}, b"")},
                    padrao=(200, {"content-type": "text/html"}, b"<html></html>"), relogio=rel, custo_s=custo)

    @pytest.mark.parametrize("orcamento_s,custo,estado,consultados", [
        (600.0, 1.0, "completo", 3),                    # execucao completa dentro do orcamento
        (1.0, 1.0, "parcial_orcamento_esgotado", 0),    # esgotado antes da primeira requisicao
        # linha do tempo simulada: robots a.org [0-1], pausa 1, p0 [2-3], pausa 1, p1 [4-5],
        # robots b.org exigiria 3 s a partir de 5.
        (7.5, 1.0, "parcial_orcamento_esgotado", 2),    # esgotado entre fontes (a.org concluida)
        (6.0, 1.0, "parcial_orcamento_esgotado", 1),    # esgotado durante uma fonte (p1 de a.org)
    ])
    def test_cenarios_de_orcamento(self, orcamento_s, custo, estado, consultados):
        rel = Relogio()
        o = D.Orcamento(rel.t + orcamento_s, rel.t + orcamento_s + 60.0, rel.agora)
        relat, _ = rodar(self._cfg(), self._rede(rel, custo), relogio=rel, orcamento=o)
        D.validar_relatorio(relat)
        eps = [e for r in relat["resultados"] for e in r["endpoints"]]
        assert relat["execucao"]["estado"] == estado
        assert sum(1 for e in eps if e["classe"] == "sucesso_http") == consultados
        restantes = [e for e in eps if e["classe"] == "nao_consultado"]
        assert all(e["motivo"] == "orcamento_esgotado" for e in restantes)
        assert all(e["dimensoes"]["acessibilidade"] == "nao_consultado" for e in restantes)  # nao "indisponivel"
        assert relat["contagens"]["endpoints_nao_consultados"] == len(restantes)


class TestGrupoHEncerramento:
    def test_sigterm_durante_requisicao_encerra_com_parcial(self, tmp_path, monkeypatch):
        import signal as _signal
        original = D.ClienteSeguro

        def abrir(host, ip, limites, prazo, relogio):
            class C:
                def connect(self):
                    _signal.raise_signal(_signal.SIGTERM)  # sinal chega no meio da requisicao

                def close(self):
                    pass
            return C()

        def fabrica(hosts, limites, ua, orcamento=None):
            return original(hosts, limites, ua, orcamento=orcamento, resolver=resolver_publico,
                            abrir_conexao=abrir, dormir=lambda s: None)

        monkeypatch.setattr(D, "ClienteSeguro", fabrica)
        antes = _signal.getsignal(_signal.SIGTERM)
        threads = threading.active_count()
        assert D.main(["--grupo", "florestal", "--saida", str(tmp_path)]) == 1
        assert _signal.getsignal(_signal.SIGTERM) is antes
        assert threading.active_count() == threads  # nenhuma thread remanescente
        rel, _ = D.validar_diretorio_relatorio(tmp_path)
        assert rel["execucao"]["estado"] == "parcial_interrompido"
        assert rel["finished_at"] is not None

    def test_timeout_dns_nao_deixa_threads(self):
        threads = threading.active_count()
        with pytest.raises(D.TimeoutDNS):
            D.resolver_com_prazo("exemplo.org", 0.3, codigo="import time\nwhile True: time.sleep(1)\n")
        assert threading.active_count() == threads


class TestGrupoLComplementos:
    def test_atom_vazio(self):
        ep, _, _ = ep_unico(b'<feed xmlns="http://www.w3.org/2005/Atom"><title>x</title></feed>', "application/atom+xml", tipo="atom")
        assert ep["dimensoes"]["validade_estrutural"] == "atom_valido_vazio"
        assert ep["dimensoes"]["qualidade_temporal"]["itens_avaliados"] == 0
        assert ep["dimensoes"]["qualidade_temporal"]["adequada"] is None  # sem percentual sem itens

    def test_atom_com_itens(self):
        ep, _, _ = ep_unico(ATOM_OK, "application/atom+xml", tipo="atom")
        assert ep["dimensoes"]["validade_estrutural"] == "atom_valido_com_itens"
        assert ep["dimensoes"]["utilidade_jornalistica"] == "observada"

    def test_datas_sem_horario_sem_fuso_e_so_atualizacao(self):
        xml = b"""<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title>a</title><link href="https://exemplo.org/a"/><published>2026-11-26</published></entry>
          <entry><title>b</title><link href="https://exemplo.org/b"/><published>2026-11-26T10:00:00</published></entry>
          <entry><title>c</title><link href="https://exemplo.org/c"/><updated>2026-11-26T10:00:00Z</updated></entry>
        </feed>"""
        q = D.qualidade_temporal(D.inspecionar_feed(xml, D.Limites())["itens_inspecionados"])
        assert q["itens_avaliados"] == 3 and q["com_data_publicacao"] == 2
        assert q["com_horario"] == 1 and q["com_fuso_explicito"] == 0
        assert q["com_data_atualizacao"] == 1 and q["data_publicacao_ausente_ou_invalida"] == 1
        assert q["temporalmente_interpretaveis"] == 0 and q["adequada"] is False

    def test_natureza_desconhecida_nao_e_observada(self):
        ep, _, _ = ep_unico(RSS_DATAS_OK, "application/rss+xml", tipo="feed_desconhecido", natureza="natureza_desconhecida")
        assert ep["dimensoes"]["validade_estrutural"] == "rss_valido_com_itens"
        assert ep["dimensoes"]["utilidade_jornalistica"] == "desconhecida"

    def test_pagina_de_autenticacao(self):
        html = b'<html><body><form><input type="password" name="p"></form></body></html>'
        ep, _, _ = ep_unico(html, "text/html", tipo="pagina_html")
        assert ep["dimensoes"]["acessibilidade"] == "autenticacao_requerida"
        assert ep["dimensoes"]["utilidade_jornalistica"] == "desconhecida"

    def test_401_e_www_authenticate(self):
        ep, _, _ = ep_unico(b"", "text/html", tipo="pagina_html", status=401)
        assert ep["classe"] == "autenticacao_requerida" and ep["dimensoes"]["acessibilidade"] == "autenticacao_requerida"


class TestGrupoNFalhasNaoMascaradas:
    def test_falha_de_seguranca_retorna_2(self, tmp_path, monkeypatch):
        def explode(self, *a, **k):
            raise D.ErroSeguranca("destino recusado")

        monkeypatch.setattr(D.Diagnostico, "executar", explode)
        assert D.main(["--grupo", "florestal", "--saida", str(tmp_path)]) == 2

    def test_falha_de_persistencia_retorna_1(self, tmp_path, monkeypatch):
        def explode(self, *a, **k):
            raise D.ErroPersistencia("disco cheio")

        monkeypatch.setattr(D.Diagnostico, "executar", explode)
        assert D.main(["--grupo", "florestal", "--saida", str(tmp_path)]) == 1
