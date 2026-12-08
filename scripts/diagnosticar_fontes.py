"""Diagnostico operacional SEGURO de fontes jornalisticas (Fases 1B.1A e 1B.1A.1).

Ferramenta temporaria, exclusivamente diagnostica: verifica conectividade,
DNS, TLS, status HTTP, redirecionamentos (sem segui-los), formato das
respostas, metadados temporais de feeds e robots.txt de destinos
PREVIAMENTE autorizados em ``config/diagnostico_fontes.yaml``.

NAO coleta noticias, NAO persiste conteudo integral, NAO habilita fontes,
NAO publica nada e NAO aceita URLs arbitrarias.

Somente biblioteca padrao (+ PyYAML e o pacote ``briefing`` ja existentes).

Seguranca (resumo):
- somente https, porta 443, hosts da allowlist, sem credenciais na URL;
- resolucao DNS UNICA por requisicao, executada em processo auxiliar com
  codigo fixo e encerrado (kill + wait) se o prazo vencer; TODOS os IPs
  resolvidos precisam ser publicos;
- conexao TCP aberta para o IP literal ja validado (sem nova resolucao, o que
  neutraliza DNS rebinding); IP do par conferido apos conectar;
- TLS com verificacao de certificado e de hostname (SNI = host autorizado);
- prazo ABSOLUTO por requisicao (DNS, conexao, TLS, envio, cabecalhos, corpo)
  e orcamento GLOBAL com reserva para relatorios;
- redirecionamentos apenas registrados, nunca seguidos;
- limites de bytes recebidos e descomprimidos; XML com expat endurecido;
- todo texto externo e sanitizado e truncado antes de persistir; Markdown
  inerte (escape + URLs "desarmadas").

Uso:
    python scripts/diagnosticar_fontes.py --grupo florestal --saida DIR
    python scripts/diagnosticar_fontes.py --validar-config
    python scripts/diagnosticar_fontes.py --validar-relatorio DIR
"""

from __future__ import annotations

import argparse
import dataclasses
import email.utils
import http.client
import io
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.robotparser
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from xml.parsers import expat
from zoneinfo import ZoneInfo

SCHEMA_VERSION = "2.0"
RAIZ = Path(__file__).resolve().parents[1]
CONFIG_PADRAO = RAIZ / "config" / "diagnostico_fontes.yaml"
FUSO_REFERENCIA = ZoneInfo("America/Sao_Paulo")
GRUPOS_ORIGINAIS = ("florestal", "oficial_brasileiro", "imprensa_nacional", "imprensa_internacional")
# Grupos complementares (Fase 1B.1B.1): selecionam ENDPOINTS especificos
# (campo grupo_complementar), nao fontes inteiras; cada um corresponde a um
# grupo original (complementar_<original>).
GRUPOS_COMPLEMENTARES = ("complementar_florestal", "complementar_oficial_brasileiro", "complementar_imprensa_nacional")
# Grupos de ampliacao (Fase 1B.1B.2B): somente endpoints de FONTES CANDIDATAS
# (config/fontes_candidatas.yaml), marcados com grupo_ampliacao. Nao entram em
# "completo", que permanece o conjunto historico das fontes operacionais.
# Os CINCO grupos de ampliacao ORIGINAIS (Fase 1B.1B.2B): evidencia documental
# (busca em dominio oficial).
GRUPOS_AMPLIACAO_ORIGINAIS = ("ampliacao_ia", "ampliacao_pesquisa_florestal", "ampliacao_aco_carvao",
                              "ampliacao_custos_infraestrutura", "ampliacao_clima")
# Grupo complementar DAS CANDIDATAS (Fase 1B.1B.2E): somente endpoints de
# fontes candidatas DESCOBERTOS (rel=alternate ou redirecionamento) em
# diagnostico anterior de um grupo de ampliacao original. Nao confundir com os
# GRUPOS_COMPLEMENTARES (campo grupo_complementar), exclusivos de fontes
# operacionais; candidatas nunca usam grupo_complementar.
GRUPO_AMPLIACAO_COMPLEMENTAR = "ampliacao_complementar"
GRUPOS_AMPLIACAO = GRUPOS_AMPLIACAO_ORIGINAIS + (GRUPO_AMPLIACAO_COMPLEMENTAR,)
GRUPOS_VALIDOS = GRUPOS_ORIGINAIS + ("completo",) + GRUPOS_COMPLEMENTARES + GRUPOS_AMPLIACAO
CANDIDATAS_PADRAO = RAIZ / "config" / "fontes_candidatas.yaml"
ORIGEM_OPERACIONAL = "operacional_cadastrada"
ORIGEM_CANDIDATA = "candidata_em_investigacao"
ORIGENS_CADASTRAIS = (ORIGEM_OPERACIONAL, ORIGEM_CANDIDATA)
PRIORIDADES = ("alta", "media", "baixa")
ORIGENS_EVIDENCIA = ("rel_alternate", "redirecionamento", "busca_documental")
ORIGENS_DESCOBERTA = ("rel_alternate", "redirecionamento")
TIPOS_ENDPOINT = ("pagina_html", "rss", "atom", "feed_desconhecido")
TIPOS_FEED = ("rss", "atom", "feed_desconhecido")
NATUREZAS = (
    "feed_jornalistico",
    "pagina_noticias",
    "pagina_institucional",
    "repositorio_cientifico",
    "documentacao_tecnica",
    "endpoint_descoberta",
    "natureza_desconhecida",
)
NATUREZAS_INADEQUADAS = ("repositorio_cientifico", "documentacao_tecnica")
PROVENIENCIAS = (
    "cadastro_fontes_yaml",
    "documentacao_oficial_via_busca",
    "hipotese_agregador_terceiro_dominio_oficial",
    "hipotese_padrao_url",
    "hipotese_dominio_alternativo_busca",
    "hipotese_conhecimento_previo",
    "descoberto_em_diagnostico_anterior",
)
ESTADOS_EXECUCAO = (
    "em_andamento",
    "completo",
    "parcial_orcamento_esgotado",
    "parcial_falha_infraestrutura",
    "parcial_interrompido",
    "falha_configuracao",
)
AUTORIZACAO = "pendente_avaliacao_humana"
HABILITACAO = "nao_habilitada"

# Limites de texto externo persistido (caracteres, apos sanitizacao).
LIM_URL = 512
LIM_CURTO = 128
LIM_DATA = 64
LIM_DETALHE = 300

_PARAMS_SENSIVEIS = re.compile(
    r"(token|key|apikey|api_key|secret|senha|password|passwd|auth|sig|signature|session|sessao|code|credential)", re.I
)


# --------------------------------------------------------------------------
# Erros
# --------------------------------------------------------------------------


class ErroDiagnostico(Exception):
    """Erro de configuracao/seguranca/relatorio: falha explicita (exit 2)."""


class ErroSeguranca(ErroDiagnostico):
    """Destino recusado por politica de seguranca."""


class ErroPersistencia(Exception):
    """Falha ao gravar relatorio/checkpoint (infraestrutura; exit 1)."""


class OrcamentoEsgotado(Exception):
    """Sem tempo suficiente no orcamento global: encerramento controlado."""


class Interrompido(Exception):
    """Sinal de encerramento recebido (ex.: SIGTERM)."""


class TimeoutDNS(TimeoutError):
    """Resolucao DNS nao concluida dentro do prazo."""


class LimiteExcedido(Exception):
    def __init__(self, tipo: str, motivo: str) -> None:
        if tipo not in ("resposta", "descompressao"):
            raise ValueError(tipo)
        super().__init__(motivo)
        self.tipo = tipo
        self.motivo = motivo


class ConteudoComprimidoInvalido(Exception):
    pass


class CodificacaoNaoSuportada(Exception):
    pass


class Classe(str, Enum):
    """Resultado TECNICO de uma requisicao (nao e autorizacao nem habilitacao)."""

    SUCESSO_HTTP = "sucesso_http"
    REDIRECIONAMENTO = "redirecionamento"
    ERRO_DNS = "erro_dns"
    TIMEOUT = "timeout"
    ERRO_TLS = "erro_tls"
    ERRO_CONEXAO = "erro_conexao"
    BLOQUEIO_ACESSO = "bloqueio_acesso"
    AUTENTICACAO_REQUERIDA = "autenticacao_requerida"
    RATE_LIMIT = "rate_limit"
    SERVICO_INDISPONIVEL = "servico_indisponivel"
    ENDPOINT_NAO_ENCONTRADO = "endpoint_nao_encontrado"
    ERRO_SERVIDOR = "erro_servidor"
    RESPOSTA_INVALIDA = "resposta_invalida"
    RESPOSTA_TRUNCADA = "resposta_truncada"
    LIMITE_RESPOSTA = "limite_resposta_excedido"
    LIMITE_DESCOMPRESSAO = "limite_descompressao_excedido"
    COMPRIMIDO_INVALIDO = "conteudo_comprimido_invalido"
    CODIFICACAO_NAO_SUPORTADA = "codificacao_nao_suportada"
    FORMATO_INESPERADO = "formato_inesperado"
    BLOQUEIO_SEGURANCA = "bloqueio_seguranca"
    BLOQUEADO_ROBOTS = "bloqueado_por_robots"
    FALHA_INFRAESTRUTURA = "falha_infraestrutura"
    NAO_CONSULTADO = "nao_consultado"


ACESSIBILIDADES = (
    "acessivel",
    "bloqueado_robots",
    "acesso_restrito",
    "autenticacao_requerida",
    "captcha_identificado",
    "rate_limit",
    "servico_indisponivel",
    "erro_dns",
    "erro_tls",
    "timeout",
    "erro_conexao",
    "redirecionamento",
    "endpoint_nao_encontrado",
    "erro_servidor",
    "bloqueio_seguranca",
    "limite_excedido",
    "resposta_invalida",
    "falha_infraestrutura",
    "nao_consultado",
)
VALIDADES = (
    "rss_valido_com_itens",
    "rss_valido_vazio",
    "atom_valido_com_itens",
    "atom_valido_vazio",
    "rdf_valido_com_itens",
    "rdf_valido_vazio",
    "html_valido",
    "formato_inesperado",
    "xml_invalido",
    "xml_recusado_seguranca",
    "nao_inspecionado",
)
VALIDADES_ESTRUTURAIS = (
    "rss_valido_com_itens", "rss_valido_vazio", "atom_valido_com_itens", "atom_valido_vazio",
    "rdf_valido_com_itens", "rdf_valido_vazio", "html_valido",
)
FEEDS_COM_ITENS = ("rss_valido_com_itens", "atom_valido_com_itens", "rdf_valido_com_itens")
UTILIDADES = ("observada", "provavel", "desconhecida", "inadequada")


# --------------------------------------------------------------------------
# Sanitizacao de texto externo
# --------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]")


def sanitizar_texto(valor: Any, limite: int) -> tuple[str | None, bool]:
    """Sanitiza texto NAO CONFIAVEL. Retorna (texto, truncado).

    Remove sequencias ANSI, caracteres de controle e de formatacao Unicode
    (inclusive controles bidirecionais e larguras zero); quebras de linha e
    tabulacoes viram espaco; espacos sao colapsados; trunca deterministicamente
    em ``limite`` caracteres.
    """
    if valor is None:
        return None, False
    s = _ANSI.sub("", str(valor))
    saida = []
    for ch in s:
        cat = unicodedata.category(ch)
        if ch in "\t\r\n" or cat in ("Zl", "Zp"):
            saida.append(" ")
        elif cat in ("Cc", "Cf", "Cs", "Co", "Cn"):
            continue
        else:
            saida.append(ch)
    s = " ".join("".join(saida).split())
    if len(s) > limite:
        return s[:limite], True
    return s, False


def campo_externo(valor: Any, limite: int) -> dict[str, Any] | None:
    texto, truncado = sanitizar_texto(valor, limite)
    if texto is None:
        return None
    return {"texto": texto, "truncado": truncado}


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


def url_externa(url: str | None) -> dict[str, Any] | None:
    """Representacao de URL EXTERNA para relatorio: redigida, sanitizada,
    truncada e marcada como inerte (nunca usada para nova requisicao)."""
    if url is None:
        return None
    texto, truncado = sanitizar_texto(redigir_url(url), LIM_URL)
    return {"texto": texto, "truncado": truncado, "inerte": True}


_MD_ESCAPAR = set("\\`*_{}[]()#+-.!|~@:=\"'$^")


def md_texto(valor: Any, limite: int = 1000) -> str:
    """Texto inerte para Markdown (GFM): sem links, imagens, HTML, codigo ou
    quebra de tabela. Escapa pontuacao relevante, usa entidades para & < >
    e desarma esquemas de URL e 'www.'."""
    texto, _ = sanitizar_texto(valor, limite)
    if texto is None:
        return "—"
    texto = re.sub(r"(?i)://", "[:]//", texto)
    texto = re.sub(r"(?i)\bwww\.", "www[.]", texto)
    saida = []
    for ch in texto:
        if ch == "&":
            saida.append("&amp;")
        elif ch == "<":
            saida.append("&lt;")
        elif ch == ">":
            saida.append("&gt;")
        elif ch in _MD_ESCAPAR:
            saida.append("\\" + ch)
        else:
            saida.append(ch)
    return "".join(saida)


def md_url(url_ou_campo: Any) -> str:
    """URL inerte: pontos e '@' desarmados alem do escape de md_texto."""
    if isinstance(url_ou_campo, dict):
        texto = url_ou_campo.get("texto")
        sufixo = " (truncado)" if url_ou_campo.get("truncado") else ""
    else:
        texto, sufixo = url_ou_campo, ""
    if texto is None:
        return "—"
    t, _ = sanitizar_texto(texto, LIM_URL)
    t = (t or "").replace(".", "[.]").replace("@", "[@]")
    return md_texto(t, LIM_URL * 2) + sufixo


