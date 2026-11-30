"""Testes OFFLINE do diagnostico de fontes (Fase 1B.1A).

Nenhum teste acessa a rede: resolucao DNS, conexoes, relogio e pausas sao
simulados. Grupos: A (configuracao), B (seguranca), C (classificacao HTTP),
D (formatos), E (relatorios), F (workflow).
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import re
import socket
import ssl
import sys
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

    def getheaders(self):
        return self._cab

    def read(self, n):
        bloco = self._corpo[self._pos:self._pos + n]
        self._pos += len(bloco)
        return bloco


class Rede:
    """Servidor falso: respostas por (host, caminho); registra conexoes."""

    def __init__(self, respostas=None, padrao=(404, {}, b"")):
        self.respostas = respostas or {}
        self.padrao = padrao
        self.conexoes: list[tuple[str, str]] = []
        self.pedidos: list[tuple[str, str, dict]] = []
        self.erro_por_host: dict[str, BaseException] = {}

    def abrir(self, host, ip, limites):
        self.conexoes.append((host, ip))
        rede = self

        class Conexao:
            def request(self, metodo, caminho, headers):
                if host in rede.erro_por_host:
                    raise rede.erro_por_host[host]
                rede.pedidos.append((host, caminho, headers))
                self._r = rede.respostas.get((host, caminho), rede.padrao)

            def getresponse(self):
                st, cab, corpo = self._r
                return RespFalsa(st, cab, corpo)

            def close(self):
                pass

        return Conexao()


def cliente(rede: Rede, hosts=("exemplo.org",), resolver=None, limites=None, relogio=None):
    r = relogio or Relogio()
    return D.ClienteSeguro(
        hosts, limites or D.Limites(), "agente-teste/1.0",
        resolver=resolver or (lambda h: [IP_PUBLICO]), abrir_conexao=rede.abrir,
        relogio=r.agora, dormir=r.dormir,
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


RSS_OK = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>Canal</title>
<item><title>TITULO_SIGILOSO</title><link>https://exemplo.org/a</link><guid>a1</guid>
<pubDate>Thu, 26 Nov 2026 19:08:00 -0300</pubDate><dc:creator>Autor</dc:creator>
<description>TEXTO_INTEGRAL_DA_NOTICIA</description><category>economia</category></item>
<item><title>Outro</title><link>https://exemplo.org/b</link><pubDate>Thu, 26 Nov 2026 19:08:00 -0000</pubDate></item>
</channel></rss>"""

