"""Diagnostico operacional SEGURO de fontes jornalisticas (Fase 1B.1A).

Ferramenta temporaria, exclusivamente diagnostica: verifica conectividade,
DNS, TLS, status HTTP, redirecionamentos (sem segui-los), formato das
respostas, metadados temporais de feeds e robots.txt de destinos
PREVIAMENTE autorizados em ``config/diagnostico_fontes.yaml``.

NAO coleta noticias, NAO persiste conteudo integral, NAO habilita fontes,
NAO publica nada e NAO aceita URLs arbitrarias.

Somente biblioteca padrao (+ PyYAML e o pacote ``briefing`` ja existentes).

Seguranca (resumo):
- somente https, porta 443, hosts da allowlist, sem credenciais na URL;
- resolucao DNS unica por requisicao; TODOS os IPs resolvidos precisam ser
  publicos (bloqueio de loopback, privados, link-local, multicast,
  reservados, metadados de nuvem, IPv4 mapeado em IPv6);
- a conexao TCP e aberta para o IP literal ja validado (sem nova resolucao,
  o que neutraliza DNS rebinding) e o IP do par e conferido apos conectar;
- TLS com verificacao de certificado e de hostname (SNI = host autorizado);
- redirecionamentos sao apenas registrados, nunca seguidos;
- limites de tempo, de bytes recebidos e de bytes descomprimidos;
- XML analisado com expat rejeitando DTD/entidades; limites de profundidade.

Uso:
    python scripts/diagnosticar_fontes.py --grupo florestal --saida DIR
    python scripts/diagnosticar_fontes.py --validar-config
"""

from __future__ import annotations

import argparse
import dataclasses
import email.utils
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.robotparser
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode
from xml.parsers import expat
from zoneinfo import ZoneInfo

SCHEMA_VERSION = "1.0"
RAIZ = Path(__file__).resolve().parents[1]
CONFIG_PADRAO = RAIZ / "config" / "diagnostico_fontes.yaml"
FUSO_REFERENCIA = ZoneInfo("America/Sao_Paulo")
GRUPOS_VALIDOS = ("florestal", "oficial_brasileiro", "imprensa_nacional", "imprensa_internacional", "completo")
TIPOS_ENDPOINT = ("pagina_html", "rss", "atom", "feed_desconhecido")
TIPOS_FEED = ("rss", "atom", "feed_desconhecido")
PROVENIENCIAS = (
    "cadastro_fontes_yaml",
    "documentacao_oficial_via_busca",
    "hipotese_agregador_terceiro_dominio_oficial",
    "hipotese_padrao_url",
    "hipotese_dominio_alternativo_busca",
    "hipotese_conhecimento_previo",
)
_PARAMS_SENSIVEIS = re.compile(r"(token|key|apikey|api_key|secret|senha|password|passwd|auth|sig|signature|session|sessao|code|credential)", re.I)


class ErroDiagnostico(Exception):
    """Erro de configuracao/seguranca: provoca falha explicita (exit 2)."""


class ErroSeguranca(ErroDiagnostico):
    """Destino recusado por politica de seguranca."""


class Classe(str, Enum):
    SUCESSO_HTTP = "sucesso_http"
    REDIRECIONAMENTO = "redirecionamento"
    ERRO_DNS = "erro_dns"
    TIMEOUT = "timeout"
    ERRO_TLS = "erro_tls"
    ERRO_CONEXAO = "erro_conexao"
    BLOQUEIO_ACESSO = "bloqueio_acesso"
    AUTENTICACAO_REQUERIDA = "autenticacao_requerida"
    RATE_LIMIT = "rate_limit"
    ENDPOINT_NAO_ENCONTRADO = "endpoint_nao_encontrado"
    ERRO_SERVIDOR = "erro_servidor"
    RESPOSTA_INVALIDA = "resposta_invalida"
    LIMITE_TAMANHO = "limite_tamanho_excedido"
    FORMATO_INESPERADO = "formato_inesperado"
    BLOQUEIO_SEGURANCA = "bloqueio_seguranca"
    BLOQUEADO_ROBOTS = "bloqueado_por_robots"
    FALHA_INFRAESTRUTURA = "falha_infraestrutura"
    NAO_CONSULTADO = "nao_consultado"


# --------------------------------------------------------------------------
# Redacao
# --------------------------------------------------------------------------


def redigir_url(url: str) -> str:
    """Remove credenciais e mascara parametros de consulta sensiveis."""
    try:
        p = urlsplit(url)
    except ValueError:
        return "<url invalida>"
    netloc = p.netloc
    if "@" in netloc:
        netloc = "***@" + netloc.rsplit("@", 1)[1]
    query = p.query
    if query:
        pares = parse_qsl(query, keep_blank_values=True)
        query = urlencode([(k, "***" if _PARAMS_SENSIVEIS.search(k) else v) for k, v in pares], safe="*")
    return urlunsplit((p.scheme, netloc, p.path, query, ""))


# --------------------------------------------------------------------------
# Politica de destinos (URL e IP)
# --------------------------------------------------------------------------

_METADADOS_NUVEM = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("fd00:ec2::254"),
}