def linha_log(valor: Any) -> str:
    """Linha segura para stdout/stderr: sanitizada e sem comandos de workflow."""
    texto, _ = sanitizar_texto(valor, 500)
    return "diagnostico: " + (texto or "").replace("::", ": :")


# --------------------------------------------------------------------------
# Politica de destinos (URL e IP)
# --------------------------------------------------------------------------

_METADADOS_NUVEM = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("169.254.170.2"),
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("fd00:ec2::254"),
}
_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def ip_e_publico(endereco: str) -> bool:
    """True somente para endereco global unicast (IPv4/IPv6)."""
    try:
        ip = ipaddress.ip_address(str(endereco).split("%", 1)[0])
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
        raise ErroSeguranca("URL malformada") from None
    if p.scheme != "https":
        raise ErroSeguranca(f"esquema nao permitido: {sanitizar_texto(p.scheme, 20)[0]!r}")
    if p.username is not None or p.password is not None or "@" in p.netloc:
        raise ErroSeguranca("credenciais na URL")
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
        raise ErroSeguranca(f"host nao autorizado: {sanitizar_texto(host, 80)[0]!r}")
    caminho = p.path or "/"
    if p.query:
        caminho += "?" + p.query
    return host, caminho


# --------------------------------------------------------------------------
# Leitura limitada e descompressao
# --------------------------------------------------------------------------


def ler_limitado(ler: Callable[[int], bytes], max_bytes: int, prazo: float | None = None,
                 relogio: Callable[[], float] = time.monotonic) -> bytes:
    partes, total = [], 0
    while True:
        if prazo is not None and relogio() >= prazo:
            raise TimeoutError("prazo da requisicao esgotado durante a leitura do corpo")
        bloco = ler(65536)
        if not bloco:
            break
        total += len(bloco)
        if total > max_bytes:
            raise LimiteExcedido("resposta", f"resposta excede {max_bytes} bytes")
        partes.append(bloco)
    return b"".join(partes)


def descomprimir(corpo: bytes, codificacao: str | None, max_bytes: int) -> bytes:
    """gzip (inclusive membros concatenados) ou deflate (zlib ou bruto),
    com limite de saida; distingue limite, conteudo invalido e codificacao
    nao suportada."""
    cod = (codificacao or "identity").strip().lower()
    if cod in ("identity", ""):
        return corpo
    if cod == "gzip":
        saida = bytearray()
        restante = corpo
        while restante:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            try:
                saida += d.decompress(restante, max_bytes + 1 - len(saida))
            except zlib.error:
                raise ConteudoComprimidoInvalido("gzip invalido") from None
            if len(saida) > max_bytes or d.unconsumed_tail:
                raise LimiteExcedido("descompressao", f"conteudo descomprimido excede {max_bytes} bytes")
            if not d.eof:
                raise ConteudoComprimidoInvalido("gzip truncado")
            restante = d.unused_data.lstrip(b"\x00")
        return bytes(saida)
    if cod == "deflate":
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            d = zlib.decompressobj(wbits)
            try:
                saida = d.decompress(corpo, max_bytes + 1)
            except zlib.error:
                continue
            if len(saida) > max_bytes or d.unconsumed_tail:
                raise LimiteExcedido("descompressao", f"conteudo descomprimido excede {max_bytes} bytes")
            if not d.eof:
                raise ConteudoComprimidoInvalido("deflate truncado")
            return saida
        raise ConteudoComprimidoInvalido("deflate invalido")
    raise CodificacaoNaoSuportada(f"content-encoding nao suportado: {sanitizar_texto(cod, 40)[0]!r}")