ATOM_OK = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>F</title>
<entry><title>E1</title><link href="https://exemplo.org/e1"/><id>urn:e1</id>
<published>2026-11-26T10:00:00-03:00</published><updated>2026-11-27T09:00:00Z</updated>
<author><name>Fulana</name></author><summary>Resumo</summary></entry>
</feed>"""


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

    def test_florestais_tem_candidatos(self):
        ids = {e.source_id for e in cfg_real().endpoints}
        assert FLORESTAIS <= ids

    def test_alice_marcado_como_nao_jornalistico(self):
        alice = [e for e in cfg_real().endpoints if "alice.cnptia" in e.url]
        assert alice and "NAO feed jornalistico" in alice[0].restricoes

    def test_sem_google_news_nem_agregadores(self):
        hosts = set(cfg_real().hosts_autorizados)
        assert not any("google" in h or "feeder" in h or "feedspot" in h or "follow.it" in h or "rss.app" in h for h in hosts)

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
        c = cliente(rede, resolver=lambda h: [IP_PUBLICO, "10.0.0.5"])
        with pytest.raises(D.ErroSeguranca, match="nao publico"):
            c.obter("https://exemplo.org/")
        assert rede.conexoes == []  # nenhuma conexao aberta

    def test_dns_rebinding_resolucao_unica_e_ip_fixado(self):
        chamadas = []

        def resolver(h):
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
                capturado["timeout_leitura"] = t

            def close(self):
                capturado["fechado"] = True

        class CtxFalso:
            def wrap_socket(self, sock, server_hostname):
                capturado["sni"] = server_hostname
                return sock

        def criar(endereco, timeout):
            capturado["endereco"] = endereco
            capturado["timeout_conexao"] = timeout
            return SockFalso(endereco[0])

        monkeypatch.setattr(D.socket, "create_connection", criar)
        lim = D.Limites()
        conn = D._ConexaoFixada("exemplo.org", IP_PUBLICO, lim, CtxFalso())
        conn.connect()
        assert capturado["endereco"] == (IP_PUBLICO, 443)
        assert capturado["sni"] == "exemplo.org"
        assert (capturado["timeout_conexao"], capturado["timeout_leitura"]) == (5.0, 10.0)

        monkeypatch.setattr(D.socket, "create_connection", lambda e, timeout: SockFalso("10.9.9.9"))
        with pytest.raises(D.ErroSeguranca, match="difere"):
            D._ConexaoFixada("exemplo.org", IP_PUBLICO, lim, CtxFalso()).connect()

    def test_prefere_ipv4_e_exige_todos_publicos(self):
        assert D.escolher_ip(["2606:4700:4700::1111", "93.184.216.34", "104.16.0.1"]) == "104.16.0.1"
        assert D.escolher_ip(["2606:4700:4700::1111"]) == "2606:4700:4700::1111"
        rede = Rede(padrao=(200, {}, b""))
        cliente(rede, resolver=lambda h: ["2606:4700:4700::1111", IP_PUBLICO]).obter("https://exemplo.org/")
        assert rede.conexoes == [("exemplo.org", IP_PUBLICO)]
        with pytest.raises(D.ErroSeguranca):
            cliente(Rede(), resolver=lambda h: [IP_PUBLICO, "fe80::1"]).obter("https://exemplo.org/")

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
        with pytest.raises(D.LimiteExcedido):
            cliente(rede).obter("https://exemplo.org/")

    def test_resposta_grande_sem_content_length(self):
        rede = Rede({("exemplo.org", "/"): (200, {}, b"x" * (2 * 1024 * 1024 + 1))})
        with pytest.raises(D.LimiteExcedido):
            cliente(rede).obter("https://exemplo.org/")

    def test_bomba_de_compressao(self):
        bomba = gzip.compress(b"\0" * (20 * 1024 * 1024))
        assert len(bomba) < 2 * 1024 * 1024
        rede = Rede({("exemplo.org", "/"): (200, {"content-encoding": "gzip"}, bomba)})
        with pytest.raises(D.LimiteExcedido, match="descomprimido"):
            cliente(rede).obter("https://exemplo.org/")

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
        rel = D.Diagnostico(cfg, cliente(rede, hosts=cfg.hosts_autorizados), agora_fixo).executar("florestal", "t", "r", "s")
        ep = rel["resultados"][0]["endpoints"][0]
        assert ep["classe"] == "redirecionamento"
        assert ep["redirecionamento"]["host_autorizado"] is False
        assert ep["redirecionamento"]["acao"] == "registrado_nao_seguido"
        assert "T" not in ep["redirecionamento"]["destino"].split("token=")[1]
        assert [p[1] for p in rede.pedidos] == ["/robots.txt", "/"]  # destino nunca acessado


# ============================================================ Grupo C
class TestGrupoCClassificacao:
    @pytest.mark.parametrize("status,classe", [
        (200, "sucesso_http"), (301, "redirecionamento"), (302, "redirecionamento"),
        (401, "autenticacao_requerida"), (403, "bloqueio_acesso"), (404, "endpoint_nao_encontrado"),
        (429, "rate_limit"), (500, "erro_servidor"),
    ])
    def test_status(self, status, classe):
        assert D.classificar_status(status).value == classe

    def test_403_nao_e_paywall(self):
        assert D.classificar_status(403) is D.Classe.BLOQUEIO_ACESSO
        assert "paywall" not in D.Classe.BLOQUEIO_ACESSO.value

    @pytest.mark.parametrize("exc,classe", [
        (TimeoutError("t"), "timeout"),
        (socket.timeout("t"), "timeout"),
        (socket.gaierror("dns"), "erro_dns"),
        (ssl.SSLError("tls"), "erro_tls"),
        (ConnectionRefusedError(), "erro_conexao"),
        (D.LimiteExcedido("x"), "limite_tamanho_excedido"),
        (D.ErroSeguranca("x"), "bloqueio_seguranca"),
        (RuntimeError("x"), "falha_infraestrutura"),
    ])
    def test_excecoes(self, exc, classe):
        assert D.classificar_excecao(exc).value == classe

    def test_429_interrompe_host_e_registra_retry_after(self):
        rede = Rede({("exemplo.org", "/"): (429, {"retry-after": "120"}, b"")})
        c = cliente(rede)
        resp, _ = c.obter("https://exemplo.org/")
        assert resp.status == 429 and c.bloqueados_429 == {"exemplo.org": "120"}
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
        assert it["data_publicacao"]["valor_bruto"] == "2026-11-26T10:00:00-03:00"
        assert it["data_atualizacao"]["valor_bruto"] == "2026-11-27T09:00:00Z"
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
        assert it["data_publicacao"]["formato"] == "ausente" and it["data_publicacao"]["valor_bruto"] is None
        assert not it["tem_link"]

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
    ])
    def test_detectar_formato(self, corpo, ct, esperado):
        assert D.detectar_formato(corpo, ct) == esperado

    def _rodar(self, corpo, ct, tipo="rss"):
        rede = Rede({
            ("exemplo.org", "/robots.txt"): (404, {}, b""),
            ("exemplo.org", "/f"): (200, {"content-type": ct}, corpo),
        })
        cfg = _cfg_minima(["exemplo.org"], [("mais_floresta", "https://exemplo.org/f", tipo)])
        rel = D.Diagnostico(cfg, cliente(rede, hosts=cfg.hosts_autorizados), agora_fixo).executar("florestal", "t", "r", "s")
        return rel["resultados"][0]["endpoints"][0], rede

    def test_html_em_endpoint_rss(self):
        ep, _ = self._rodar(b"<!DOCTYPE html><html><body>x</body></html>", "text/html")
        assert ep["classe"] == "formato_inesperado" and not ep["tecnicamente_confirmado"]

    def test_json_inesperado(self):
        ep, _ = self._rodar(b'{"erro": "x"}', "application/json")
        assert ep["classe"] == "formato_inesperado"

    def test_captcha_simulado(self):
        html = b"<html><head><title>Just a moment...</title></head><body><div class='cf-challenge'></div></body></html>"
        ep, _ = self._rodar(html, "text/html", tipo="pagina_html")
        assert ep["inspecao"]["indicio_captcha"] is True and not ep["tecnicamente_confirmado"]
        ep, _ = self._rodar(html, "text/html", tipo="rss")
        assert ep["inspecao"]["indicio_captcha"] is True

    def test_feed_vazio_nao_confirma(self):
        ep, _ = self._rodar(b"<rss><channel></channel></rss>", "application/rss+xml")
        assert ep["inspecao"]["total_itens"] == 0 and not ep["tecnicamente_confirmado"]

    def test_feed_com_itens_confirma_tecnicamente(self):
        ep, _ = self._rodar(RSS_OK, "application/rss+xml")
        assert ep["tecnicamente_confirmado"] and ep["classe"] == "sucesso_http"

    def test_html_rel_alternate_jsonld_e_js(self):
        html = b"""<html><head><link rel="alternate" type="application/rss+xml" href="/feed/">
        <link rel="alternate" type="application/atom+xml" href="https://outro.example/atom">
        <link rel="canonical" href="https://exemplo.org/noticias">
        <script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","datePublished":"2026-11-26T10:00:00-03:00","dateModified":"2026-11-26"}]}</script>
        <script></script><script></script></head><body><noscript>Ative o JavaScript</noscript>
        <a href="/termos">Termos de uso</a></body></html>"""
        ep, rede = self._rodar(html, "text/html", tipo="pagina_html")
        h = ep["inspecao"]
        assert [a["url"] for a in h["alternates_rss_atom"]] == ["https://exemplo.org/feed/", "https://outro.example/atom"]
        assert [a["host_autorizado"] for a in h["alternates_rss_atom"]] == [True, False]
        assert all(a["acao"] == "registrado_como_candidato_nao_seguido" for a in h["alternates_rss_atom"])
        assert h["jsonld_date_published"][0]["formato"] == "iso8601_com_offset"
        assert h["jsonld_date_modified"][0]["formato"] == "data_sem_horario"
        assert h["canonical"] == "https://exemplo.org/noticias"
        assert "noscript_pede_javascript" in h["indicios_dependencia_js"]
        assert h["links_termos"] == ["https://exemplo.org/termos"]
        assert [p[1] for p in rede.pedidos] == ["/robots.txt", "/f"]  # links nao seguidos


# ============================================================ Grupo E
def _cfg_minima(hosts, endpoints, grupos=None):
    eps = tuple(
        D.EndpointCandidato(source_id=s, url=u, tipo=t, proveniencia="cadastro_fontes_yaml", estado="nao_confirmado",
                            justificativa="j", restricoes="r", host=u.split("/")[2])
        for s, u, t in endpoints
    )
    g = {"florestal": ("mais_floresta",), "oficial_brasileiro": ("agencia_brasil",), "imprensa_nacional": ("g1",),
         "imprensa_internacional": ("reuters",), "completo": FONTES}
    g.update(grupos or {})
    return D.ConfigDiagnostico(D.Limites(), "agente-teste/1.0", tuple(hosts), g, "florestal", eps, FONTES)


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
        c = rel["contagens"]
        assert c["fontes_previstas"] == 4
        assert c["fontes_consultadas"] + c["fontes_nao_consultadas"] == 4
        assert c["endpoints_candidatos"] == 4 and c["endpoints_tecnicamente_confirmados"] == 1
        res = {r["source_id"]: r for r in rel["resultados"]}
        assert res["embrapa_florestas"]["motivo"] == "sem_endpoint_candidato" and not res["embrapa_florestas"]["consultada"]
        assert res["mais_floresta"]["endpoints"][1]["classe"] == "bloqueado_por_robots"
        assert res["malinovski"]["endpoints"][0]["classe"] == "endpoint_nao_encontrado"
        assert res["imaflora"]["endpoints"][0]["classe"] == "nao_consultado"  # robots falhou -> conteudo nao acessado
        assert ("a.org", "/privado") not in [(h, p) for h, p, _ in rede.pedidos]
        pj, pm = D.gravar_relatorios(rel, tmp_path / "saida")
        assert json.loads(pj.read_text(encoding="utf-8"))["schema_version"] == "1.0"
        md = pm.read_text(encoding="utf-8")
        assert "| 4 |" in md and "mais_floresta" in md and "bloqueado_por_robots" in md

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
        c = cliente(rede, hosts=cfg.hosts_autorizados, resolver=lambda h: (_ for _ in ()).throw(socket.gaierror("x")))
        rel = D.Diagnostico(cfg, c, agora_fixo).executar("florestal", "t", "r", "s")
        assert any("Falha total de conectividade" in e for e in rel["erros"])
        assert rel["robots"]["a.org"]["classe"] == "erro_dns"
        assert rel["resultados"][0]["endpoints"][0]["classe"] == "nao_consultado"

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