def ip_e_publico(endereco: str) -> bool:
    """True somente para endereco global unicast (IPv4/IPv6)."""
    try:
        ip = ipaddress.ip_address(endereco.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        mapeado = ip.ipv4_mapped or ip.sixtofour
        if mapeado is not None:
            return ip_e_publico(str(mapeado))
        if ip.teredo:
            return False
    if ip in _METADADOS_NUVEM:
        return False
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def validar_url_destino(url: str, hosts_autorizados: Iterable[str]) -> tuple[str, str]:
    """Valida esquema, porta, credenciais e host. Retorna (host, caminho+query)."""
    if not isinstance(url, str) or not url or any(c.isspace() or ord(c) < 32 for c in url):
        raise ErroSeguranca("URL vazia ou com espacos/caracteres de controle")
    try:
        p = urlsplit(url)
        porta = p.port
    except ValueError:
        raise ErroSeguranca(f"URL malformada: {redigir_url(url)!r}") from None
    if p.scheme != "https":
        raise ErroSeguranca(f"esquema nao permitido: {p.scheme!r}")
    if p.username is not None or p.password is not None or "@" in p.netloc:
        raise ErroSeguranca(f"credenciais na URL: {redigir_url(url)!r}")
    if porta not in (None, 443):
        raise ErroSeguranca(f"porta nao autorizada: {porta}")
    host = (p.hostname or "").lower()
    if not host:
        raise ErroSeguranca("URL sem host")
    try:
        ipaddress.ip_address(host)
        raise ErroSeguranca("IP literal nao permitido; use host autorizado")
    except ValueError:
        pass
    if host not in set(hosts_autorizados):
        raise ErroSeguranca(f"host nao autorizado: {host!r}")
    caminho = p.path or "/"
    if p.query:
        caminho += "?" + p.query
    return host, caminho


# --------------------------------------------------------------------------
# Leitura limitada e descompressao
# --------------------------------------------------------------------------


class LimiteExcedido(Exception):
    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


def ler_limitado(ler: Callable[[int], bytes], max_bytes: int, prazo: float | None = None,
                 relogio: Callable[[], float] = time.monotonic) -> bytes:
    partes, total = [], 0
    while True:
        if prazo is not None and relogio() > prazo:
            raise TimeoutError("tempo total da requisicao excedido")
        bloco = ler(65536)
        if not bloco:
            break
        total += len(bloco)
        if total > max_bytes:
            raise LimiteExcedido(f"resposta excede {max_bytes} bytes")
        partes.append(bloco)
    return b"".join(partes)


def descomprimir(corpo: bytes, codificacao: str | None, max_bytes: int) -> bytes:
    cod = (codificacao or "identity").strip().lower()
    if cod in ("identity", ""):
        return corpo
    if cod not in ("gzip", "deflate"):
        raise LimiteExcedido(f"content-encoding nao suportado: {cod!r}")
    wbits = 16 + zlib.MAX_WBITS if cod == "gzip" else zlib.MAX_WBITS
    d = zlib.decompressobj(wbits)
    try:
        saida = d.decompress(corpo, max_bytes + 1)
    except zlib.error:
        raise LimiteExcedido("conteudo comprimido invalido") from None
    if len(saida) > max_bytes or d.unconsumed_tail:
        raise LimiteExcedido(f"conteudo descomprimido excede {max_bytes} bytes")
    return saida


# --------------------------------------------------------------------------
# Cliente HTTP seguro (stdlib)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Limites:
    intervalo_min_host_s: float = 2.0
    timeout_conexao_s: float = 5.0
    timeout_leitura_s: float = 10.0
    timeout_total_requisicao_s: float = 20.0
    max_bytes_resposta: int = 2 * 1024 * 1024
    max_bytes_descomprimidos: int = 2 * 1024 * 1024
    max_requisicoes_por_host: int = 6
    max_itens_inspecionados: int = 5
    max_profundidade_xml: int = 64
    max_elementos_xml: int = 200_000

    def __post_init__(self) -> None:
        for f in dataclasses.fields(self):
            v = getattr(self, f.name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                raise ErroDiagnostico(f"limite invalido {f.name}={v!r}")
        if self.max_requisicoes_por_host > 6 or self.max_bytes_resposta > 2 * 1024 * 1024:
            raise ErroDiagnostico("limites acima do teto conservador desta fase")
        if self.intervalo_min_host_s < 2.0:
            raise ErroDiagnostico("intervalo minimo por host deve ser >= 2 s")


@dataclass
class Resposta:
    status: int
    cabecalhos: dict[str, str]
    corpo: bytes


def contexto_tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    return ctx


class _ConexaoFixada(http.client.HTTPSConnection):
    """HTTPSConnection que conecta ao IP JA VALIDADO (sem nova resolucao DNS).

    O hostname autorizado continua sendo usado no SNI, na verificacao do
    certificado e no cabecalho Host.
    """

    def __init__(self, host: str, ip: str, limites: Limites, contexto: ssl.SSLContext) -> None:
        super().__init__(host, 443, timeout=limites.timeout_conexao_s, context=contexto)
        self._ip = ip
        self._limites = limites
        self._ctx = contexto

    def connect(self) -> None:  # noqa: D401
        sock = socket.create_connection((self._ip, 443), timeout=self._limites.timeout_conexao_s)
        try:
            par = sock.getpeername()[0]
            if ipaddress.ip_address(par.split("%", 1)[0]) != ipaddress.ip_address(self._ip):
                raise ErroSeguranca("IP conectado difere do IP validado")
            sock.settimeout(self._limites.timeout_leitura_s)
            self.sock = self._ctx.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def escolher_ip(ips: Iterable[str]) -> str:
    """Prefere IPv4 (runners hospedados podem nao ter saida IPv6); ordem estavel."""
    return sorted(ips, key=lambda x: (ipaddress.ip_address(x.split("%", 1)[0]).version, x))[0]


def _resolver_padrao(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    return sorted({i[4][0] for i in infos})


def _abrir_conexao_padrao(host: str, ip: str, limites: Limites) -> Any:
    return _ConexaoFixada(host, ip, limites, contexto_tls())


class ClienteSeguro:
    """Cliente diagnostico: um GET por vez, sem seguir redirecionamentos."""

    def __init__(
        self,
        hosts_autorizados: Iterable[str],
        limites: Limites,
        user_agent: str,
        *,
        resolver: Callable[[str], list[str]] = _resolver_padrao,
        abrir_conexao: Callable[[str, str, Limites], Any] = _abrir_conexao_padrao,
        relogio: Callable[[], float] = time.monotonic,
        dormir: Callable[[float], None] = time.sleep,
    ) -> None:
        self.hosts = frozenset(h.lower() for h in hosts_autorizados)
        self.limites = limites
        self.user_agent = user_agent
        self._resolver = resolver
        self._abrir = abrir_conexao
        self._relogio = relogio
        self._dormir = dormir
        self._ultimo: dict[str, float] = {}
        self.contagem: dict[str, int] = {}
        self.bloqueados_429: dict[str, str | None] = {}

    def pode_consultar(self, host: str) -> str | None:
        """None se pode; senao, motivo de nao consulta."""
        if host in self.bloqueados_429:
            return "rate_limit_recebido_nesta_execucao"
        if self.contagem.get(host, 0) >= self.limites.max_requisicoes_por_host:
            return "limite_de_requisicoes_por_host"
        return None

    def _respeitar_intervalo(self, host: str) -> None:
        ultimo = self._ultimo.get(host)
        if ultimo is not None:
            espera = self.limites.intervalo_min_host_s - (self._relogio() - ultimo)
            if espera > 0:
                self._dormir(espera)

    def obter(self, url: str) -> tuple[Resposta, str]:
        """Executa um GET seguro. Retorna (Resposta, ip_utilizado).

        Levanta ErroSeguranca, OSError/socket.gaierror/ssl.SSLError,
        TimeoutError ou LimiteExcedido; quem chama classifica.
        """
        host, caminho = validar_url_destino(url, self.hosts)
        motivo = self.pode_consultar(host)
        if motivo:
            raise ErroSeguranca(f"consulta nao permitida: {motivo}")
        ips = self._resolver(host)  # resolucao UNICA por requisicao
        if not ips:
            raise socket.gaierror(f"sem enderecos para {host}")
        nao_publicos = [ip for ip in ips if not ip_e_publico(ip)]
        if nao_publicos:
            raise ErroSeguranca(f"{host} resolve para endereco nao publico ({len(nao_publicos)} de {len(ips)})")
        ip = escolher_ip(ips)
        self._respeitar_intervalo(host)
        self.contagem[host] = self.contagem.get(host, 0) + 1
        self._ultimo[host] = self._relogio()
        prazo = self._relogio() + self.limites.timeout_total_requisicao_s
        conexao = self._abrir(host, ip, self.limites)
        try:
            conexao.request(
                "GET",
                caminho,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, text/html;q=0.8, text/plain;q=0.5, */*;q=0.1",
                    "Accept-Encoding": "gzip, identity",
                    "Connection": "close",
                },
            )
            resp = conexao.getresponse()
            cabecalhos = {k.lower(): v for k, v in resp.getheaders()}
            tamanho_declarado = cabecalhos.get("content-length")
            if tamanho_declarado and tamanho_declarado.isdigit() and int(tamanho_declarado) > self.limites.max_bytes_resposta:
                raise LimiteExcedido(f"content-length {tamanho_declarado} excede o limite")
            bruto = ler_limitado(resp.read, self.limites.max_bytes_resposta, prazo, self._relogio)
            corpo = descomprimir(bruto, cabecalhos.get("content-encoding"), self.limites.max_bytes_descomprimidos)
            if resp.status == 429:
                self.bloqueados_429[host] = cabecalhos.get("retry-after")
            return Resposta(resp.status, cabecalhos, corpo), ip
        finally:
            try:
                conexao.close()
            except Exception:  # pragma: no cover - fechamento defensivo
                pass


def classificar_excecao(exc: BaseException) -> Classe:
    if isinstance(exc, ErroSeguranca):
        return Classe.BLOQUEIO_SEGURANCA
    if isinstance(exc, LimiteExcedido):
        return Classe.LIMITE_TAMANHO
    if isinstance(exc, socket.gaierror):
        return Classe.ERRO_DNS
    if isinstance(exc, ssl.SSLError) or isinstance(exc, ssl.CertificateError):
        return Classe.ERRO_TLS
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return Classe.TIMEOUT
    if isinstance(exc, (http.client.HTTPException,)):
        return Classe.RESPOSTA_INVALIDA
    if isinstance(exc, OSError):
        return Classe.ERRO_CONEXAO
    return Classe.FALHA_INFRAESTRUTURA


def classificar_status(status: int) -> Classe:
    if 200 <= status < 300:
        return Classe.SUCESSO_HTTP
    if status in (301, 302, 303, 307, 308):
        return Classe.REDIRECIONAMENTO
    if status == 401:
        return Classe.AUTENTICACAO_REQUERIDA
    if status == 403:
        return Classe.BLOQUEIO_ACESSO  # NAO implica paywall
    if status in (404, 410):
        return Classe.ENDPOINT_NAO_ENCONTRADO
    if status == 429:
        return Classe.RATE_LIMIT
    if 500 <= status < 600:
        return Classe.ERRO_SERVIDOR
    return Classe.RESPOSTA_INVALIDA


# --------------------------------------------------------------------------
# Datas
# --------------------------------------------------------------------------

_MESES_PT = r"(jan(eiro)?|fev(ereiro)?|mar(ço|co)?|abr(il)?|mai(o)?|jun(ho)?|jul(ho)?|ago(sto)?|set(embro)?|out(ubro)?|nov(embro)?|dez(embro)?)"
_LOCALIZADO = re.compile(rf"\b\d{{1,2}}\s+(de\s+)?{_MESES_PT}\.?\s+(de\s+)?\d{{4}}\b", re.I)
_RFC2822 = re.compile(r"^\s*([A-Za-z]{3},\s*)?\d{1,2}\s+[A-Za-z]{3}\s+\d{2,4}\s+\d{1,2}:\d{2}")
_DATA_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FUSO_RFC2822 = re.compile(r"\d{1,2}:\d{2}(:\d{2})?\s+([+-]\d{4}|UT|UTC|GMT|[ECMP][SD]T|Z)\s*$", re.I)


def classificar_data(texto: str | None) -> dict[str, Any]:
    """Classifica o FORMATO de uma data; nunca inventa horario ou fuso."""
    if texto is None or not str(texto).strip():
        return {"formato": "ausente", "tem_horario": False, "tem_fuso": False}
    t = str(texto).strip()
    if _DATA_ISO.match(t):
        return {"formato": "data_sem_horario", "tem_horario": False, "tem_fuso": False}
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00") if t.endswith("Z") else t)
        com_fuso = dt.tzinfo is not None
        return {"formato": "iso8601_com_offset" if com_fuso else "iso8601_sem_offset", "tem_horario": True, "tem_fuso": com_fuso}
    except ValueError:
        pass
    if _RFC2822.match(t):
        tup = email.utils.parsedate_tz(t)
        if tup is not None:
            # Fuso detectado pelo TEXTO (parsedate_tz pode assumir 0 quando
            # ausente). "-0000" e, por RFC 2822, fuso desconhecido.
            com_fuso = bool(_FUSO_RFC2822.search(t)) and not re.search(r"\s-0000\s*$", t)
            return {"formato": "rfc2822", "tem_horario": True, "tem_fuso": com_fuso}
    if _LOCALIZADO.search(t):
        return {"formato": "texto_localizado", "tem_horario": bool(re.search(r"\d{1,2}[:h]\d{2}", t)), "tem_fuso": False}
    return {"formato": "desconhecido", "tem_horario": False, "tem_fuso": False}


# --------------------------------------------------------------------------
# XML seguro (expat) e inspecao de feeds
# --------------------------------------------------------------------------


class XmlInseguro(Exception):
    pass


class XmlInvalido(Exception):
    pass


_NS_ATOM = "http://www.w3.org/2005/Atom"
_NS_DC = "http://purl.org/dc/elements/1.1/"
_NS_CONTENT = "http://purl.org/rss/1.0/modules/content/"
_NS_RSS1 = "http://purl.org/rss/1.0/"
_NS_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"


def _local(nome: str) -> tuple[str, str]:
    if " " in nome:
        ns, loc = nome.split(" ", 1)
        return ns, loc
    return "", nome


def inspecionar_feed(corpo: bytes, limites: Limites) -> dict[str, Any]:
    """Analisa RSS 2.0 / RSS 1.0 (RDF) / Atom com expat endurecido.

    Rejeita DTD, declaracoes de entidade e entidades externas; limita
    profundidade e quantidade de elementos. Registra apenas presenca e
    formato dos campos (nunca titulos, descricoes ou textos).
    """
    if len(corpo) > limites.max_bytes_descomprimidos:
        raise XmlInseguro("XML acima do limite")
    p = expat.ParserCreate(namespace_separator=" ")
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def proibido(*_a: Any) -> None:
        raise XmlInseguro("DTD/entidades nao sao permitidas")

    p.StartDoctypeDeclHandler = proibido
    p.EntityDeclHandler = proibido
    p.UnparsedEntityDeclHandler = proibido
    p.ExternalEntityRefHandler = lambda *_a: (_ for _ in ()).throw(XmlInseguro("entidade externa"))

    estado: dict[str, Any] = {"raiz": None, "profundidade": 0, "elementos": 0, "itens": [], "total_itens": 0}
    pilha: list[tuple[str, str]] = []
    atual: dict[str, Any] | None = None
    texto: list[str] = []

    def eh_item(ns: str, loc: str) -> bool:
        return (loc == "item" and ns in ("", _NS_RSS1)) or (loc == "entry" and ns == _NS_ATOM)

    def inicio(nome: str, attrs: dict[str, str]) -> None:
        nonlocal atual
        estado["elementos"] += 1
        if estado["elementos"] > limites.max_elementos_xml:
            raise XmlInseguro("quantidade de elementos excede o limite")
        ns, loc = _local(nome)
        pilha.append((ns, loc))
        if len(pilha) > limites.max_profundidade_xml:
            raise XmlInseguro("profundidade XML excede o limite")
        if estado["raiz"] is None:
            estado["raiz"] = (ns, loc)
        if eh_item(ns, loc):
            estado["total_itens"] += 1
            if len(estado["itens"]) < limites.max_itens_inspecionados:
                atual = {"campos": set(), "datas": {}}
            else:
                atual = None
        elif atual is not None and len(pilha) >= 2:
            if loc == "link" and ns == _NS_ATOM and attrs.get("href"):
                atual["campos"].add("link")
        texto.clear()

    def fim(nome: str) -> None:
        nonlocal atual
        ns, loc = _local(nome)
        valor = "".join(texto).strip()
        texto.clear()
        if eh_item(ns, loc):
            if atual is not None:
                estado["itens"].append(atual)
            atual = None
        elif atual is not None:
            chave = None
            if loc == "title":
                chave = "titulo"
            elif loc == "link" and valor:
                chave = "link"
            elif loc in ("guid",) or (loc == "id" and ns == _NS_ATOM):
                chave = "identificador"
            elif loc in ("pubDate",) or (loc == "published" and ns == _NS_ATOM) or (loc == "date" and ns == _NS_DC):
                atual["datas"]["publicacao"] = valor[:64]
            elif (loc == "updated" and ns == _NS_ATOM) or loc == "modified":
                atual["datas"]["atualizacao"] = valor[:64]
            elif loc in ("author", "creator"):
                chave = "autor"
            elif loc in ("description", "summary") or (loc == "encoded" and ns == _NS_CONTENT) or (loc == "content" and ns == _NS_ATOM):
                chave = "descricao"
            elif loc in ("category", "subject"):
                chave = "categoria"
            if chave and (valor or loc == "author"):
                atual["campos"].add(chave)
        pilha.pop()

    def dados(t: str) -> None:
        if atual is not None and len(texto) < 4096:
            texto.append(t)

    p.StartElementHandler = inicio
    p.EndElementHandler = fim
    p.CharacterDataHandler = dados
    try:
        p.Parse(corpo, True)
    except expat.ExpatError as exc:
        raise XmlInvalido(f"XML invalido: {expat.errors.messages.get(exc.code, exc.code)}") from None

    ns, loc = estado["raiz"] or ("", "")
    if loc == "rss" and ns == "":
        formato = "rss2.0"
    elif loc == "feed" and ns == _NS_ATOM:
        formato = "atom1.0"
    elif loc == "RDF" and ns == _NS_RDF:
        formato = "rss1.0_rdf"
    else:
        formato = f"xml_nao_feed:{loc}"

    itens = []
    for it in estado["itens"]:
        pub = it["datas"].get("publicacao")
        upd = it["datas"].get("atualizacao")
        itens.append({
            "tem_titulo": "titulo" in it["campos"],
            "tem_link": "link" in it["campos"],
            "tem_identificador": "identificador" in it["campos"],
            "tem_autor": "autor" in it["campos"],
            "tem_descricao": "descricao" in it["campos"],
            "tem_categorias": "categoria" in it["campos"],
            "data_publicacao": {**classificar_data(pub), "valor_bruto": pub},
            "data_atualizacao": {**classificar_data(upd), "valor_bruto": upd},
        })
    return {"formato": formato, "total_itens": estado["total_itens"], "itens_inspecionados": itens}


# --------------------------------------------------------------------------
# Inspecao de HTML
# --------------------------------------------------------------------------

_TERMOS = re.compile(r"(termos?\s+de\s+uso|terms\s+(of\s+use|and\s+conditions)|pol[ií]tica\s+de\s+privacidade|privacy\s+policy|licen[cç]a|license|copyright|direitos\s+autorais)", re.I)
_CAPTCHA = re.compile(r"(captcha|g-recaptcha|hcaptcha|cf-challenge|challenge-platform|cf_chl_|just a moment\.\.\.|attention required)", re.I)


class _InspetorHtml(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.alternates: list[dict[str, str]] = []
        self.canonical: str | None = None
        self.jsonld: list[str] = []
        self._em_jsonld = False
        self._buf: list[str] = []
        self._em_ignorado = 0
        self._em_noscript = False
        self.texto_visivel = 0
        self.scripts = 0
        self.noscript_js = False
        self.links_termos: list[str] = []
        self._ancora: str | None = None
        self._ancora_txt: list[str] = []
        self.formulario_senha = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "link":
            rel = a.get("rel", "").lower().split()
            tipo = a.get("type", "").lower()
            if "alternate" in rel and tipo in ("application/rss+xml", "application/atom+xml") and a.get("href"):
                self.alternates.append({"tipo": tipo, "href": a["href"]})
            if "canonical" in rel and a.get("href"):
                self.canonical = a["href"]
        elif tag == "script":
            self.scripts += 1
            self._em_ignorado += 1
            if a.get("type", "").lower() == "application/ld+json":
                self._em_jsonld = True
                self._buf = []
        elif tag == "style":
            self._em_ignorado += 1
        elif tag == "noscript":
            self._em_noscript = True
        elif tag == "a":
            self._ancora = a.get("href")
            self._ancora_txt = []
        elif tag == "input" and a.get("type", "").lower() == "password":
            self.formulario_senha = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._em_ignorado = max(0, self._em_ignorado - 1)
            if self._em_jsonld:
                bloco = "".join(self._buf)
                if len(bloco) <= 256 * 1024 and len(self.jsonld) < 20:
                    self.jsonld.append(bloco)
                self._em_jsonld = False
        elif tag == "style":
            self._em_ignorado = max(0, self._em_ignorado - 1)
        elif tag == "noscript":
            self._em_noscript = False
        elif tag == "a" and self._ancora is not None:
            if _TERMOS.search(" ".join(self._ancora_txt)) and len(self.links_termos) < 5:
                self.links_termos.append(self._ancora)
            self._ancora = None

    def handle_data(self, data: str) -> None:
        if self._em_jsonld:
            if sum(map(len, self._buf)) < 256 * 1024:
                self._buf.append(data)
            return
        if self._em_ignorado:
            return
        if self._em_noscript and re.search(r"javascript", data, re.I):
            self.noscript_js = True
        if self._ancora is not None:
            self._ancora_txt.append(data)
        self.texto_visivel += len(data.strip())


def _datas_jsonld(obj: Any, achados: dict[str, list[dict[str, Any]]], profundidade: int = 0) -> None:
    if profundidade > 20:
        return
    if isinstance(obj, dict):
        for chave in ("datePublished", "dateModified"):
            if chave in obj and isinstance(obj[chave], str) and len(achados[chave]) < 5:
                achados[chave].append(classificar_data(obj[chave]))
        for v in obj.values():
            _datas_jsonld(v, achados, profundidade + 1)
    elif isinstance(obj, list):
        for v in obj[:200]:
            _datas_jsonld(v, achados, profundidade + 1)


def inspecionar_html(corpo: bytes, url_base: str, hosts_autorizados: Iterable[str]) -> dict[str, Any]:
    texto = corpo.decode("utf-8", errors="replace")
    ins = _InspetorHtml()
    try:
        ins.feed(texto)
        ins.close()
    except Exception as exc:  # HTMLParser e tolerante; defensivo
        return {"erro_parse": type(exc).__name__}
    autorizados = set(hosts_autorizados)
    alternates = []
    for alt in ins.alternates[:10]:
        absoluta = urljoin(url_base, alt["href"])
        host = (urlsplit(absoluta).hostname or "").lower()
        alternates.append({
            "tipo": alt["tipo"],
            "url": redigir_url(absoluta),
            "host_autorizado": host in autorizados and urlsplit(absoluta).scheme == "https",
            "acao": "registrado_como_candidato_nao_seguido",
        })
    achados: dict[str, list[dict[str, Any]]] = {"datePublished": [], "dateModified": []}
    jsonld_invalido = 0
    for bloco in ins.jsonld:
        try:
            _datas_jsonld(json.loads(bloco), achados)
        except (ValueError, RecursionError):
            jsonld_invalido += 1
    indicios_js = []
    if ins.texto_visivel < 500 and ins.scripts >= 3:
        indicios_js.append("pouco_texto_visivel_com_scripts")
    if ins.noscript_js:
        indicios_js.append("noscript_pede_javascript")
    return {
        "alternates_rss_atom": alternates,
        "canonical": redigir_url(urljoin(url_base, ins.canonical)) if ins.canonical else None,
        "jsonld_blocos": len(ins.jsonld),
        "jsonld_invalidos": jsonld_invalido,
        "jsonld_date_published": achados["datePublished"],
        "jsonld_date_modified": achados["dateModified"],
        "indicios_dependencia_js": indicios_js,
        "indicio_captcha": bool(_CAPTCHA.search(texto[:200_000])),
        "indicio_autenticacao": ins.formulario_senha,
        "links_termos": [redigir_url(urljoin(url_base, h)) for h in ins.links_termos],
        "caracteres_texto_visivel": ins.texto_visivel,
    }


# --------------------------------------------------------------------------
# Deteccao de formato
# --------------------------------------------------------------------------


def detectar_formato(corpo: bytes, content_type: str | None) -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    inicio = corpo[:2048].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if inicio.startswith(b"<?xml") or inicio.startswith(b"<rss") or inicio.startswith(b"<feed") or inicio.startswith(b"<rdf"):
        if b"<html" in inicio[:512]:
            return "html"
        return "xml"
    if inicio.startswith(b"<!doctype html") or inicio.startswith(b"<html") or b"<html" in inicio[:512] or ct == "text/html":
        return "html"
    if inicio.startswith(b"{") or inicio.startswith(b"[") or ct.endswith("json"):
        return "json"
    if ct in ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml"):
        return "xml"
    if ct.startswith("text/plain"):
        return "texto"
    return "desconhecido"


# --------------------------------------------------------------------------
# Configuracao do diagnostico
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class EndpointCandidato:
    source_id: str
    url: str
    tipo: str
    proveniencia: str
    estado: str
    justificativa: str
    restricoes: str
    host: str


@dataclass(frozen=True)
class ConfigDiagnostico:
    limites: Limites
    user_agent: str
    hosts_autorizados: tuple[str, ...]
    grupos: Mapping[str, tuple[str, ...]]
    grupo_padrao: str
    endpoints: tuple[EndpointCandidato, ...]
    fontes_cadastradas: tuple[str, ...]


def carregar_config_diagnostico(caminho: Path, fontes_cadastradas: Iterable[str]) -> ConfigDiagnostico:
    from briefing.configuracao import ErroConfiguracao, carregar_yaml

    try:
        dados = carregar_yaml(caminho)
    except ErroConfiguracao as exc:
        raise ErroDiagnostico(str(exc)) from None
    fontes = tuple(fontes_cadastradas)
    conhecidas = set(fontes)

    def erro(campo: str, motivo: str) -> ErroDiagnostico:
        return ErroDiagnostico(f"{caminho.name}: {campo}: {motivo}")

    if not isinstance(dados, dict):
        raise erro("<raiz>", "mapeamento esperado")
    esperado = {"versao", "user_agent", "limites", "grupo_padrao", "grupos", "hosts_autorizados", "endpoints"}
    if set(dados) != esperado:
        raise erro("<raiz>", f"chaves esperadas {sorted(esperado)}, obtidas {sorted(dados)}")
    if dados["versao"] != 1:
        raise erro("versao", "somente 1")
    ua = dados["user_agent"]
    if not isinstance(ua, str) or not (10 <= len(ua) <= 200) or any(ord(c) < 32 for c in ua):
        raise erro("user_agent", "texto de 10 a 200 caracteres sem controle")
    if not isinstance(dados["limites"], dict):
        raise erro("limites", "mapeamento esperado")
    try:
        limites = Limites(**dados["limites"])
    except TypeError as exc:
        raise erro("limites", f"campos invalidos ({exc})") from None

    hosts = dados["hosts_autorizados"]
    if not isinstance(hosts, list) or not hosts:
        raise erro("hosts_autorizados", "lista nao vazia esperada")
    if len(set(hosts)) != len(hosts):
        raise erro("hosts_autorizados", "hosts duplicados")
    for h in hosts:
        if not isinstance(h, str) or h != h.lower() or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", h):
            raise erro("hosts_autorizados", f"host invalido {h!r}")

    grupos_raw = dados["grupos"]
    if not isinstance(grupos_raw, dict) or set(grupos_raw) != set(GRUPOS_VALIDOS) - {"completo"}:
        raise erro("grupos", f"grupos esperados: {sorted(set(GRUPOS_VALIDOS) - {'completo'})}")
    grupos: dict[str, tuple[str, ...]] = {}
    for nome, membros in grupos_raw.items():
        if not isinstance(membros, list) or not membros or len(set(membros)) != len(membros):
            raise erro(f"grupos.{nome}", "lista nao vazia e sem duplicados")
        desconhecidas = sorted(set(membros) - conhecidas)
        if desconhecidas:
            raise erro(f"grupos.{nome}", f"fontes desconhecidas: {desconhecidas}")
        grupos[nome] = tuple(membros)
    grupos["completo"] = fontes
    if dados["grupo_padrao"] not in GRUPOS_VALIDOS:
        raise erro("grupo_padrao", "grupo invalido")

    endpoints: list[EndpointCandidato] = []
    vistos: set[tuple[str, str]] = set()
    hosts_usados: set[str] = set()
    if not isinstance(dados["endpoints"], list) or not dados["endpoints"]:
        raise erro("endpoints", "lista nao vazia esperada")
    for i, e in enumerate(dados["endpoints"]):
        c = f"endpoints[{i}]"
        campos = {"source_id", "url", "tipo", "proveniencia", "estado", "justificativa", "restricoes"}
        if not isinstance(e, dict) or set(e) != campos:
            raise erro(c, f"campos esperados {sorted(campos)}")
        if e["source_id"] not in conhecidas:
            raise erro(c, f"fonte desconhecida {e['source_id']!r}")
        if e["tipo"] not in TIPOS_ENDPOINT:
            raise erro(c, f"tipo invalido {e['tipo']!r}")
        if e["proveniencia"] not in PROVENIENCIAS:
            raise erro(c, f"proveniencia ausente ou invalida {e['proveniencia']!r}")
        if e["estado"] != "nao_confirmado":
            raise erro(c, "todo candidato comeca como 'nao_confirmado'")
        for k in ("justificativa", "restricoes"):
            if not isinstance(e[k], str) or not e[k].strip():
                raise erro(c, f"{k} obrigatorio")
        try:
            host, _ = validar_url_destino(e["url"], hosts)
        except ErroSeguranca as exc:
            raise erro(c, str(exc)) from None
        chave = (e["source_id"], e["url"])
        if chave in vistos:
            raise erro(c, "endpoint duplicado")
        vistos.add(chave)
        hosts_usados.add(host)
        endpoints.append(EndpointCandidato(host=host, **e))
    sobrando = sorted(set(hosts) - hosts_usados)
    if sobrando:
        raise erro("hosts_autorizados", f"hosts sem endpoint associado: {sobrando}")
    return ConfigDiagnostico(limites, ua, tuple(hosts), grupos, dados["grupo_padrao"], tuple(endpoints), fontes)


# --------------------------------------------------------------------------
# Execucao
# --------------------------------------------------------------------------


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _horarios(dt: datetime) -> dict[str, str]:
    return {"utc": dt.astimezone(timezone.utc).isoformat(), "america_sao_paulo": dt.astimezone(FUSO_REFERENCIA).isoformat()}


class Diagnostico:
    def __init__(self, config: ConfigDiagnostico, cliente: ClienteSeguro, agora: Callable[[], datetime] = _agora_utc) -> None:
        self.config = config
        self.cliente = cliente
        self.agora = agora
        self.robots: dict[str, dict[str, Any]] = {}
        self.erros: list[str] = []
        self.tentativas = 0

    def _requisitar(self, url: str) -> dict[str, Any]:
        inicio = time.monotonic()
        self.tentativas += 1
        registro: dict[str, Any] = {"url": redigir_url(url), "consultado_em": _horarios(self.agora())}
        try:
            resp, _ip = self.cliente.obter(url)
        except BaseException as exc:  # noqa: BLE001 - classificado abaixo
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            classe = classificar_excecao(exc)
            registro.update({
                "dns": "ok" if classe not in (Classe.ERRO_DNS, Classe.BLOQUEIO_SEGURANCA) else ("falha" if classe == Classe.ERRO_DNS else "nao_aplicavel"),
                "tls": "falha" if classe == Classe.ERRO_TLS else "nao_verificado",
                "status_http": None,
                "classe": classe.value,
                "detalhe": type(exc).__name__ + (f": {exc}" if isinstance(exc, (ErroSeguranca, LimiteExcedido)) else ""),
                "tempo_ms": round((time.monotonic() - inicio) * 1000),
            })
            return registro
        registro.update({
            "dns": "ok",
            "tls": "ok",
            "status_http": resp.status,
            "classe": classificar_status(resp.status).value,
            "content_type": resp.cabecalhos.get("content-type"),
            "tamanho_bytes": len(resp.corpo),
            "tempo_ms": round((time.monotonic() - inicio) * 1000),
        })
        if resp.status in (301, 302, 303, 307, 308):
            destino = resp.cabecalhos.get("location")
            if destino:
                absoluto = urljoin(url, destino)
                host = (urlsplit(absoluto).hostname or "").lower()
                registro["redirecionamento"] = {
                    "destino": redigir_url(absoluto),
                    "host_autorizado": host in self.cliente.hosts and urlsplit(absoluto).scheme == "https",
                    "acao": "registrado_nao_seguido",
                }
        if resp.status == 429:
            registro["retry_after"] = resp.cabecalhos.get("retry-after")
        if resp.status == 401 or "www-authenticate" in resp.cabecalhos:
            registro["classe"] = Classe.AUTENTICACAO_REQUERIDA.value
        registro["_corpo"] = resp.corpo  # removido antes de serializar
        return registro

    def _robots(self, host: str) -> dict[str, Any]:
        if host in self.robots:
            return self.robots[host]
        motivo = self.cliente.pode_consultar(host)
        if motivo:
            info = {"disponivel": None, "classe": Classe.NAO_CONSULTADO.value, "motivo": motivo, "permite": None}
            self.robots[host] = info
            return info
        reg = self._requisitar(f"https://{host}/robots.txt")
        corpo = reg.pop("_corpo", b"")
        info: dict[str, Any] = {k: v for k, v in reg.items() if k in ("url", "status_http", "classe", "content_type", "consultado_em")}
        rp = urllib.robotparser.RobotFileParser()
        st = reg.get("status_http")
        if st is not None and 200 <= st < 300 and detectar_formato(corpo, reg.get("content_type")) in ("texto", "desconhecido"):
            linhas = corpo.decode("utf-8", errors="replace").splitlines()
            rp.parse(linhas)
            info.update({"disponivel": True, "regras_aplicaveis": True, "parser": rp, "linhas": len(linhas)})
        elif st is not None and 200 <= st < 300:
            info.update({"disponivel": False, "observacao": "robots.txt nao e texto (ex.: HTML); avaliacao manual necessaria", "parser": None})
        elif st in (404, 410):
            rp.parse([])
            info.update({"disponivel": False, "regras_aplicaveis": False, "parser": rp, "observacao": "sem robots.txt (404/410)"})
        else:
            # 401/403/5xx/falha: conservador -> nao acessar caminhos de conteudo
            info.update({"disponivel": None, "parser": None, "observacao": "robots.txt indisponivel; caminhos de conteudo nao consultados"})
        self.robots[host] = info
        return info

    def executar(self, grupo: str, execution_id: str, repositorio: str, commit_sha: str) -> dict[str, Any]:
        if grupo not in GRUPOS_VALIDOS:
            raise ErroDiagnostico(f"grupo invalido {grupo!r}; validos: {list(GRUPOS_VALIDOS)}")
        inicio = self.agora()
        fontes = self.config.grupos[grupo]
        por_fonte: dict[str, list[EndpointCandidato]] = {}
        for e in self.config.endpoints:
            por_fonte.setdefault(e.source_id, []).append(e)
        resultados = []
        for sid in fontes:
            candidatos = por_fonte.get(sid, [])
            res_fonte: dict[str, Any] = {"source_id": sid, "endpoints": []}
            if not candidatos:
                res_fonte["classe"] = Classe.NAO_CONSULTADO.value
                res_fonte["motivo"] = "sem_endpoint_candidato"
            for e in candidatos:
                res_fonte["endpoints"].append(self._diagnosticar_endpoint(e))
            consultados = [x for x in res_fonte["endpoints"] if x["classe"] != Classe.NAO_CONSULTADO.value and x["classe"] != Classe.BLOQUEADO_ROBOTS.value]
            res_fonte["consultada"] = bool(consultados)
            resultados.append(res_fonte)
        fim = self.agora()
        todos = [ep for r in resultados for ep in r["endpoints"]]
        confirmados = [ep for ep in todos if ep.get("tecnicamente_confirmado")]
        tentados = [ep for ep in todos if ep["classe"] not in (Classe.NAO_CONSULTADO.value, Classe.BLOQUEADO_ROBOTS.value)]
        com_http = [ep for ep in todos if ep.get("status_http") is not None]
        robots_http = [i for i in self.robots.values() if i.get("status_http") is not None]
        if self.tentativas and not com_http and not robots_http:
            self.erros.append(
                "Falha total de conectividade: nenhuma requisicao recebeu resposta HTTP "
                "(verificar DNS/rede do executor; nao indica inexistencia das fontes)."
            )
        relatorio = {
            "schema_version": SCHEMA_VERSION,
            "execution_id": execution_id,
            "repository": repositorio,
            "commit_sha": commit_sha,
            "started_at": _horarios(inicio),
            "finished_at": _horarios(fim),
            "grupo": grupo,
            "ambiente": _ambiente(),
            "limites": dataclasses.asdict(self.config.limites),
            "contagens": {
                "fontes_previstas": len(fontes),
                "fontes_consultadas": sum(1 for r in resultados if r["consultada"]),
                "fontes_nao_consultadas": sum(1 for r in resultados if not r["consultada"]),
                "endpoints_candidatos": len(todos),
                "endpoints_tecnicamente_confirmados": len(confirmados),
                "endpoints_tentados": len(tentados),
                "endpoints_com_resposta_http": len(com_http),
                "requisicoes_realizadas": sum(self.cliente.contagem.values()),
                "tentativas_de_requisicao": self.tentativas,
            },
            "robots": {h: {k: v for k, v in info.items() if k != "parser"} for h, info in sorted(self.robots.items())},
            "resultados": resultados,
            "erros": self.erros,
            "limitacoes": [
                "Diagnostico tecnico pontual; nao comprova estabilidade nem autorizacao de uso.",
                "Redirecionamentos sao registrados e nao seguidos.",
                "robots.txt nao e autorizacao juridica; termos de uso exigem avaliacao humana.",
                "'tecnicamente_confirmado' significa resposta 200 no formato esperado; NAO habilita a fonte.",
            ],
            "recomendacoes": _recomendacoes(resultados),
        }
        validar_relatorio(relatorio)
        return relatorio

    def _diagnosticar_endpoint(self, e: EndpointCandidato) -> dict[str, Any]:
        base = {"url": redigir_url(e.url), "tipo": e.tipo, "proveniencia": e.proveniencia, "estado_configurado": e.estado,
                "tecnicamente_confirmado": False}
        motivo = self.cliente.pode_consultar(e.host)
        if motivo:
            return {**base, "classe": Classe.NAO_CONSULTADO.value, "motivo": motivo}
        robots = self._robots(e.host)
        parser = robots.get("parser")
        if parser is None:
            return {**base, "classe": Classe.NAO_CONSULTADO.value, "motivo": "robots_indisponivel_ou_nao_avaliavel"}
        if not parser.can_fetch(self.config.user_agent, e.url):
            return {**base, "classe": Classe.BLOQUEADO_ROBOTS.value, "motivo": "robots.txt proibe o caminho para este agente"}
        motivo = self.cliente.pode_consultar(e.host)
        if motivo:
            return {**base, "classe": Classe.NAO_CONSULTADO.value, "motivo": motivo}
        reg = self._requisitar(e.url)
        corpo = reg.pop("_corpo", None)
        resultado = {**base, **{k: v for k, v in reg.items() if k != "url"}}
        if corpo is None or reg.get("status_http") != 200:
            return resultado
        formato = detectar_formato(corpo, reg.get("content_type"))
        resultado["formato_detectado"] = formato
        if e.tipo in TIPOS_FEED:
            if formato != "xml":
                resultado["classe"] = Classe.FORMATO_INESPERADO.value
                resultado["inspecao"] = {"motivo": f"esperado feed XML, recebido {formato}"}
                if formato == "html":
                    h = inspecionar_html(corpo, e.url, self.cliente.hosts)
                    resultado["inspecao"].update({"indicio_captcha": h.get("indicio_captcha"), "indicio_autenticacao": h.get("indicio_autenticacao")})
                return resultado
            try:
                feed = inspecionar_feed(corpo, self.config.limites)
            except XmlInseguro as exc:
                resultado["classe"] = Classe.RESPOSTA_INVALIDA.value
                resultado["inspecao"] = {"motivo": f"XML recusado por seguranca: {exc}"}
                return resultado
            except XmlInvalido as exc:
                resultado["classe"] = Classe.RESPOSTA_INVALIDA.value
                resultado["inspecao"] = {"motivo": str(exc)}
                return resultado
            resultado["inspecao"] = feed
            if not feed["formato"].startswith(("rss", "atom")):
                resultado["classe"] = Classe.FORMATO_INESPERADO.value
            elif feed["total_itens"] > 0:
                resultado["tecnicamente_confirmado"] = True
        else:
            if formato != "html":
                resultado["classe"] = Classe.FORMATO_INESPERADO.value
                resultado["inspecao"] = {"motivo": f"esperado HTML, recebido {formato}"}
                return resultado
            h = inspecionar_html(corpo, e.url, self.cliente.hosts)
            resultado["inspecao"] = h
            if not h.get("indicio_captcha") and not h.get("indicio_autenticacao"):
                resultado["tecnicamente_confirmado"] = True
        return resultado


def _ambiente() -> dict[str, Any]:
    return {
        "github_actions": os.environ.get("GITHUB_ACTIONS") == "true",
        "runner_os": os.environ.get("RUNNER_OS") or sys.platform,
        "python": sys.version.split()[0],
    }


def _recomendacoes(resultados: list[dict[str, Any]]) -> list[str]:
    rec = []
    for r in resultados:
        for ep in r["endpoints"]:
            if ep.get("tecnicamente_confirmado") and ep["tipo"] in TIPOS_FEED:
                rec.append(f"{r['source_id']}: feed respondeu no formato esperado; avaliar termos de uso antes de qualquer habilitacao.")
            if ep.get("redirecionamento", {}).get("destino"):
                rec.append(f"{r['source_id']}: redirecionamento registrado; avaliar inclusao manual do destino na allowlist.")
            for alt in (ep.get("inspecao") or {}).get("alternates_rss_atom", []) if isinstance(ep.get("inspecao"), dict) else []:
                rec.append(f"{r['source_id']}: feed anunciado em link rel=alternate ({alt['url']}); registrar como candidato para proxima rodada.")
    return rec[:100]


# --------------------------------------------------------------------------
# Validacao e serializacao dos relatorios
# --------------------------------------------------------------------------

_CHAVES_PROIBIDAS = {"_corpo", "corpo", "html", "xml", "cookie", "set-cookie", "authorization", "titulo", "descricao_texto"}


def validar_relatorio(rel: Mapping[str, Any]) -> None:
    """Validacao estrutural do JSON (schema versionado)."""
    obrig = {"schema_version": str, "execution_id": str, "repository": str, "commit_sha": str, "started_at": dict,
             "finished_at": dict, "grupo": str, "ambiente": dict, "limites": dict, "contagens": dict, "robots": dict,
             "resultados": list, "erros": list, "limitacoes": list, "recomendacoes": list}
    for k, t in obrig.items():
        if not isinstance(rel.get(k), t):
            raise ErroDiagnostico(f"relatorio: campo {k!r} ausente ou de tipo invalido")
    if rel["schema_version"] != SCHEMA_VERSION:
        raise ErroDiagnostico("relatorio: schema_version inesperada")
    if rel["grupo"] not in GRUPOS_VALIDOS:
        raise ErroDiagnostico("relatorio: grupo invalido")
    c = rel["contagens"]
    res = rel["resultados"]
    eps = [e for r in res for e in r["endpoints"]]
    if c["fontes_previstas"] != len(res):
        raise ErroDiagnostico("relatorio: fontes_previstas inconsistente")
    if c["fontes_consultadas"] + c["fontes_nao_consultadas"] != c["fontes_previstas"]:
        raise ErroDiagnostico("relatorio: soma de fontes inconsistente")
    if c["endpoints_candidatos"] != len(eps):
        raise ErroDiagnostico("relatorio: endpoints_candidatos inconsistente")
    if c["endpoints_tecnicamente_confirmados"] != sum(1 for e in eps if e.get("tecnicamente_confirmado")):
        raise ErroDiagnostico("relatorio: confirmados inconsistente")
    classes = {x.value for x in Classe}
    for e in eps:
        if e.get("classe") not in classes:
            raise ErroDiagnostico(f"relatorio: classe invalida {e.get('classe')!r}")

    def varrer(obj: Any) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if str(k).lower() in _CHAVES_PROIBIDAS:
                    raise ErroDiagnostico(f"relatorio contem campo proibido {k!r}")
                varrer(v)
        elif isinstance(obj, list):
            for v in obj:
                varrer(v)
        elif isinstance(obj, (bytes, bytearray)):
            raise ErroDiagnostico("relatorio contem bytes (conteudo bruto)")
        elif isinstance(obj, str) and len(obj) > 2000:
            raise ErroDiagnostico("relatorio contem texto longo (possivel conteudo integral)")

    varrer(rel)
    json.dumps(rel)


def gerar_markdown(rel: Mapping[str, Any]) -> str:
    c = rel["contagens"]
    linhas = [
        "# Diagnostico de fontes (somente diagnostico; nenhuma fonte habilitada)",
        "",
        f"- Execucao: `{rel['execution_id']}` | grupo: `{rel['grupo']}`",
        f"- Repositorio: `{rel['repository']}` | commit: `{rel['commit_sha']}`",
        f"- Inicio: {rel['started_at']['utc']} UTC ({rel['started_at']['america_sao_paulo']})",
        f"- Fim: {rel['finished_at']['utc']} UTC",
        f"- Ambiente: {rel['ambiente']}",
        "",
        "| Fontes previstas | Consultadas | Nao consultadas | Endpoints candidatos | Tecnicamente confirmados | Requisicoes |",
        "|---|---|---|---|---|---|",
        f"| {c['fontes_previstas']} | {c['fontes_consultadas']} | {c['fontes_nao_consultadas']} | {c['endpoints_candidatos']} | {c['endpoints_tecnicamente_confirmados']} | {c['requisicoes_realizadas']} |",
        "",
        "## Resultados por endpoint",
        "",
        "| Fonte | Tipo | URL | Classe | HTTP | Formato | Confirmado tecnicamente | Observacao |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rel["resultados"]:
        if not r["endpoints"]:
            linhas.append(f"| {r['source_id']} | — | — | {r.get('classe', '')} | — | — | nao | {r.get('motivo', '')} |")
        for e in r["endpoints"]:
            obs = e.get("motivo") or e.get("detalhe") or ""
            if e.get("redirecionamento"):
                obs = f"redireciona para {e['redirecionamento']['destino']} (nao seguido)"
            insp = e.get("inspecao") if isinstance(e.get("inspecao"), dict) else {}
            fmt = insp.get("formato") or e.get("formato_detectado") or ""
            if insp.get("total_itens") is not None:
                fmt += f" ({insp['total_itens']} itens)"
            linhas.append(
                f"| {r['source_id']} | {e['tipo']} | {e['url']} | {e['classe']} | {e.get('status_http') or '—'} | {fmt or '—'} | {'sim' if e.get('tecnicamente_confirmado') else 'nao'} | {str(obs).replace('|', '/')} |"
            )
    linhas += ["", "## robots.txt", "", "| Host | HTTP | Disponivel | Observacao |", "|---|---|---|---|"]
    for h, info in rel["robots"].items():
        linhas.append(f"| {h} | {info.get('status_http') or '—'} | {info.get('disponivel')} | {info.get('observacao') or info.get('motivo') or ''} |")
    linhas += ["", "## Limitacoes", ""] + [f"- {x}" for x in rel["limitacoes"]]
    linhas += ["", "## Recomendacoes", ""] + ([f"- {x}" for x in rel["recomendacoes"]] or ["- (nenhuma)"])
    if rel["erros"]:
        linhas += ["", "## Erros", ""] + [f"- {x}" for x in rel["erros"]]
    return "\n".join(linhas) + "\n"


def gravar_relatorios(rel: Mapping[str, Any], saida: Path) -> tuple[Path, Path]:
    validar_relatorio(rel)
    saida.mkdir(parents=True, exist_ok=True)
    pj = saida / "diagnostico_fontes.json"
    pm = saida / "diagnostico_fontes.md"
    pj.write_text(json.dumps(rel, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pm.write_text(gerar_markdown(rel), encoding="utf-8")
    return pj, pm


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _fontes_cadastradas() -> tuple[str, ...]:
    from briefing.configuracao import carregar_configuracao

    return tuple(carregar_configuracao(RAIZ / "config").fontes)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Diagnostico seguro de fontes (sem coleta).")
    ap.add_argument("--grupo", choices=GRUPOS_VALIDOS)
    ap.add_argument("--saida", type=Path)
    ap.add_argument("--config", type=Path, default=CONFIG_PADRAO)
    ap.add_argument("--validar-config", action="store_true", help="apenas valida a configuracao (sem rede)")
    a = ap.parse_args(argv)
    try:
        cfg = carregar_config_diagnostico(a.config, _fontes_cadastradas())
        if a.validar_config:
            print(f"OK: {len(cfg.endpoints)} endpoints candidatos, {len(cfg.hosts_autorizados)} hosts autorizados, grupos {list(cfg.grupos)}")
            return 0
        if a.saida is None:
            raise ErroDiagnostico("--saida e obrigatorio para executar o diagnostico")
        grupo = a.grupo or cfg.grupo_padrao
        cliente = ClienteSeguro(cfg.hosts_autorizados, cfg.limites, cfg.user_agent)
        execution_id = (
            f"gha-{os.environ['GITHUB_RUN_ID']}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"
            if os.environ.get("GITHUB_RUN_ID", "").isdigit() else f"local-{uuid.uuid4().hex[:12]}"
        )
        rel = Diagnostico(cfg, cliente).executar(
            grupo,
            execution_id,
            os.environ.get("GITHUB_REPOSITORY", "local"),
            os.environ.get("GITHUB_SHA", "desconhecido"),
        )
        pj, pm = gravar_relatorios(rel, a.saida)
    except ErroDiagnostico as exc:
        print(f"FALHA (configuracao/seguranca/relatorio): {exc}", file=sys.stderr)
        return 2
    c = rel["contagens"]
    print(f"Relatorios: {pj} e {pm}")
    print(f"Fontes previstas={c['fontes_previstas']} consultadas={c['fontes_consultadas']} "
          f"endpoints={c['endpoints_candidatos']} tecnicamente_confirmados={c['endpoints_tecnicamente_confirmados']} "
          f"requisicoes={c['requisicoes_realizadas']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