# --------------------------------------------------------------------------
# Limites e orcamento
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
    orcamento_total_s: float = 660.0
    reserva_relatorios_s: float = 60.0
    marco_final_job_s: float = 780.0
    tempo_minimo_requisicao_s: float = 3.0

    def __post_init__(self) -> None:
        for f in dataclasses.fields(self):
            v = getattr(self, f.name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
                raise ErroDiagnostico(f"limite invalido {f.name}={v!r}")
        if self.max_requisicoes_por_host > 6 or self.max_bytes_resposta > 2 * 1024 * 1024:
            raise ErroDiagnostico("limites acima do teto conservador desta fase")
        if self.max_bytes_descomprimidos > 2 * 1024 * 1024:
            raise ErroDiagnostico("limite de descompressao acima do teto conservador")
        if self.intervalo_min_host_s < 2.0:
            raise ErroDiagnostico("intervalo minimo por host deve ser >= 2 s")
        if self.timeout_total_requisicao_s > 20.0 or self.timeout_conexao_s > 5.0 or self.timeout_leitura_s > 10.0:
            raise ErroDiagnostico("timeouts acima do teto conservador desta fase")
        if self.orcamento_total_s > 660.0 or self.marco_final_job_s > 780.0:
            raise ErroDiagnostico("orcamento acima do teto (11 min de script; marco 13 min do job)")
        if not (30.0 <= self.reserva_relatorios_s < self.orcamento_total_s):
            raise ErroDiagnostico("reserva_relatorios_s deve ser >= 30 s e menor que o orcamento")
        if self.tempo_minimo_requisicao_s > self.timeout_total_requisicao_s:
            raise ErroDiagnostico("tempo_minimo_requisicao_s maior que o timeout total")


class Orcamento:
    """Orcamento global em relogio monotonico.

    ``prazo_requisicoes`` = ``prazo_final`` - reserva para relatorios. Nenhuma
    requisicao (nem pausa entre requisicoes) comeca se nao couber antes de
    ``prazo_requisicoes``.
    """

    def __init__(self, prazo_requisicoes: float, prazo_final: float, relogio: Callable[[], float] = time.monotonic,
                 detalhes: dict[str, Any] | None = None) -> None:
        self.prazo_requisicoes = prazo_requisicoes
        self.prazo_final = prazo_final
        self.relogio = relogio
        self.detalhes = detalhes or {}

    @classmethod
    def criar(cls, limites: Limites, relogio: Callable[[], float] = time.monotonic,
              agora_epoch: float | None = None, inicio_job_epoch: float | None = None) -> "Orcamento":
        total = limites.orcamento_total_s
        decorrido_job = None
        if inicio_job_epoch is not None and agora_epoch is not None:
            decorrido_job = max(0.0, agora_epoch - inicio_job_epoch)
            total = min(total, limites.marco_final_job_s - decorrido_job)
        total = max(0.0, total)
        inicio = relogio()
        prazo_final = inicio + total
        detalhes = {
            "orcamento_total_s": round(total, 1),
            "reserva_relatorios_s": limites.reserva_relatorios_s,
            "decorrido_no_job_ao_iniciar_s": None if decorrido_job is None else round(decorrido_job, 1),
            "marco_final_job_s": limites.marco_final_job_s,
        }
        return cls(prazo_final - limites.reserva_relatorios_s, prazo_final, relogio, detalhes)

    def restante_requisicoes(self) -> float:
        return self.prazo_requisicoes - self.relogio()

    def exigir(self, segundos: float, motivo: str) -> None:
        if self.restante_requisicoes() < segundos:
            raise OrcamentoEsgotado(motivo)


# --------------------------------------------------------------------------
# DNS com prazo (processo auxiliar)
# --------------------------------------------------------------------------

# Codigo FIXO executado no processo auxiliar; o unico parametro e o host,
# validado pela expressao _HOST_RE e passado como argv (sem shell).
_CODIGO_DNS = (
    "import json, socket, sys\n"
    "infos = socket.getaddrinfo(sys.argv[1], 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)\n"
    "print(json.dumps(sorted({i[4][0] for i in infos})))\n"
)


def resolver_com_prazo(host: str, timeout: float, *, codigo: str = _CODIGO_DNS,
                       executavel: str | None = None) -> list[str]:
    """Resolve ``host`` em processo auxiliar e o ENCERRA ao fim do prazo.

    ``socket.getaddrinfo`` nao tem timeout e uma thread bloqueada nao pode ser
    cancelada; por isso a resolucao roda em ``python -I -c <codigo fixo>``.
    Se o prazo vencer: ``kill()`` + ``communicate()`` (reaping), sem orfaos.
    A conexao posterior usa o IP literal (sem segunda resolucao).
    """
    if not isinstance(host, str) or not _HOST_RE.match(host):
        raise ErroSeguranca("host invalido para resolucao")
    if timeout <= 0:
        raise TimeoutDNS("prazo esgotado antes da resolucao DNS")
    proc = subprocess.Popen(
        [executavel or sys.executable, "-I", "-c", codigo, host],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        saida, erro = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate(timeout=10)
        raise TimeoutDNS(f"resolucao DNS excedeu {timeout:.1f} s") from None
    finally:
        if proc.poll() is None:  # pragma: no cover - defensivo
            proc.kill()
            proc.wait(timeout=10)
    if proc.returncode != 0:
        raise socket.gaierror("falha na resolucao DNS")
    try:
        ips = json.loads(saida.decode("ascii", errors="strict"))
    except (ValueError, UnicodeDecodeError):
        raise socket.gaierror("resposta de resolucao invalida") from None
    if not isinstance(ips, list) or not all(isinstance(i, str) and len(i) <= 64 for i in ips):
        raise socket.gaierror("resposta de resolucao invalida")
    return ips


# --------------------------------------------------------------------------
# Cliente HTTP seguro (stdlib) com prazo absoluto
# --------------------------------------------------------------------------


@dataclass
class Resposta:
    status: int
    cabecalhos: dict[str, str]
    corpo: bytes


def contexto_tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:  # pragma: no cover
        raise ErroSeguranca("contexto TLS sem verificacao")
    return ctx


class _SocketComPrazo:
    """Envoltorio de socket que aplica PRAZO ABSOLUTO a cada operacao.

    Antes de cada envio/recebimento recalcula o tempo restante e ajusta o
    timeout para ``min(timeout_operacao, restante)``; sem tempo, levanta
    TimeoutError. Usado por ``http.client`` (cabecalhos e corpo passam por
    ``makefile`` -> ``recv_into``), um servidor que envia poucos bytes por vez
    nao consegue prolongar a requisicao alem do prazo.
    """

    def __init__(self, sock: Any, prazo: float, relogio: Callable[[], float], timeout_operacao: float) -> None:
        self._sock = sock
        self._prazo = prazo
        self._relogio = relogio
        self._timeout_op = timeout_operacao
        self._refs_io = 0
        self._fechado = False

    def _ajustar(self) -> None:
        restante = self._prazo - self._relogio()
        if restante <= 0:
            raise TimeoutError("prazo da requisicao esgotado")
        self._sock.settimeout(min(self._timeout_op, restante))

    def recv_into(self, buffer: Any, nbytes: int = 0, flags: int = 0) -> int:
        self._ajustar()
        return self._sock.recv_into(buffer, nbytes, flags)

    def recv(self, n: int, flags: int = 0) -> bytes:
        self._ajustar()
        return self._sock.recv(n, flags)

    def sendall(self, dados: bytes, flags: int = 0) -> None:
        self._ajustar()
        self._sock.sendall(dados, flags)

    def makefile(self, mode: str = "rb", buffering: int | None = None, **_kw: Any) -> io.BufferedReader:
        if mode != "rb":
            raise ValueError("somente leitura binaria")
        self._refs_io += 1
        return io.BufferedReader(socket.SocketIO(self, "rb"))  # type: ignore[arg-type]

    def _decref_socketios(self) -> None:
        self._refs_io -= 1
        if self._fechado and self._refs_io <= 0:
            self._sock.close()

    def fileno(self) -> int:
        return self._sock.fileno()

    def settimeout(self, _t: Any) -> None:  # o prazo e controlado internamente
        return None

    def close(self) -> None:
        self._fechado = True
        if self._refs_io <= 0:
            self._sock.close()


class _ConexaoFixada(http.client.HTTPSConnection):
    """HTTPSConnection que conecta ao IP JA VALIDADO, dentro do prazo absoluto.

    SNI, verificacao de certificado e cabecalho Host usam o hostname
    autorizado. Conexao TCP com ``min(5 s, restante)``; handshake TLS com
    ``min(10 s, restante)`` (o handshake do CPython usa prazo unico para a
    operacao inteira); envio, cabecalhos e corpo passam por _SocketComPrazo.
    """

    def __init__(self, host: str, ip: str, limites: Limites, contexto: ssl.SSLContext, prazo: float,
                 relogio: Callable[[], float] = time.monotonic) -> None:
        super().__init__(host, 443, timeout=limites.timeout_conexao_s, context=contexto)
        self._ip = ip
        self._limites = limites
        self._ctx = contexto
        self._prazo = prazo
        self._relogio = relogio

    def _restante(self) -> float:
        restante = self._prazo - self._relogio()
        if restante <= 0:
            raise TimeoutError("prazo da requisicao esgotado")
        return restante

    def connect(self) -> None:  # noqa: D401
        sock = socket.create_connection((self._ip, 443), timeout=min(self._limites.timeout_conexao_s, self._restante()))
        try:
            par = sock.getpeername()[0]
            if ipaddress.ip_address(str(par).split("%", 1)[0]) != ipaddress.ip_address(self._ip):
                raise ErroSeguranca("IP conectado difere do IP validado")
            sock.settimeout(min(self._limites.timeout_leitura_s, self._restante()))
            tls = self._ctx.wrap_socket(sock, server_hostname=self.host, do_handshake_on_connect=False)
            tls.do_handshake()
            self.sock = _SocketComPrazo(tls, self._prazo, self._relogio, self._limites.timeout_leitura_s)
        except BaseException:
            sock.close()
            raise


def _abrir_conexao_padrao(host: str, ip: str, limites: Limites, prazo: float, relogio: Callable[[], float]) -> Any:
    return _ConexaoFixada(host, ip, limites, contexto_tls(), prazo, relogio)


def escolher_ip(ips: Iterable[str]) -> str:
    """Prefere IPv4 (runners hospedados podem nao ter saida IPv6); ordem estavel."""
    return sorted(ips, key=lambda x: (ipaddress.ip_address(x.split("%", 1)[0]).version, x))[0]


def interpretar_retry_after(valor: str | None, agora_epoch: float) -> dict[str, Any]:
    """Classifica Retry-After: segundos, data HTTP, invalido ou ausente."""
    if valor is None:
        return {"tipo": "ausente", "segundos": None, "valor": None}
    bruto = campo_externo(valor, LIM_DATA)
    v = valor.strip()
    if re.fullmatch(r"\d{1,9}", v):
        return {"tipo": "segundos", "segundos": int(v), "valor": bruto}
    try:
        dt = email.utils.parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is not None and dt.tzinfo is not None:
        return {"tipo": "data_http", "segundos": max(0, int(dt.timestamp() - agora_epoch)), "valor": bruto}
    return {"tipo": "invalido", "segundos": None, "valor": bruto}


class ClienteSeguro:
    """Cliente diagnostico: um GET por vez, sem seguir redirecionamentos,
    sem retry, com prazo absoluto por requisicao e orcamento global."""

    def __init__(
        self,
        hosts_autorizados: Iterable[str],
        limites: Limites,
        user_agent: str,
        *,
        orcamento: Orcamento | None = None,
        resolver: Callable[[str, float], list[str]] = resolver_com_prazo,
        abrir_conexao: Callable[..., Any] = _abrir_conexao_padrao,
        relogio: Callable[[], float] = time.monotonic,
        dormir: Callable[[float], None] = time.sleep,
        agora_epoch: Callable[[], float] = time.time,
    ) -> None:
        self.hosts = frozenset(h.lower() for h in hosts_autorizados)
        self.limites = limites
        self.user_agent = user_agent
        self._relogio = relogio
        self.orcamento = orcamento or Orcamento(relogio() + 10**9, relogio() + 10**9, relogio)
        self._resolver = resolver
        self._abrir = abrir_conexao
        self._dormir = dormir
        self.agora_epoch = agora_epoch
        self._ultimo: dict[str, float] = {}
        self._intervalo: dict[str, float] = {}
        self.contagem: dict[str, int] = {}
        self.bloqueios: dict[str, str] = {}
        self.retry_after: dict[str, dict[str, Any]] = {}
        self.ultima_etapa: str | None = None

    def pode_consultar(self, host: str) -> str | None:
        """None se pode; senao, motivo de nao consulta."""
        if host in self.bloqueios:
            return self.bloqueios[host]
        if self.contagem.get(host, 0) >= self.limites.max_requisicoes_por_host:
            return "limite_de_requisicoes_por_host"
        return None

    def bloquear(self, host: str, motivo: str) -> None:
        self.bloqueios.setdefault(host, motivo)

    def definir_intervalo(self, host: str, segundos: float) -> None:
        self._intervalo[host] = max(self.limites.intervalo_min_host_s, float(segundos))

    def intervalo(self, host: str) -> float:
        return self._intervalo.get(host, self.limites.intervalo_min_host_s)

    def obter(self, url: str) -> tuple[Resposta, str]:
        """Executa um GET seguro dentro do prazo. Retorna (Resposta, ip).

        Levanta ErroSeguranca, OrcamentoEsgotado, TimeoutError/TimeoutDNS,
        socket.gaierror, ssl.SSLError, OSError, LimiteExcedido,
        ConteudoComprimidoInvalido, CodificacaoNaoSuportada ou
        http.client.HTTPException; quem chama classifica.
        """
        self.ultima_etapa = "validacao"
        host, caminho = validar_url_destino(url, self.hosts)
        motivo = self.pode_consultar(host)
        if motivo:
            raise ErroSeguranca(f"consulta nao permitida: {motivo}")
        minimo = self.limites.tempo_minimo_requisicao_s
        ultimo = self._ultimo.get(host)
        if ultimo is not None:
            espera = self.intervalo(host) - (self._relogio() - ultimo)
            if espera > 0:
                self.ultima_etapa = "intervalo"
                self.orcamento.exigir(espera + minimo, "intervalo entre requisicoes excede o orcamento restante")
                self._dormir(espera)
        self.orcamento.exigir(minimo, "tempo insuficiente no orcamento para nova requisicao")
        prazo = self._relogio() + min(self.limites.timeout_total_requisicao_s, self.orcamento.restante_requisicoes())
        self.contagem[host] = self.contagem.get(host, 0) + 1
        self._ultimo[host] = self._relogio()

        self.ultima_etapa = "dns"
        ips = self._resolver(host, prazo - self._relogio())
        if not ips:
            raise socket.gaierror("sem enderecos")
        nao_publicos = [ip for ip in ips if not ip_e_publico(ip)]
        if nao_publicos:
            raise ErroSeguranca(f"host resolve para endereco nao publico ({len(nao_publicos)} de {len(ips)})")
        ip = escolher_ip(ips)
        if self._relogio() >= prazo:
            raise TimeoutError("prazo esgotado apos a resolucao DNS")

        self.ultima_etapa = "conexao_tls"
        conexao = self._abrir(host, ip, self.limites, prazo, self._relogio)
        resp = None
        try:
            conexao.connect()
            self.ultima_etapa = "envio"
            conexao.request(
                "GET",
                caminho,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, text/html;q=0.8, text/plain;q=0.5, */*;q=0.1",
                    "Accept-Encoding": "gzip, deflate, identity",
                    "Connection": "close",
                },
            )
            self.ultima_etapa = "cabecalhos"
            resp = conexao.getresponse()
            cabecalhos = {k.lower(): v for k, v in resp.getheaders()}
            tamanho_declarado = cabecalhos.get("content-length")
            if tamanho_declarado and tamanho_declarado.isdigit() and int(tamanho_declarado) > self.limites.max_bytes_resposta:
                raise LimiteExcedido("resposta", "content-length excede o limite")
            self.ultima_etapa = "corpo"
            bruto = ler_limitado(resp.read, self.limites.max_bytes_resposta, prazo, self._relogio)
            self.ultima_etapa = "descompressao"
            corpo = descomprimir(bruto, cabecalhos.get("content-encoding"), self.limites.max_bytes_descomprimidos)
            if resp.status == 429 or (resp.status == 503 and "retry-after" in cabecalhos):
                info = interpretar_retry_after(cabecalhos.get("retry-after"), self.agora_epoch())
                self.retry_after[host] = info
                self.bloquear(host, "rate_limit_recebido_nesta_execucao" if resp.status == 429
                              else "servico_indisponivel_com_retry_after")
            self.ultima_etapa = "concluida"
            return Resposta(resp.status, cabecalhos, corpo), ip
        finally:
            for obj in (resp, conexao):
                try:
                    if obj is not None:
                        obj.close()
                except Exception:  # pragma: no cover - fechamento defensivo
                    pass


def classificar_excecao(exc: BaseException) -> Classe:
    if isinstance(exc, ErroSeguranca):
        return Classe.BLOQUEIO_SEGURANCA
    if isinstance(exc, LimiteExcedido):
        return Classe.LIMITE_RESPOSTA if exc.tipo == "resposta" else Classe.LIMITE_DESCOMPRESSAO
    if isinstance(exc, ConteudoComprimidoInvalido):
        return Classe.COMPRIMIDO_INVALIDO
    if isinstance(exc, CodificacaoNaoSuportada):
        return Classe.CODIFICACAO_NAO_SUPORTADA
    if isinstance(exc, http.client.IncompleteRead):
        return Classe.RESPOSTA_TRUNCADA
    if isinstance(exc, socket.gaierror):
        return Classe.ERRO_DNS
    if isinstance(exc, ssl.SSLError) or isinstance(exc, ssl.CertificateError):
        return Classe.ERRO_TLS
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return Classe.TIMEOUT
    if isinstance(exc, http.client.HTTPException):
        return Classe.RESPOSTA_INVALIDA
    if isinstance(exc, OSError):
        return Classe.ERRO_CONEXAO
    return Classe.FALHA_INFRAESTRUTURA


def classificar_status(status: int, cabecalhos: Mapping[str, str] | None = None) -> Classe:
    cab = cabecalhos or {}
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
    if status == 503 and "retry-after" in cab:
        return Classe.SERVICO_INDISPONIVEL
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
    if len(t) > LIM_DATA:
        return {"formato": "desconhecido", "tem_horario": False, "tem_fuso": False}
    if _DATA_ISO.match(t):
        return {"formato": "data_sem_horario", "tem_horario": False, "tem_fuso": False}
    try:
        dt = datetime.fromisoformat(t.replace("Z", "+00:00") if t.endswith("Z") else t)
        com_fuso = dt.tzinfo is not None
        return {"formato": "iso8601_com_offset" if com_fuso else "iso8601_sem_offset", "tem_horario": True, "tem_fuso": com_fuso}
    except ValueError:
        pass
    if _RFC2822.match(t):
        if email.utils.parsedate_tz(t) is not None:
            # Fuso detectado pelo TEXTO (parsedate_tz assume 0 quando ausente).
            com_fuso = bool(_FUSO_RFC2822.search(t)) and not re.search(r"\s-0000\s*$", t)
            return {"formato": "rfc2822", "tem_horario": True, "tem_fuso": com_fuso}
    if _LOCALIZADO.search(t):
        return {"formato": "texto_localizado", "tem_horario": bool(re.search(r"\d{1,2}[:h]\d{2}", t)), "tem_fuso": False}
    return {"formato": "desconhecido", "tem_horario": False, "tem_fuso": False}


def _data_externa(valor: str | None) -> dict[str, Any]:
    return {**classificar_data(valor), "valor": campo_externo(valor, LIM_DATA)}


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

    Rejeita QUALQUER DTD (com ou sem entidades), declaracoes de entidade e
    entidades externas (camadas independentes); limita profundidade e
    quantidade de elementos. Registra apenas presenca/formato de campos.
    """
    if len(corpo) > limites.max_bytes_descomprimidos:
        raise XmlInseguro("XML acima do limite")
    p = expat.ParserCreate(namespace_separator=" ")
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def proibido_dtd(*_a: Any) -> None:
        raise XmlInseguro("DTD nao e permitido")

    def proibido_entidade(*_a: Any) -> None:
        raise XmlInseguro("declaracao de entidade nao e permitida")

    def proibido_externa(*_a: Any) -> int:
        raise XmlInseguro("entidade externa nao e permitida")

    p.StartDoctypeDeclHandler = proibido_dtd
    p.EntityDeclHandler = proibido_entidade
    p.UnparsedEntityDeclHandler = proibido_entidade
    p.ExternalEntityRefHandler = proibido_externa

    estado: dict[str, Any] = {"raiz": None, "elementos": 0, "itens": [], "total_itens": 0}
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
            atual = {"campos": set(), "datas": {}} if len(estado["itens"]) < limites.max_itens_inspecionados else None
        elif atual is not None and loc == "link" and ns == _NS_ATOM and attrs.get("href"):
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
            elif loc == "guid" or (loc == "id" and ns == _NS_ATOM):
                chave = "identificador"
            elif loc == "pubDate" or (loc == "published" and ns == _NS_ATOM) or (loc == "date" and ns == _NS_DC):
                atual["datas"]["publicacao"] = valor[:LIM_DATA * 2]
            elif (loc == "updated" and ns == _NS_ATOM) or loc == "modified":
                atual["datas"]["atualizacao"] = valor[:LIM_DATA * 2]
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
        formato = "xml_nao_feed"

    itens = []
    for it in estado["itens"]:
        itens.append({
            "tem_titulo": "titulo" in it["campos"],
            "tem_link": "link" in it["campos"],
            "tem_identificador": "identificador" in it["campos"],
            "tem_autor": "autor" in it["campos"],
            "tem_descricao": "descricao" in it["campos"],
            "tem_categorias": "categoria" in it["campos"],
            "data_publicacao": _data_externa(it["datas"].get("publicacao")),
            "data_atualizacao": _data_externa(it["datas"].get("atualizacao")),
        })
    return {"formato": formato, "total_itens": estado["total_itens"], "itens_inspecionados": itens}


def qualidade_temporal(itens: list[dict[str, Any]]) -> dict[str, Any]:
    """Contagens com denominador explicito; sem itens -> 'adequada' = None."""
    n = len(itens)
    pub = [i["data_publicacao"] for i in itens]
    interpretaveis = sum(1 for d in pub if d["formato"] in ("rfc2822", "iso8601_com_offset") and d["tem_fuso"])
    q = {
        "itens_avaliados": n,
        "com_data_publicacao": sum(1 for d in pub if d["formato"] != "ausente"),
        "com_horario": sum(1 for d in pub if d["tem_horario"]),
        "com_fuso_explicito": sum(1 for d in pub if d["tem_fuso"]),
        "com_data_atualizacao": sum(1 for i in itens if i["data_atualizacao"]["formato"] != "ausente"),
        "data_publicacao_ausente_ou_invalida": sum(1 for d in pub if d["formato"] in ("ausente", "desconhecido")),
        "temporalmente_interpretaveis": interpretaveis,
        "adequada": None if n == 0 else interpretaveis == n,
    }
    return q


# --------------------------------------------------------------------------
# Inspecao de HTML
# --------------------------------------------------------------------------

_TERMOS = re.compile(r"(termos?\s+de\s+uso|terms\s+(of\s+use|and\s+conditions)|pol[ií]tica\s+de\s+privacidade|privacy\s+policy|licen[cç]a|license|copyright|direitos\s+autorais)", re.I)
_CAPTCHA = re.compile(r"(captcha|g-recaptcha|hcaptcha|cf-challenge|challenge-platform|cf_chl_|just a moment\.\.\.|attention required)", re.I)
MAX_ALTERNATES = 10
MAX_LINKS_TERMOS = 5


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
            if "alternate" in rel and tipo in ("application/rss+xml", "application/atom+xml") and a.get("href") and len(self.alternates) < MAX_ALTERNATES:
                self.alternates.append({"tipo": tipo, "href": a["href"]})
            if "canonical" in rel and a.get("href") and self.canonical is None:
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
            if _TERMOS.search(" ".join(self._ancora_txt)[:500]) and len(self.links_termos) < MAX_LINKS_TERMOS:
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
        if self._ancora is not None and len(self._ancora_txt) < 50:
            self._ancora_txt.append(data)
        self.texto_visivel += len(data.strip())


def _datas_jsonld(obj: Any, achados: dict[str, list[dict[str, Any]]], profundidade: int = 0) -> None:
    if profundidade > 20:
        return
    if isinstance(obj, dict):
        for chave in ("datePublished", "dateModified"):
            if chave in obj and isinstance(obj[chave], str) and len(achados[chave]) < 5:
                achados[chave].append(_data_externa(obj[chave]))
        for v in obj.values():
            _datas_jsonld(v, achados, profundidade + 1)
    elif isinstance(obj, list):
        for v in obj[:200]:
            _datas_jsonld(v, achados, profundidade + 1)


def inspecionar_html(corpo: bytes, url_base: str, hosts_autorizados: Iterable[str]) -> dict[str, Any]:
    """Inspeciona HTML sem executar JS. URLs externas: valor validado para uso
    interno (somente decisao host_autorizado) separado da representacao
    sanitizada/inerte do relatorio; nenhuma URL descoberta e seguida."""
    texto = corpo.decode("utf-8", errors="replace")
    ins = _InspetorHtml()
    try:
        ins.feed(texto)
        ins.close()
    except Exception as exc:  # HTMLParser e tolerante; defensivo
        return {"erro_parse": type(exc).__name__}
    autorizados = set(hosts_autorizados)
    alternates = []
    for alt in ins.alternates:
        absoluta = urljoin(url_base, alt["href"])  # valor interno (nao persistido bruto)
        try:
            p = urlsplit(absoluta)
            host = (p.hostname or "").lower()
            esquema = p.scheme
        except ValueError:
            host, esquema = "", ""
        alternates.append({
            "tipo": alt["tipo"],
            "url": url_externa(absoluta),
            "host_autorizado": host in autorizados and esquema == "https",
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
        "canonical": url_externa(urljoin(url_base, ins.canonical)) if ins.canonical else None,
        "jsonld_blocos": len(ins.jsonld),
        "jsonld_invalidos": jsonld_invalido,
        "jsonld_date_published": achados["datePublished"],
        "jsonld_date_modified": achados["dateModified"],
        "indicios_dependencia_js": indicios_js,
        "indicio_captcha": bool(_CAPTCHA.search(texto[:200_000])),
        "indicio_autenticacao": ins.formulario_senha,
        "links_termos": [url_externa(urljoin(url_base, h)) for h in ins.links_termos],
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
    natureza: str
    proveniencia: str
    estado: str
    justificativa: str
    restricoes: str
    host: str
    # Somente endpoints complementares (Fase 1B.1B.1); None nos originais.
    grupo_complementar: str | None = None
    evidencia: Mapping[str, Any] | None = None
    prioridade: str | None = None
    # Somente endpoints de fontes candidatas (Fase 1B.1B.2B).
    grupo_ampliacao: str | None = None


@dataclass(frozen=True)
class ConfigDiagnostico:
    limites: Limites
    user_agent: str
    hosts_autorizados: tuple[str, ...]
    grupos: Mapping[str, tuple[str, ...]]
    grupo_padrao: str
    endpoints: tuple[EndpointCandidato, ...]
    fontes_cadastradas: tuple[str, ...]
    # Fontes candidatas (Fase 1B.1B.2B): somente diagnostico; nunca operacionais.
    fontes_candidatas: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# Cadastro ISOLADO de fontes candidatas (Fase 1B.1B.2B)
# --------------------------------------------------------------------------

CAMPOS_CANDIDATA = ("source_id", "name", "country", "language", "family", "themes", "subthemes", "nature",
                    "relevance", "evidence_class", "legal_status", "confirmation_status", "evidence",
                    "investigation_date", "notes")
CAMPOS_HABILITACAO_PROIBIDOS = ("enabled", "mandatory", "mandatory_themes", "collection_methods", "rss_url",
                                "listing_url", "access_status", "terms_status", "registration_status", "habilitada")
NATUREZAS_FONTE = ("primaria", "secundaria", "institucional")
RELEVANCIAS = ("muito_alta", "alta", "media", "baixa")
CLASSES_EVIDENCIA_DOC = ("E2", "E3")
SITUACOES_JURIDICAS = ("J0", "J1", "J2")
CLASSIFICACOES_EVIDENCIA = ("pagina_oficial_inspecionada", "documentacao_oficial_inspecionada",
                            "resultado_busca_dominio_oficial", "referencia_documental_secundaria")
_ID_FONTE_RE = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
_ETIQUETA_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


@dataclass(frozen=True)
class FonteCandidata:
    """Fonte em INVESTIGACAO. Sem nenhum campo de habilitacao: nao pode ser
    coletada operacionalmente nem promovida a partir deste cadastro."""

    source_id: str
    name: str
    country: str
    language: str | None
    family: str
    themes: tuple[str, ...]
    subthemes: tuple[str, ...]
    nature: str
    relevance: str
    evidence_class: str
    legal_status: str
    confirmation_status: str
    evidence: Mapping[str, Any]
    investigation_date: str
    notes: str


def _data_iso_valida(valor: Any) -> bool:
    if not isinstance(valor, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", valor):
        return False
    try:
        datetime.strptime(valor, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _url_documental_valida(url: Any) -> bool:
    if not isinstance(url, str) or not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    try:
        p = urlsplit(url)
        p.port
    except ValueError:
        return False
    return p.scheme == "https" and bool(p.hostname) and p.username is None and p.password is None and "@" not in p.netloc


def carregar_fontes_candidatas(caminho: Path, fontes_operacionais: Iterable[str],
                               temas_validos: Iterable[str]) -> dict[str, FonteCandidata]:
    """Carrega e valida o cadastro de candidatas (contrato estrito, versao 1).

    Rejeita YAML inseguro e chaves duplicadas (carregador estrito do projeto),
    ids duplicados ou que colidam com fontes operacionais, campos desconhecidos
    ou de habilitacao operacional, enums invalidos e evidencia ausente. Nao ha
    fallback silencioso: qualquer erro interrompe com ErroDiagnostico.
    """
    from briefing.configuracao import ErroConfiguracao, carregar_yaml
    from briefing.models import SourceFamily

    try:
        dados = carregar_yaml(caminho)
    except ErroConfiguracao as exc:
        raise ErroDiagnostico(str(exc)) from None

    def erro(campo: str, motivo: str) -> ErroDiagnostico:
        return ErroDiagnostico(f"{Path(caminho).name}: {campo}: {motivo}")

    if not isinstance(dados, dict) or set(dados) != {"versao", "fontes"}:
        raise erro("<raiz>", "chaves esperadas ['fontes', 'versao']")
    # Inteiro genuino: rejeita 1.0, booleanos, textos e nulos.
    if type(dados["versao"]) is not int or dados["versao"] != 1:
        raise erro("versao", "somente o inteiro 1")
    if not isinstance(dados["fontes"], list) or not dados["fontes"]:
        raise erro("fontes", "lista nao vazia esperada")
    operacionais = set(fontes_operacionais)
    temas = set(temas_validos)
    familias = {f.value for f in SourceFamily}
    resultado: dict[str, FonteCandidata] = {}
    for i, f in enumerate(dados["fontes"]):
        c = f"fontes[{i}]"
        if not isinstance(f, dict):
            raise erro(c, "mapeamento esperado")
        proibidos = sorted(set(f) & set(CAMPOS_HABILITACAO_PROIBIDOS))
        if proibidos:
            raise erro(c, f"campo de habilitacao operacional proibido: {proibidos}")
        if set(f) != set(CAMPOS_CANDIDATA):
            raise erro(c, f"campos esperados {sorted(CAMPOS_CANDIDATA)}")
        sid = f["source_id"]
        if not isinstance(sid, str) or not _ID_FONTE_RE.fullmatch(sid):
            raise erro(c, "source_id vazio ou invalido")
        if sid in resultado:
            raise erro(c, f"source_id duplicado {sid!r}")
        if sid in operacionais:
            raise erro(c, f"source_id colide com fonte operacional {sid!r}")
        for k in ("name", "notes"):
            if not isinstance(f[k], str) or not f[k].strip() or len(f[k]) > 600:
                raise erro(c, f"{k}: texto nao vazio de ate 600 caracteres")
        if not isinstance(f["country"], str) or not re.fullmatch(r"[A-Z]{2}|INT", f["country"]):
            raise erro(c, "country: codigo ISO de 2 letras ou INT")
        if f["language"] is not None and (not isinstance(f["language"], str) or not re.fullmatch(r"[a-z]{2}", f["language"])):
            raise erro(c, "language: codigo de 2 letras ou nulo")
        if not isinstance(f["family"], str) or f["family"] not in familias:
            raise erro(c, f"family nao reconhecida {f['family']!r}")
        # Tipos verificados ANTES de set(): elementos nao textuais nao geram TypeError.
        if not isinstance(f["themes"], list) or not f["themes"] or not all(isinstance(t, str) for t in f["themes"]) \
                or len(set(f["themes"])) != len(f["themes"]):
            raise erro(c, "themes: lista nao vazia de textos, sem duplicados")
        desconhecidos = sorted(set(f["themes"]) - temas)
        if desconhecidos:
            raise erro(c, f"tema inexistente {desconhecidos}")
        if not isinstance(f["subthemes"], list) or not all(isinstance(t, str) and _ETIQUETA_RE.fullmatch(t) for t in f["subthemes"]) \
                or len(set(f["subthemes"])) != len(f["subthemes"]):
            raise erro(c, "subthemes: lista de etiquetas documentais validas")
        for k, validos in (("nature", NATUREZAS_FONTE), ("relevance", RELEVANCIAS),
                           ("evidence_class", CLASSES_EVIDENCIA_DOC), ("legal_status", SITUACOES_JURIDICAS)):
            if f[k] not in validos:
                raise erro(c, f"{k} invalido {f[k]!r}")
        if f["confirmation_status"] != "nao_confirmado":
            raise erro(c, "confirmation_status deve ser 'nao_confirmado'")
        ev = f["evidence"]
        if not isinstance(ev, dict) or set(ev) != {"url", "title", "classification", "origin"}:
            raise erro(c, "evidence obrigatoria com url, title, classification e origin")
        if not _url_documental_valida(ev["url"]):
            raise erro(c, "evidence.url invalida ou com credenciais")
        if ev["classification"] not in CLASSIFICACOES_EVIDENCIA:
            raise erro(c, f"evidence.classification invalida {ev['classification']!r}")
        for k in ("title", "origin"):
            if not isinstance(ev[k], str) or not ev[k].strip():
                raise erro(c, f"evidence.{k} obrigatorio")
        if not _data_iso_valida(f["investigation_date"]):
            raise erro(c, "investigation_date deve ser AAAA-MM-DD valida")
        resultado[sid] = FonteCandidata(**{**f, "themes": tuple(f["themes"]), "subthemes": tuple(f["subthemes"])})
    return resultado


def carregar_config_diagnostico(caminho: Path, fontes_cadastradas: Iterable[str],
                                caminho_candidatas: Path = CANDIDATAS_PADRAO) -> ConfigDiagnostico:
    from briefing.configuracao import ErroConfiguracao, carregar_configuracao, carregar_yaml

    try:
        dados = carregar_yaml(caminho)
    except ErroConfiguracao as exc:
        raise ErroDiagnostico(str(exc)) from None
    fontes = tuple(fontes_cadastradas)
    try:
        temas_validos = tuple(carregar_configuracao(Path(caminho_candidatas).parent).temas)
    except ErroConfiguracao as exc:
        raise ErroDiagnostico(str(exc)) from None
    candidatas = carregar_fontes_candidatas(caminho_candidatas, fontes, temas_validos)
    operacionais = set(fontes)
    # Resolucao de endpoints: operacionais + candidatas (regras especificas abaixo).
    # Grupos historicos: EXCLUSIVAMENTE fontes operacionais.
    conhecidas = operacionais | set(candidatas)

    def erro(campo: str, motivo: str) -> ErroDiagnostico:
        return ErroDiagnostico(f"{caminho.name}: {campo}: {motivo}")

    if not isinstance(dados, dict):
        raise erro("<raiz>", "mapeamento esperado")
    esperado = {"versao", "user_agent", "limites", "grupo_padrao", "grupos", "hosts_autorizados", "endpoints"}
    if set(dados) != esperado:
        raise erro("<raiz>", f"chaves esperadas {sorted(esperado)}, obtidas {sorted(dados)}")
    if dados["versao"] != 2:
        raise erro("versao", "somente 2")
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
        if not isinstance(h, str) or not _HOST_RE.match(h):
            raise erro("hosts_autorizados", f"host invalido {h!r}")

    grupos_raw = dados["grupos"]
    if not isinstance(grupos_raw, dict) or set(grupos_raw) != set(GRUPOS_ORIGINAIS):
        raise erro("grupos", f"grupos esperados: {sorted(GRUPOS_ORIGINAIS)}")
    grupos: dict[str, tuple[str, ...]] = {}
    for nome, membros in grupos_raw.items():
        if isinstance(membros, list) and not all(isinstance(m, str) for m in membros):
            raise erro(f"grupos.{nome}", "membros devem ser identificadores textuais")
        if not isinstance(membros, list) or not membros or len(set(membros)) != len(membros):
            raise erro(f"grupos.{nome}", "lista nao vazia e sem duplicados")
        candidatas_no_grupo = sorted(set(membros) & set(candidatas))
        if candidatas_no_grupo:
            raise erro(f"grupos.{nome}", f"fonte candidata nao pode integrar grupo historico: {candidatas_no_grupo}")
        desconhecidas = sorted(set(membros) - operacionais)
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
    campos = {"source_id", "url", "tipo", "natureza", "proveniencia", "estado", "justificativa", "restricoes"}
    campos_complementares = {"grupo_complementar", "evidencia", "prioridade"}
    campos_ampliacao = {"grupo_ampliacao", "evidencia"}
    # (rotulo, source_id, url, endpoint_origem) dos endpoints de ampliacao_complementar;
    # a origem so e validada apos o indice COMPLETO (independe da ordem do YAML).
    descobertos: list[tuple[str, str, str, str]] = []
    for i, e in enumerate(dados["endpoints"]):
        c = f"endpoints[{i}]"
        if isinstance(e, dict) and "grupo_complementar" in e and isinstance(e.get("source_id"), str) \
                and e["source_id"] in candidatas:
            raise erro(c, "fonte candidata nao pode pertencer a grupo complementar")
        if not isinstance(e, dict) or set(e) not in (campos, campos | campos_complementares, campos | campos_ampliacao):
            raise erro(c, f"campos esperados {sorted(campos)} (complementares: + {sorted(campos_complementares)}; "
                          f"ampliacao: + {sorted(campos_ampliacao)})")
        if e["source_id"] not in conhecidas:
            raise erro(c, f"fonte desconhecida {e['source_id']!r}")
        if e["tipo"] not in TIPOS_ENDPOINT:
            raise erro(c, f"tipo invalido {e['tipo']!r}")
        if e["natureza"] not in NATUREZAS:
            raise erro(c, f"natureza invalida {e['natureza']!r}")
        if e["tipo"] in TIPOS_FEED and e["natureza"] in ("pagina_noticias", "pagina_institucional"):
            raise erro(c, "natureza de pagina incompativel com tipo feed")
        if e["tipo"] == "pagina_html" and e["natureza"] == "feed_jornalistico":
            raise erro(c, "natureza de feed incompativel com tipo pagina_html")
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
        if e["source_id"] in candidatas:
            if "grupo_ampliacao" not in e:
                raise erro(c, "endpoint de fonte candidata exige grupo_ampliacao")
            _validar_ampliacao(e, erro, c)
            if e["grupo_ampliacao"] == GRUPO_AMPLIACAO_COMPLEMENTAR:
                descobertos.append((c, e["source_id"], e["url"], e["evidencia"]["endpoint_origem"]))
        elif "grupo_ampliacao" in e:
            raise erro(c, "grupo_ampliacao somente para fontes candidatas")
        if "grupo_complementar" in e:
            _validar_complementar(e, grupos, endpoints, erro, c)
        vistos.add(chave)
        hosts_usados.add(host)
        endpoints.append(EndpointCandidato(host=host, **e))
    sobrando = sorted(set(hosts) - hosts_usados)
    if sobrando:
        raise erro("hosts_autorizados", f"hosts sem endpoint associado: {sobrando}")
    # Unicidade GLOBAL das URLs, independentemente da ordem no YAML.
    contagem_urls: dict[str, int] = {}
    for e in endpoints:
        contagem_urls[e.url] = contagem_urls.get(e.url, 0) + 1
    repetidas = sorted(u for u, n in contagem_urls.items() if n > 1)
    if repetidas:
        raise erro("endpoints", f"URL duplicada entre endpoints: {len(repetidas)} ocorrencia(s)")
    _validar_origens_descobertas(descobertos, {e.url: e for e in endpoints}, operacionais, erro)
    for nome in GRUPOS_COMPLEMENTARES:
        membros = tuple(dict.fromkeys(e.source_id for e in endpoints if e.grupo_complementar == nome))
        if not membros:
            raise erro("endpoints", f"grupo complementar {nome} sem endpoints")
        grupos[nome] = membros
    for nome in GRUPOS_AMPLIACAO:
        membros = tuple(dict.fromkeys(e.source_id for e in endpoints if e.grupo_ampliacao == nome))
        if not membros:
            raise erro("endpoints", f"grupo de ampliacao {nome} sem endpoints")
        grupos[nome] = membros
    sem_endpoint = sorted(set(candidatas) - {e.source_id for e in endpoints})
    if sem_endpoint:
        raise erro("endpoints", f"fontes candidatas sem endpoint associado: {sem_endpoint}")
    return ConfigDiagnostico(limites, ua, tuple(hosts), grupos, dados["grupo_padrao"], tuple(endpoints), fontes,
                             tuple(candidatas))


def _validar_ampliacao(e: Mapping[str, Any], erro: Callable[[str, str], ErroDiagnostico], c: str) -> None:
    """Endpoint de fonte candidata (Fase 1B.1B.2B): grupo de ampliacao e
    evidencia documental obrigatoria (busca em dominio oficial; sem run).
    O grupo ampliacao_complementar (Fase 1B.1B.2E) tem esquema proprio de
    DESCOBERTA; os grupos originais nao aceitam evidencia de descoberta."""
    if not isinstance(e["grupo_ampliacao"], str) or e["grupo_ampliacao"] not in GRUPOS_AMPLIACAO:
        raise erro(c, f"grupo_ampliacao invalido {e['grupo_ampliacao']!r}")
    if e["grupo_ampliacao"] == GRUPO_AMPLIACAO_COMPLEMENTAR:
        _validar_ampliacao_complementar(e, erro, c)
        return
    if e["proveniencia"] != "documentacao_oficial_via_busca":
        raise erro(c, "endpoint de ampliacao exige proveniencia documentacao_oficial_via_busca")
    ev = e["evidencia"]
    if not isinstance(ev, dict) or set(ev) != {"origem", "titulo", "classificacao", "data", "limitacoes"}:
        raise erro(c, "evidencia de ampliacao deve ter origem, titulo, classificacao, data e limitacoes")
    if ev["origem"] != "busca_documental":
        raise erro(c, "evidencia.origem de ampliacao deve ser busca_documental")
    if ev["classificacao"] != "resultado_busca_dominio_oficial":
        raise erro(c, "evidencia.classificacao deve ser resultado_busca_dominio_oficial")
    if not _data_iso_valida(ev["data"]):
        raise erro(c, "evidencia.data deve ser AAAA-MM-DD valida")
    for k in ("titulo", "limitacoes"):
        if not isinstance(ev[k], str) or not ev[k].strip():
            raise erro(c, f"evidencia.{k} obrigatorio")


CAMPOS_EVIDENCIA_DESCOBERTA = frozenset({"origem", "run_id", "endpoint_origem", "data", "limitacoes"})


def _texto_nao_vazio(valor: Any) -> bool:
    return isinstance(valor, str) and bool(valor.strip())


def _validar_ampliacao_complementar(e: Mapping[str, Any], erro: Callable[[str, str], ErroDiagnostico],
                                    c: str) -> None:
    """Validacao ESTRUTURAL de um endpoint de ampliacao_complementar (Fase
    1B.1B.2E). Tipos estritos, sem conversoes: run_id deve ser int genuino
    (bool, float e texto rejeitados). A existencia e a pertinencia do
    endpoint_origem sao conferidas depois, com o indice completo. Nenhuma
    consulta externa (p. ex. API do GitHub) e feita para validar o run."""
    if e["proveniencia"] != "descoberto_em_diagnostico_anterior":
        raise erro(c, "ampliacao_complementar exige proveniencia descoberto_em_diagnostico_anterior")
    ev = e["evidencia"]
    if not isinstance(ev, dict) or set(ev) != CAMPOS_EVIDENCIA_DESCOBERTA:
        raise erro(c, "evidencia de descoberta deve ter exatamente origem, run_id, endpoint_origem, data e limitacoes")
    if not isinstance(ev["origem"], str) or ev["origem"] not in ORIGENS_DESCOBERTA:
        raise erro(c, "evidencia.origem de descoberta deve ser rel_alternate ou redirecionamento")
    if type(ev["run_id"]) is not int or ev["run_id"] <= 0:
        raise erro(c, "evidencia.run_id deve ser inteiro positivo")
    if not _texto_nao_vazio(ev["endpoint_origem"]):
        raise erro(c, "evidencia.endpoint_origem deve ser texto nao vazio")
    if not _data_iso_valida(ev["data"]):
        raise erro(c, "evidencia.data deve ser AAAA-MM-DD valida")
    if not _texto_nao_vazio(ev["limitacoes"]):
        raise erro(c, "evidencia.limitacoes obrigatorio")


def _validar_origens_descobertas(descobertos: list[tuple[str, str, str, str]],
                                 indice: Mapping[str, EndpointCandidato], operacionais: set[str],
                                 erro: Callable[[str, str], ErroDiagnostico]) -> None:
    """A origem de cada descoberta deve ser um endpoint JA CADASTRADO, distinto,
    da MESMA fonte candidata e de um grupo de ampliacao ORIGINAL. Como o
    indice e completo, a ordem dos registros no YAML e irrelevante, e cadeias
    ou ciclos de descobertas (origem em ampliacao_complementar) sao rejeitados."""
    for c, sid, url, url_origem in descobertos:
        if url_origem == url:
            raise erro(c, "evidencia.endpoint_origem nao pode ser o proprio endpoint")
        origem = indice.get(url_origem)
        if origem is None:
            raise erro(c, "evidencia.endpoint_origem inexistente no cadastro")
        if origem.source_id in operacionais:
            raise erro(c, "evidencia.endpoint_origem nao pode ser endpoint de fonte operacional")
        if origem.source_id != sid:
            raise erro(c, "evidencia.endpoint_origem pertence a outra fonte candidata")
        if origem.grupo_ampliacao == GRUPO_AMPLIACAO_COMPLEMENTAR:
            raise erro(c, "evidencia.endpoint_origem nao pode ser outro endpoint complementar (cadeia de descobertas)")
        if origem.grupo_ampliacao not in GRUPOS_AMPLIACAO_ORIGINAIS:
            raise erro(c, "evidencia.endpoint_origem deve pertencer a grupo de ampliacao original")


_DATA_ISO_EVIDENCIA = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validar_complementar(e: Mapping[str, Any], grupos: Mapping[str, tuple[str, ...]],
                          anteriores: list[EndpointCandidato], erro: Callable[[str, str], ErroDiagnostico], c: str) -> None:
    """Endpoint complementar (Fase 1B.1B.1): grupo, prioridade e evidencia
    rastreavel. A URL nao pode repetir nenhum endpoint ja cadastrado."""
    grupo = e["grupo_complementar"]
    if grupo not in GRUPOS_COMPLEMENTARES:
        raise erro(c, f"grupo_complementar invalido {grupo!r}")
    original = grupo.removeprefix("complementar_")
    if e["source_id"] not in grupos[original]:
        raise erro(c, f"fonte {e['source_id']!r} nao pertence ao grupo {original}")
    if e["prioridade"] not in PRIORIDADES:
        raise erro(c, f"prioridade invalida {e['prioridade']!r}")
    if any(a.url == e["url"] for a in anteriores):
        raise erro(c, "URL complementar repete endpoint ja cadastrado")
    ev = e["evidencia"]
    if not isinstance(ev, dict) or set(ev) != {"origem", "run_id", "endpoint_origem", "data"}:
        raise erro(c, "evidencia deve ter origem, run_id, endpoint_origem e data")
    data = ev["data"]
    if not isinstance(data, str) or not _DATA_ISO_EVIDENCIA.match(data):
        raise erro(c, "evidencia.data deve ser AAAA-MM-DD")
    try:
        datetime.strptime(data, "%Y-%m-%d")
    except ValueError:
        raise erro(c, "evidencia.data invalida") from None
    if ev["origem"] in ("rel_alternate", "redirecionamento"):
        if e["proveniencia"] != "descoberto_em_diagnostico_anterior":
            raise erro(c, "descoberta em diagnostico exige proveniencia descoberto_em_diagnostico_anterior")
        if isinstance(ev["run_id"], bool) or not isinstance(ev["run_id"], int) or ev["run_id"] <= 0:
            raise erro(c, "evidencia.run_id deve ser inteiro positivo")
        origem = [a for a in anteriores if a.url == ev["endpoint_origem"] and a.grupo_complementar is None]
        if not origem or origem[0].source_id != e["source_id"]:
            raise erro(c, "evidencia.endpoint_origem deve ser endpoint original da mesma fonte")
    elif ev["origem"] == "busca_documental":
        if e["proveniencia"] != "documentacao_oficial_via_busca":
            raise erro(c, "busca documental exige proveniencia documentacao_oficial_via_busca")
        if ev["run_id"] is not None or ev["endpoint_origem"] is not None:
            raise erro(c, "busca documental nao tem run_id nem endpoint_origem")
    else:
        raise erro(c, f"evidencia.origem invalida {ev['origem']!r}")


def endpoints_do_grupo(config: ConfigDiagnostico, grupo: str) -> list[EndpointCandidato]:
    """Selecao declarativa: grupos originais -> somente endpoints originais das
    suas fontes (comportamento anterior preservado); complementares -> somente
    os endpoints marcados com aquele grupo; completo -> todos os endpoints."""
    if grupo not in GRUPOS_VALIDOS:
        raise ErroDiagnostico(f"grupo invalido; validos: {list(GRUPOS_VALIDOS)}")
    if grupo == "completo":
        # Conjunto HISTORICO: somente endpoints de fontes operacionais cadastradas.
        operacionais = set(config.fontes_cadastradas)
        return [e for e in config.endpoints if e.source_id in operacionais]
    if grupo in GRUPOS_COMPLEMENTARES:
        return [e for e in config.endpoints if e.grupo_complementar == grupo]
    if grupo in GRUPOS_AMPLIACAO:
        return [e for e in config.endpoints if e.grupo_ampliacao == grupo]
    fontes = set(config.grupos[grupo])
    return [e for e in config.endpoints
            if e.grupo_complementar is None and e.grupo_ampliacao is None and e.source_id in fontes]


# --------------------------------------------------------------------------
# Dimensoes de classificacao
# --------------------------------------------------------------------------

_ACESSO_POR_CLASSE = {
    Classe.SUCESSO_HTTP.value: "acessivel",
    Classe.REDIRECIONAMENTO.value: "redirecionamento",
    Classe.ERRO_DNS.value: "erro_dns",
    Classe.TIMEOUT.value: "timeout",
    Classe.ERRO_TLS.value: "erro_tls",
    Classe.ERRO_CONEXAO.value: "erro_conexao",
    Classe.BLOQUEIO_ACESSO.value: "acesso_restrito",
    Classe.AUTENTICACAO_REQUERIDA.value: "autenticacao_requerida",
    Classe.RATE_LIMIT.value: "rate_limit",
    Classe.SERVICO_INDISPONIVEL.value: "servico_indisponivel",
    Classe.ENDPOINT_NAO_ENCONTRADO.value: "endpoint_nao_encontrado",
    Classe.ERRO_SERVIDOR.value: "erro_servidor",
    Classe.RESPOSTA_INVALIDA.value: "resposta_invalida",
    Classe.RESPOSTA_TRUNCADA.value: "resposta_invalida",
    Classe.LIMITE_RESPOSTA.value: "limite_excedido",
    Classe.LIMITE_DESCOMPRESSAO.value: "limite_excedido",
    Classe.COMPRIMIDO_INVALIDO.value: "resposta_invalida",
    Classe.CODIFICACAO_NAO_SUPORTADA.value: "resposta_invalida",
    Classe.FORMATO_INESPERADO.value: "acessivel",
    Classe.BLOQUEIO_SEGURANCA.value: "bloqueio_seguranca",
    Classe.BLOQUEADO_ROBOTS.value: "bloqueado_robots",
    Classe.FALHA_INFRAESTRUTURA.value: "falha_infraestrutura",
    Classe.NAO_CONSULTADO.value: "nao_consultado",
}


def calcular_dimensoes(natureza: str, tipo: str, classe: str, inspecao: Mapping[str, Any] | None,
                       validade: str) -> dict[str, Any]:
    insp = inspecao if isinstance(inspecao, Mapping) else {}
    acesso = _ACESSO_POR_CLASSE.get(classe, "falha_infraestrutura")
    if acesso == "acessivel" and insp.get("indicio_captcha"):
        acesso = "captcha_identificado"
    elif acesso == "acessivel" and insp.get("indicio_autenticacao"):
        acesso = "autenticacao_requerida"
    q = qualidade_temporal(insp.get("itens_inspecionados", [])) if validade in VALIDADES_ESTRUTURAIS and validade != "html_valido" else None
    if natureza in NATUREZAS_INADEQUADAS:
        utilidade = "inadequada"
    elif acesso != "acessivel" or validade not in VALIDADES_ESTRUTURAIS:
        utilidade = "desconhecida"
    elif natureza == "feed_jornalistico" and validade in FEEDS_COM_ITENS and q and q["com_data_publicacao"] > 0 \
            and any(i["tem_titulo"] and i["tem_link"] for i in insp.get("itens_inspecionados", [])):
        utilidade = "observada"
    elif natureza in ("feed_jornalistico", "pagina_noticias") and (validade in FEEDS_COM_ITENS or validade == "html_valido"):
        utilidade = "provavel"
    else:
        utilidade = "desconhecida"
    return {
        "acessibilidade": acesso,
        "validade_estrutural": validade,
        "natureza_cadastrada": natureza,
        "utilidade_jornalistica": utilidade,
        "qualidade_temporal": q,
        "autorizacao": AUTORIZACAO,
        "habilitacao": HABILITACAO,
    }


def _validade_feed(feed: Mapping[str, Any]) -> str:
    prefixo = {"rss2.0": "rss", "atom1.0": "atom", "rss1.0_rdf": "rdf"}.get(feed.get("formato", ""))
    if prefixo is None:
        return "formato_inesperado"
    return f"{prefixo}_valido_com_itens" if feed.get("total_itens", 0) > 0 else f"{prefixo}_valido_vazio"


# --------------------------------------------------------------------------
# Persistencia atomica
# --------------------------------------------------------------------------


def gravar_atomico(caminho: Path, conteudo: str) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=caminho.suffix, dir=caminho.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(conteudo)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, caminho)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Persistencia:
    """Grava JSON e Markdown atomicamente a cada checkpoint (mesmo snapshot)."""

    def __init__(self, saida: Path) -> None:
        self.saida = saida
        self.json = saida / "diagnostico_fontes.json"
        self.md = saida / "diagnostico_fontes.md"

    def __call__(self, rel: Mapping[str, Any]) -> None:
        validar_relatorio(rel)
        texto_json = json.dumps(rel, ensure_ascii=False, indent=2) + "\n"
        texto_md = gerar_markdown(rel)
        try:
            gravar_atomico(self.json, texto_json)
            gravar_atomico(self.md, texto_md)
        except OSError as exc:
            raise ErroPersistencia(f"falha ao gravar relatorio: {type(exc).__name__}") from None


# --------------------------------------------------------------------------
# Execucao
# --------------------------------------------------------------------------


def _agora_utc() -> datetime:
    return datetime.now(timezone.utc)


def _horarios(dt: datetime) -> dict[str, str]:
    return {"utc": dt.astimezone(timezone.utc).isoformat(), "america_sao_paulo": dt.astimezone(FUSO_REFERENCIA).isoformat()}


class Diagnostico:
    def __init__(self, config: ConfigDiagnostico, cliente: ClienteSeguro, agora: Callable[[], datetime] = _agora_utc,
                 persistir: Callable[[Mapping[str, Any]], None] | None = None) -> None:
        self.config = config
        self.cliente = cliente
        self.agora = agora
        self.persistir = persistir
        self.robots: dict[str, dict[str, Any]] = {}
        self.erros: list[str] = []
        self.tentativas = 0
        self.sequencia = 0
        self._meta: dict[str, Any] = {}
        # Falha segura: antes de executar() definir o conjunto do grupo, NENHUMA
        # URL e permitida (inclusive robots.txt).
        self._urls_permitidas: frozenset[str] = frozenset()

    # ----------------------------------------------------------------- base
    @staticmethod
    def _entrada_base(e: EndpointCandidato) -> dict[str, Any]:
        return {"url": redigir_url(e.url), "tipo": e.tipo, "natureza": e.natureza, "proveniencia": e.proveniencia,
                "estado_configurado": e.estado}

    def _nao_consultado(self, e: EndpointCandidato, motivo: str) -> dict[str, Any]:
        return {**self._entrada_base(e), "classe": Classe.NAO_CONSULTADO.value, "motivo": motivo,
                "dimensoes": calcular_dimensoes(e.natureza, e.tipo, Classe.NAO_CONSULTADO.value, None, "nao_inspecionado")}

    def _bloqueado_robots(self, e: EndpointCandidato) -> dict[str, Any]:
        return {**self._entrada_base(e), "classe": Classe.BLOQUEADO_ROBOTS.value,
                "motivo": "robots.txt proibe o caminho para este agente",
                "dimensoes": calcular_dimensoes(e.natureza, e.tipo, Classe.BLOQUEADO_ROBOTS.value, None, "nao_inspecionado")}

    # ------------------------------------------------------------- requisicao
    def _requisitar(self, url: str) -> dict[str, Any]:
        if url not in self._urls_permitidas:
            raise ErroSeguranca("URL nao declarada para este grupo")
        inicio = time.monotonic()
        self.tentativas += 1
        registro: dict[str, Any] = {"consultado_em": _horarios(self.agora())}
        try:
            resp, _ip = self.cliente.obter(url)
        except (OrcamentoEsgotado, Interrompido, KeyboardInterrupt, SystemExit):
            if self.cliente.ultima_etapa in ("validacao", "intervalo"):
                self.tentativas -= 1  # nenhuma requisicao chegou a ser iniciada
            raise
        except BaseException as exc:  # noqa: BLE001 - classificado abaixo
            classe = classificar_excecao(exc)
            detalhe = type(exc).__name__
            if isinstance(exc, (ErroSeguranca, LimiteExcedido, ConteudoComprimidoInvalido, CodificacaoNaoSuportada, TimeoutDNS)):
                detalhe += f": {exc}"
            registro.update({
                "status_http": None,
                "classe": classe.value,
                "etapa_falha": self.cliente.ultima_etapa,
                "detalhe": campo_externo(detalhe, LIM_DETALHE),
                "tempo_ms": round((time.monotonic() - inicio) * 1000),
            })
            return registro
        registro.update({
            "status_http": resp.status,
            "classe": classificar_status(resp.status, resp.cabecalhos).value,
            "content_type": campo_externo(resp.cabecalhos.get("content-type"), LIM_CURTO),
            "tamanho_bytes": len(resp.corpo),
            "tempo_ms": round((time.monotonic() - inicio) * 1000),
        })
        if resp.status in (301, 302, 303, 307, 308):
            destino = resp.cabecalhos.get("location")
            if destino:
                absoluto = urljoin(url, destino)  # interno: so para decidir host_autorizado
                try:
                    p = urlsplit(absoluto)
                    autorizado = (p.hostname or "").lower() in self.cliente.hosts and p.scheme == "https"
                except ValueError:
                    autorizado = False
                registro["redirecionamento"] = {"destino": url_externa(absoluto), "host_autorizado": autorizado,
                                                "acao": "registrado_nao_seguido"}
        if resp.status in (429, 503):
            registro["retry_after"] = interpretar_retry_after(resp.cabecalhos.get("retry-after"),
                                                              self.cliente.agora_epoch())
        if resp.status == 401 or "www-authenticate" in resp.cabecalhos:
            registro["classe"] = Classe.AUTENTICACAO_REQUERIDA.value
        registro["_corpo"] = resp.corpo  # removido antes de serializar
        return registro

    def _robots(self, host: str) -> dict[str, Any]:
        if host in self.robots:
            return self.robots[host]
        motivo = self.cliente.pode_consultar(host)
        if motivo:
            info: dict[str, Any] = {"disponivel": None, "classe": Classe.NAO_CONSULTADO.value, "motivo": motivo, "parser": None}
            self.robots[host] = info
            return info
        reg = self._requisitar(f"https://{host}/robots.txt")
        corpo = reg.pop("_corpo", b"")
        info = {k: v for k, v in reg.items() if k in ("status_http", "classe", "content_type", "consultado_em", "etapa_falha", "detalhe")}
        info["url"] = f"https://{host}/robots.txt"
        rp = urllib.robotparser.RobotFileParser()
        st = reg.get("status_http")
        ct = (reg.get("content_type") or {}).get("texto") if isinstance(reg.get("content_type"), dict) else None
        if st is not None and 200 <= st < 300 and detectar_formato(corpo, ct) in ("texto", "desconhecido"):
            linhas = corpo.decode("utf-8", errors="replace").splitlines()[:5000]
            rp.parse(linhas)
            info.update({"disponivel": True, "parser": rp, "linhas": len(linhas)})
            atraso = rp.crawl_delay(self.config.user_agent)
            declarou = any(re.match(r"^\s*crawl-delay\s*:", l, re.I) for l in linhas)
            info["crawl_delay"] = {
                "aplicado_s": None,
                "declarado_valido": atraso is not None,
                "declaracao_invalida_ignorada": declarou and atraso is None,
            }
            if atraso is not None:
                atraso = float(atraso)
                if atraso > self.cliente.orcamento.restante_requisicoes():
                    self.cliente.bloquear(host, "crawl_delay_excede_orcamento")
                    info["crawl_delay"]["aplicado_s"] = atraso
                    info["observacao"] = "crawl-delay maior que o orcamento restante; host nao consultado"
                else:
                    self.cliente.definir_intervalo(host, atraso)
                    info["crawl_delay"]["aplicado_s"] = self.cliente.intervalo(host)
        elif st is not None and 200 <= st < 300:
            info.update({"disponivel": False, "observacao": "robots.txt nao e texto (ex.: HTML); avaliacao manual necessaria", "parser": None})
        elif st in (404, 410):
            rp.parse([])
            info.update({"disponivel": False, "parser": rp, "observacao": "sem robots.txt (404/410)"})
        else:
            # 401/403/5xx/falha: fail-closed -> nao acessar caminhos de conteudo
            info.update({"disponivel": None, "parser": None, "observacao": "robots.txt indisponivel; caminhos de conteudo nao consultados"})
        if "retry_after" in reg:
            info["retry_after"] = reg["retry_after"]
        self.robots[host] = info
        return info

    def _diagnosticar_endpoint(self, e: EndpointCandidato) -> dict[str, Any]:
        motivo = self.cliente.pode_consultar(e.host)
        if motivo:
            return self._nao_consultado(e, motivo)
        robots = self._robots(e.host)
        parser = robots.get("parser")
        motivo = self.cliente.pode_consultar(e.host)
        if motivo:
            return self._nao_consultado(e, motivo)
        if parser is None:
            return self._nao_consultado(e, "robots_indisponivel_ou_nao_avaliavel")
        if not parser.can_fetch(self.config.user_agent, e.url):
            return self._bloqueado_robots(e)
        reg = self._requisitar(e.url)
        corpo = reg.pop("_corpo", None)
        resultado = {**self._entrada_base(e), **reg}
        validade = "nao_inspecionado"
        inspecao: dict[str, Any] | None = None
        if corpo is not None and reg.get("status_http") == 200:
            ct = (reg.get("content_type") or {}).get("texto") if isinstance(reg.get("content_type"), dict) else None
            formato = detectar_formato(corpo, ct)
            resultado["formato_detectado"] = formato
            if e.tipo in TIPOS_FEED:
                if formato != "xml":
                    resultado["classe"] = Classe.FORMATO_INESPERADO.value
                    validade = "formato_inesperado"
                    inspecao = {"motivo": f"esperado feed XML, recebido {formato}"}
                    if formato == "html":
                        h = inspecionar_html(corpo, e.url, self.cliente.hosts)
                        inspecao.update({"indicio_captcha": h.get("indicio_captcha"), "indicio_autenticacao": h.get("indicio_autenticacao")})
                else:
                    try:
                        inspecao = inspecionar_feed(corpo, self.config.limites)
                        validade = _validade_feed(inspecao)
                        if validade == "formato_inesperado":
                            resultado["classe"] = Classe.FORMATO_INESPERADO.value
                    except XmlInseguro as exc:
                        resultado["classe"] = Classe.RESPOSTA_INVALIDA.value
                        validade = "xml_recusado_seguranca"
                        inspecao = {"motivo": f"XML recusado por seguranca: {exc}"}
                    except XmlInvalido as exc:
                        resultado["classe"] = Classe.RESPOSTA_INVALIDA.value
                        validade = "xml_invalido"
                        inspecao = {"motivo": str(exc)[:LIM_DETALHE]}
            else:
                if formato != "html":
                    resultado["classe"] = Classe.FORMATO_INESPERADO.value
                    validade = "formato_inesperado"
                    inspecao = {"motivo": f"esperado HTML, recebido {formato}"}
                else:
                    inspecao = inspecionar_html(corpo, e.url, self.cliente.hosts)
                    validade = "html_valido" if "erro_parse" not in inspecao else "formato_inesperado"
        if inspecao is not None:
            resultado["inspecao"] = inspecao
        resultado["dimensoes"] = calcular_dimensoes(e.natureza, e.tipo, resultado["classe"], inspecao, validade)
        return resultado

    # -------------------------------------------------------------- execucao
    def _relatorio(self, estado: str, motivo: str | None) -> dict[str, Any]:
        self.sequencia += 1
        resultados = self._meta["resultados"]
        for r in resultados:
            consultados = [x for x in r["endpoints"] if x["classe"] not in (Classe.NAO_CONSULTADO.value, Classe.BLOQUEADO_ROBOTS.value)]
            r["consultada"] = bool(consultados)
        tentativas_http = sum(1 for i in self.robots.values() if i.get("status_http") is not None)
        todos = [ep for r in resultados for ep in r["endpoints"]]
        erros = list(self.erros)
        if estado != "em_andamento" and self.tentativas and not any(ep.get("status_http") is not None for ep in todos) and not tentativas_http:
            erros.append("Falha total de conectividade: nenhuma requisicao recebeu resposta HTTP "
                         "(verificar DNS/rede do executor; nao indica inexistencia das fontes).")
        rel = {
            "schema_version": SCHEMA_VERSION,
            "execution_id": self._meta["execution_id"],
            "repository": self._meta["repository"],
            "commit_sha": self._meta["commit_sha"],
            "started_at": self._meta["started_at"],
            "finished_at": _horarios(self.agora()) if estado != "em_andamento" else None,
            "grupo": self._meta["grupo"],
            "ambiente": _ambiente(),
            "limites": dataclasses.asdict(self.config.limites),
            "execucao": {
                "estado": estado,
                "motivo_encerramento": campo_externo(motivo, LIM_DETALHE) if motivo else None,
                "sequencia_checkpoint": self.sequencia,
                "atualizado_em": _horarios(self.agora()),
                "orcamento": self.cliente.orcamento.detalhes,
            },
            "contagens": calcular_contagens(resultados, sum(self.cliente.contagem.values()), self.tentativas),
            "robots": {h: {k: v for k, v in info.items() if k != "parser"} for h, info in sorted(self.robots.items())},
            "resultados": resultados,
            "erros": erros,
            "limitacoes": [
                "Diagnostico tecnico pontual; nao comprova estabilidade nem autorizacao de uso.",
                "Redirecionamentos e links descobertos sao registrados como texto inerte e nao seguidos.",
                "robots.txt nao e autorizacao juridica; termos de uso exigem avaliacao humana.",
                "Acessibilidade, validade estrutural e utilidade jornalistica sao dimensoes independentes; "
                "nenhuma implica autorizacao ou habilitacao.",
                "Utilidade jornalistica e qualidade temporal sao heuristicas sobre ate 5 itens.",
            ],
            "recomendacoes": _recomendacoes(resultados),
        }
        return rel

    def _gravar(self, estado: str, motivo: str | None) -> dict[str, Any]:
        rel = self._relatorio(estado, motivo)
        if self.persistir is not None:
            self.persistir(rel)
        else:
            validar_relatorio(rel)
        return rel

    def executar(self, grupo: str, execution_id: str, repositorio: str, commit_sha: str) -> dict[str, Any]:
        if grupo not in GRUPOS_VALIDOS:
            raise ErroDiagnostico(f"grupo invalido; validos: {list(GRUPOS_VALIDOS)}")
        fontes = self.config.grupos[grupo]
        por_fonte: dict[str, list[EndpointCandidato]] = {}
        selecionados = endpoints_do_grupo(self.config, grupo)
        for e in selecionados:
            por_fonte.setdefault(e.source_id, []).append(e)
        # Somente URLs DECLARADAS (e o robots.txt dos seus hosts) podem ser requisitadas.
        self._urls_permitidas = frozenset({e.url for e in selecionados} | {f"https://{e.host}/robots.txt" for e in selecionados})
        candidatas = set(self.config.fontes_candidatas)
        resultados = []
        for sid in fontes:
            r: dict[str, Any] = {"source_id": sid,
                                 "origem_cadastral": ORIGEM_CANDIDATA if sid in candidatas else ORIGEM_OPERACIONAL,
                                 "endpoints": [self._nao_consultado(e, "pendente") for e in por_fonte.get(sid, [])]}
            if not por_fonte.get(sid):
                r["classe"] = Classe.NAO_CONSULTADO.value
                r["motivo"] = "sem_endpoint_candidato"
            resultados.append(r)
        self._meta = {"execution_id": execution_id, "repository": repositorio, "commit_sha": commit_sha,
                      "started_at": _horarios(self.agora()), "grupo": grupo, "resultados": resultados}
        self._gravar("em_andamento", None)  # checkpoint inicial valido

        estado, motivo = "completo", None
        try:
            for r in resultados:
                for i, ep in enumerate(r["endpoints"]):
                    e = por_fonte[r["source_id"]][i]
                    r["endpoints"][i] = self._diagnosticar_endpoint(e)
                    self._gravar("em_andamento", None)
        except OrcamentoEsgotado as exc:
            estado, motivo = "parcial_orcamento_esgotado", f"orcamento esgotado: {exc}"
        except (Interrompido, KeyboardInterrupt):
            estado, motivo = "parcial_interrompido", "sinal de encerramento recebido"
        except (ErroPersistencia, ErroDiagnostico):
            raise
        except Exception as exc:  # noqa: BLE001 - registrada, nao mascarada (exit 1)
            estado, motivo = "parcial_falha_infraestrutura", f"falha de infraestrutura: {type(exc).__name__}"
            self.erros.append(motivo)
        motivo_pendente = {"parcial_orcamento_esgotado": "orcamento_esgotado", "parcial_interrompido": "interrompido",
                           "parcial_falha_infraestrutura": "nao_consultado_apos_falha_de_infraestrutura"}.get(estado)
        if motivo_pendente:
            for r in resultados:
                for i, ep in enumerate(r["endpoints"]):
                    if ep.get("motivo") == "pendente":
                        r["endpoints"][i] = self._nao_consultado(por_fonte[r["source_id"]][i], motivo_pendente)
        return self._gravar(estado, motivo)


def calcular_contagens(resultados: list[dict[str, Any]], requisicoes: int, tentativas: int) -> dict[str, int]:
    eps = [ep for r in resultados for ep in r["endpoints"]]

    def dim(ep: Mapping[str, Any], k: str) -> Any:
        return ep["dimensoes"][k]

    return {
        "fontes_previstas": len(resultados),
        "fontes_consultadas": sum(1 for r in resultados if r.get("consultada")),
        "fontes_nao_consultadas": sum(1 for r in resultados if not r.get("consultada")),
        "endpoints_candidatos": len(eps),
        "endpoints_tentados": sum(1 for ep in eps if ep["classe"] not in (Classe.NAO_CONSULTADO.value, Classe.BLOQUEADO_ROBOTS.value)),
        "endpoints_com_resposta_http": sum(1 for ep in eps if ep.get("status_http") is not None),
        "endpoints_estruturalmente_validos": sum(1 for ep in eps if dim(ep, "validade_estrutural") in VALIDADES_ESTRUTURAIS),
        "feeds_validos_com_itens": sum(1 for ep in eps if dim(ep, "validade_estrutural") in FEEDS_COM_ITENS),
        "endpoints_utilidade_jornalistica_observada": sum(1 for ep in eps if dim(ep, "utilidade_jornalistica") == "observada"),
        "endpoints_metadados_temporais_adequados": sum(1 for ep in eps if (dim(ep, "qualidade_temporal") or {}).get("adequada") is True),
        "endpoints_autorizacao_confirmada": sum(1 for ep in eps if dim(ep, "autorizacao") != AUTORIZACAO),
        "fontes_operacionalmente_habilitadas": sum(1 for ep in eps if dim(ep, "habilitacao") != HABILITACAO),
        "endpoints_nao_consultados": sum(1 for ep in eps if ep["classe"] == Classe.NAO_CONSULTADO.value),
        "requisicoes_realizadas": requisicoes,
        "tentativas_de_requisicao": tentativas,
    }


def _ambiente() -> dict[str, Any]:
    return {
        "github_actions": os.environ.get("GITHUB_ACTIONS") == "true",
        "runner_os": sanitizar_texto(os.environ.get("RUNNER_OS") or sys.platform, 20)[0],
        "python": sys.version.split()[0],
    }


def _recomendacoes(resultados: list[dict[str, Any]]) -> list[str]:
    """Somente texto INTERNO (sem URLs externas); detalhes ficam no JSON."""
    rec = []
    for r in resultados:
        sid = r["source_id"]
        for ep in r["endpoints"]:
            d = ep["dimensoes"]
            if d["validade_estrutural"] in FEEDS_COM_ITENS and d["natureza_cadastrada"] not in NATUREZAS_INADEQUADAS:
                rec.append(f"{sid}: feed estruturalmente valido; avaliar termos de uso antes de qualquer habilitacao.")
            if ep.get("redirecionamento"):
                rec.append(f"{sid}: redirecionamento registrado (nao seguido); avaliar inclusao manual do destino na allowlist.")
            insp = ep.get("inspecao") if isinstance(ep.get("inspecao"), dict) else {}
            if insp.get("alternates_rss_atom"):
                rec.append(f"{sid}: pagina anuncia {len(insp['alternates_rss_atom'])} feed(s) via rel=alternate; ver JSON.")
    return rec[:100]


# --------------------------------------------------------------------------
# Validacao e serializacao dos relatorios
# --------------------------------------------------------------------------

_CHAVES_PROIBIDAS = {"_corpo", "corpo", "html", "xml", "cookie", "set-cookie", "authorization", "titulo", "descricao_texto"}
_CHAVES_CONTAGENS = {
    "fontes_previstas", "fontes_consultadas", "fontes_nao_consultadas", "endpoints_candidatos", "endpoints_tentados",
    "endpoints_com_resposta_http", "endpoints_estruturalmente_validos", "feeds_validos_com_itens",
    "endpoints_utilidade_jornalistica_observada", "endpoints_metadados_temporais_adequados",
    "endpoints_autorizacao_confirmada", "fontes_operacionalmente_habilitadas", "endpoints_nao_consultados",
    "requisicoes_realizadas", "tentativas_de_requisicao",
}


def validar_relatorio(rel: Mapping[str, Any]) -> None:
    """Validacao estrutural do JSON (schema 2.0)."""
    obrig = {"schema_version": str, "execution_id": str, "repository": str, "commit_sha": str, "started_at": dict,
             "grupo": str, "ambiente": dict, "limites": dict, "execucao": dict, "contagens": dict, "robots": dict,
             "resultados": list, "erros": list, "limitacoes": list, "recomendacoes": list}
    for k, t in obrig.items():
        if not isinstance(rel.get(k), t):
            raise ErroDiagnostico(f"relatorio: campo {k!r} ausente ou de tipo invalido")
    if rel["schema_version"] != SCHEMA_VERSION:
        raise ErroDiagnostico("relatorio: schema_version inesperada")
    ex = rel["execucao"]
    if ex.get("estado") not in ESTADOS_EXECUCAO or not isinstance(ex.get("sequencia_checkpoint"), int):
        raise ErroDiagnostico("relatorio: execucao.estado/sequencia invalidos")
    if ex["estado"] != "falha_configuracao" and rel["grupo"] not in GRUPOS_VALIDOS:
        raise ErroDiagnostico("relatorio: grupo invalido")
    if (rel.get("finished_at") is None) != (ex["estado"] == "em_andamento"):
        raise ErroDiagnostico("relatorio: finished_at incoerente com o estado")
    c = rel["contagens"]
    if set(c) != _CHAVES_CONTAGENS or not all(isinstance(v, int) and v >= 0 for v in c.values()):
        raise ErroDiagnostico("relatorio: contagens incompletas ou invalidas")
    res = rel["resultados"]
    for r in res:
        # Campo opcional (Fase 1B.1B.2B): relatorios historicos nao o possuem.
        if "origem_cadastral" in r and r["origem_cadastral"] not in ORIGENS_CADASTRAIS:
            raise ErroDiagnostico("relatorio: origem_cadastral invalida")
    eps = [e for r in res for e in r["endpoints"]]
    esperado = calcular_contagens(res, c["requisicoes_realizadas"], c["tentativas_de_requisicao"])
    for k, v in esperado.items():
        if c[k] != v:
            raise ErroDiagnostico(f"relatorio: contagem {k} inconsistente")
    if c["endpoints_autorizacao_confirmada"] or c["fontes_operacionalmente_habilitadas"]:
        raise ErroDiagnostico("relatorio: autorizacao/habilitacao devem permanecer zeradas nesta fase")
    classes = {x.value for x in Classe}
    for e in eps:
        if e.get("classe") not in classes:
            raise ErroDiagnostico("relatorio: classe invalida")
        d = e.get("dimensoes")
        if not isinstance(d, dict):
            raise ErroDiagnostico("relatorio: dimensoes ausentes")
        if (d.get("acessibilidade") not in ACESSIBILIDADES or d.get("validade_estrutural") not in VALIDADES
                or d.get("natureza_cadastrada") not in NATUREZAS or d.get("utilidade_jornalistica") not in UTILIDADES
                or d.get("autorizacao") != AUTORIZACAO or d.get("habilitacao") != HABILITACAO):
            raise ErroDiagnostico("relatorio: dimensao com valor invalido")
        if d["natureza_cadastrada"] in NATUREZAS_INADEQUADAS and d["utilidade_jornalistica"] != "inadequada":
            raise ErroDiagnostico("relatorio: natureza tecnica contabilizada como jornalistica")
        if ex["estado"] != "em_andamento" and e.get("motivo") == "pendente":
            raise ErroDiagnostico("relatorio: endpoint pendente em relatorio final")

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
            raise ErroDiagnostico("relatorio contem texto longo (sanitizacao falhou)")

    varrer(rel)
    json.dumps(rel)


def gerar_markdown(rel: Mapping[str, Any]) -> str:
    """Markdown INERTE: todo valor passa por md_texto/md_url."""
    c = rel["contagens"]
    ex = rel["execucao"]
    m = md_texto
    linhas = [
        "# Diagnostico de fontes (somente diagnostico; nenhuma fonte habilitada)",
        "",
        f"- Estado da execucao: **{m(ex['estado'])}** (checkpoint {ex['sequencia_checkpoint']})",
        f"- Motivo de encerramento: {m((ex.get('motivo_encerramento') or {}).get('texto') or '—')}",
        f"- Execucao: {m(rel['execution_id'])} \\| grupo: {m(rel['grupo'])}",
        f"- Repositorio: {m(rel['repository'])} \\| commit: {m(rel['commit_sha'])}",
        f"- Inicio: {m(rel['started_at']['utc'])} UTC \\| ultima atualizacao: {m(ex['atualizado_em']['utc'])} UTC",
        f"- Ambiente: {m(json.dumps(rel['ambiente'], sort_keys=True))}",
    ]
    n_candidatas = sum(1 for r in rel["resultados"] if r.get("origem_cadastral") == ORIGEM_CANDIDATA)
    if n_candidatas:
        linhas.append(f"- Fontes candidatas em investigacao (NAO habilitadas, sem autorizacao de uso): {n_candidatas}")
    linhas += [
        "",
        "## Contagens (categorias podem se sobrepor)",
        "",
        "| Indicador | Valor |",
        "|---|---|",
    ]
    linhas += [f"| {m(k)} | {v} |" for k, v in c.items()]
    linhas += [
        "",
        "## Resultados por endpoint",
        "",
        "| Fonte | Tipo | URL | Classe | HTTP | Acessibilidade | Validade | Utilidade | Autorizacao | Habilitacao | Observacao |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rel["resultados"]:
        if not r["endpoints"]:
            linhas.append(f"| {m(r['source_id'])} | — | — | {m(r.get('classe', ''))} | — | — | — | — | — | — | {m(r.get('motivo', ''))} |")
        for e in r["endpoints"]:
            d = e["dimensoes"]
            if e.get("redirecionamento"):
                obs_md = "redireciona para " + md_url(e["redirecionamento"]["destino"]) + " \\(nao seguido\\)"
            else:
                det = e.get("detalhe")
                obs_md = m(e.get("motivo") or (det.get("texto") if isinstance(det, dict) else None) or "")
            linhas.append(
                f"| {m(r['source_id'])} | {m(e['tipo'])} | {md_url(e['url'])} | {m(e['classe'])} | {e.get('status_http') or '—'} | "
                f"{m(d['acessibilidade'])} | {m(d['validade_estrutural'])} | {m(d['utilidade_jornalistica'])} | "
                f"{m(d['autorizacao'])} | {m(d['habilitacao'])} | {obs_md} |"
            )
    linhas += ["", "## robots.txt", "", "| Host | HTTP | Disponivel | Crawl-delay aplicado (s) | Observacao |", "|---|---|---|---|---|"]
    for h, info in rel["robots"].items():
        cd = (info.get("crawl_delay") or {}).get("aplicado_s")
        linhas.append(f"| {md_url(h)} | {info.get('status_http') or '—'} | {m(info.get('disponivel'))} | {m(cd)} | {m(info.get('observacao') or info.get('motivo') or '')} |")
    linhas += ["", "## Limitacoes", ""] + [f"- {m(x)}" for x in rel["limitacoes"]]
    linhas += ["", "## Recomendacoes", ""] + ([f"- {m(x)}" for x in rel["recomendacoes"]] or ["- (nenhuma)"])
    if rel["erros"]:
        linhas += ["", "## Erros", ""] + [f"- {m(x)}" for x in rel["erros"]]
    return "\n".join(linhas) + "\n"


def gravar_relatorios(rel: Mapping[str, Any], saida: Path) -> tuple[Path, Path]:
    p = Persistencia(saida)
    p(rel)
    return p.json, p.md


def relatorio_falha_configuracao(motivo: str, grupo: str | None, repositorio: str, commit_sha: str,
                                 execution_id: str) -> dict[str, Any]:
    agora = _horarios(_agora_utc())
    return {
        "schema_version": SCHEMA_VERSION,
        "execution_id": execution_id,
        "repository": repositorio,
        "commit_sha": commit_sha,
        "started_at": agora,
        "finished_at": agora,
        "grupo": sanitizar_texto(grupo or "desconhecido", 40)[0] or "desconhecido",
        "ambiente": _ambiente(),
        "limites": {},
        "execucao": {"estado": "falha_configuracao", "motivo_encerramento": campo_externo(motivo, LIM_DETALHE),
                     "sequencia_checkpoint": 1, "atualizado_em": agora, "orcamento": {}},
        "contagens": calcular_contagens([], 0, 0),
        "robots": {},
        "resultados": [],
        "erros": [sanitizar_texto(motivo, LIM_DETALHE)[0] or ""],
        "limitacoes": ["Configuracao invalida: nenhuma requisicao foi realizada."],
        "recomendacoes": [],
    }


def validar_diretorio_relatorio(saida: Path) -> tuple[dict[str, Any], bool]:
    """Valida o JSON gravado (fonte de verdade) e garante que o Markdown seja
    exatamente o derivado dele. Se o Markdown faltar ou divergir (ex.: falha
    entre as duas gravacoes atomicas de um checkpoint), ele e REGERADO a partir
    do JSON validado. Retorna (relatorio, markdown_regenerado)."""
    pj = saida / "diagnostico_fontes.json"
    pm = saida / "diagnostico_fontes.md"
    if not pj.is_file():
        raise ErroDiagnostico("relatorio JSON ausente")
    try:
        rel = json.loads(pj.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ErroDiagnostico("JSON do relatorio invalido") from None
    if not isinstance(rel, dict):
        raise ErroDiagnostico("JSON do relatorio invalido")
    validar_relatorio(rel)
    esperado = gerar_markdown(rel)
    try:
        atual = pm.read_text(encoding="utf-8") if pm.is_file() else None
    except (OSError, UnicodeDecodeError):
        atual = None
    if atual == esperado:
        return rel, False
    try:
        gravar_atomico(pm, esperado)
    except OSError:
        raise ErroDiagnostico("Markdown divergente e nao foi possivel regenera-lo") from None
    return rel, True


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _fontes_cadastradas() -> tuple[str, ...]:
    from briefing.configuracao import carregar_configuracao

    return tuple(carregar_configuracao(RAIZ / "config").fontes)


def _inicio_job_epoch(agora: float) -> float | None:
    v = os.environ.get("DIAG_INICIO_JOB_EPOCH", "")
    if not re.fullmatch(r"\d{9,11}", v):
        return None
    inicio = float(v)
    if not (agora - 86400 <= inicio <= agora + 60):
        return None
    return inicio


def _instalar_sinais() -> Any:
    """SIGTERM -> Interrompido (encerramento controlado). Retorna o handler
    anterior para restauracao."""
    def tratar(_sig: int, _frame: Any) -> None:
        raise Interrompido("sinal de encerramento")

    try:
        return signal.signal(signal.SIGTERM, tratar)
    except (ValueError, AttributeError):  # pragma: no cover - fora da thread principal / plataforma
        return None


def _restaurar_sinais(anterior: Any) -> None:
    if anterior is None:
        return
    try:
        signal.signal(signal.SIGTERM, anterior)
    except (ValueError, AttributeError, TypeError):  # pragma: no cover
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Diagnostico seguro de fontes (sem coleta).")
    ap.add_argument("--grupo", choices=GRUPOS_VALIDOS)
    ap.add_argument("--saida", type=Path)
    ap.add_argument("--config", type=Path, default=CONFIG_PADRAO)
    ap.add_argument("--validar-config", action="store_true", help="apenas valida a configuracao (sem rede)")
    ap.add_argument("--validar-relatorio", type=Path, metavar="DIR", help="valida relatorios gravados (sem rede)")
    a = ap.parse_args(argv)
    execution_id = (
        f"gha-{os.environ['GITHUB_RUN_ID']}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"
        if os.environ.get("GITHUB_RUN_ID", "").isdigit() else f"local-{uuid.uuid4().hex[:12]}"
    )
    repositorio = sanitizar_texto(os.environ.get("GITHUB_REPOSITORY", "local"), 100)[0] or "local"
    commit = os.environ.get("GITHUB_SHA", "")
    commit = commit if re.fullmatch(r"[0-9a-f]{40}", commit) else "desconhecido"

    if a.validar_relatorio is not None:
        try:
            rel, regenerado = validar_diretorio_relatorio(a.validar_relatorio)
        except ErroDiagnostico as exc:
            print(linha_log(f"FALHA: relatorio invalido: {exc}"), file=sys.stderr)
            return 2
        print(linha_log(f"relatorio valido; estado={rel['execucao']['estado']}; "
                        f"checkpoint={rel['execucao']['sequencia_checkpoint']}; markdown_regenerado={regenerado}"))
        return 0

    try:
        cfg = carregar_config_diagnostico(a.config, _fontes_cadastradas())
        if a.validar_config:
            por_grupo = {g: len(endpoints_do_grupo(cfg, g)) for g in GRUPOS_VALIDOS}
            print(linha_log(f"OK: {len(cfg.endpoints)} endpoints candidatos, {len(cfg.hosts_autorizados)} hosts autorizados, "
                            f"grupos {list(cfg.grupos)}, endpoints por grupo {por_grupo}"))
            return 0
        if a.saida is None:
            raise ErroDiagnostico("--saida e obrigatorio para executar o diagnostico")
    except ErroDiagnostico as exc:
        print(linha_log(f"FALHA (configuracao): {exc}"), file=sys.stderr)
        if a.saida is not None:
            try:
                gravar_relatorios(relatorio_falha_configuracao(str(exc), a.grupo, repositorio, commit, execution_id), a.saida)
            except (ErroDiagnostico, ErroPersistencia):
                pass
        return 2

    grupo = a.grupo or cfg.grupo_padrao
    orcamento = Orcamento.criar(cfg.limites, time.monotonic, time.time(), _inicio_job_epoch(time.time()))
    cliente = ClienteSeguro(cfg.hosts_autorizados, cfg.limites, cfg.user_agent, orcamento=orcamento)
    anterior = _instalar_sinais()
    try:
        rel = Diagnostico(cfg, cliente, persistir=Persistencia(a.saida)).executar(grupo, execution_id, repositorio, commit)
    except ErroPersistencia as exc:
        print(linha_log(f"FALHA (infraestrutura): {exc}; ultimo checkpoint valido preservado"), file=sys.stderr)
        return 1
    except (Interrompido, KeyboardInterrupt):
        print(linha_log("INTERROMPIDO durante a gravacao final; ultimo checkpoint valido preservado"), file=sys.stderr)
        return 1
    except ErroDiagnostico as exc:
        print(linha_log(f"FALHA (seguranca/relatorio): {exc}"), file=sys.stderr)
        return 2
    finally:
        _restaurar_sinais(anterior)
    c = rel["contagens"]
    estado = rel["execucao"]["estado"]
    print(linha_log(f"estado={estado} fontes={c['fontes_previstas']} consultadas={c['fontes_consultadas']} "
                    f"endpoints={c['endpoints_candidatos']} tentados={c['endpoints_tentados']} "
                    f"estruturalmente_validos={c['endpoints_estruturalmente_validos']} "
                    f"feeds_com_itens={c['feeds_validos_com_itens']} nao_consultados={c['endpoints_nao_consultados']} "
                    f"requisicoes={c['requisicoes_realizadas']}"))
    return 0 if estado in ("completo", "parcial_orcamento_esgotado") else 1


if __name__ == "__main__":
    raise SystemExit(main())
