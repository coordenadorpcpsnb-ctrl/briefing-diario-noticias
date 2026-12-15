"""Contrato minimo de permissoes operacionais por fonte e modalidade (Fase 1B.2A).

Principios:

- **Padrao negar.** Nenhuma modalidade e autorizada por omissao. Uma decisao
  positiva exige um registro de :class:`Autorizacao` especifico para a fonte e a
  modalidade, com evidencia documental rastreavel, revisao documental concluida,
  aprovacao humana explicita, vigencia ativa, validade temporal, escopo,
  metodo e finalidade compativeis e condicoes verificaveis satisfeitas.
- **Camadas separadas.** Evidencia documental, interpretacao, decisao humana,
  habilitacao da fonte (``enabled`` em ``fontes.yaml``), autorizacao de cada
  operacao e execucao da operacao sao coisas distintas. ``enabled: true``
  sozinho nao autoriza nada; uma autorizacao documental nao torna operacional
  uma fonte candidata.
- **Modalidades independentes.** Nao ha permissao generica: autorizar uma
  modalidade nao autoriza outra, e nao existe fallback (por exemplo, enviar
  apenas metadados a IA quando o envio esta bloqueado).
- **Eliminacao segura** nunca depende de autorizacao de retencao.
- **Sem efeitos colaterais.** Carregar e avaliar permissoes nao faz DNS, HTTP
  nem chamadas a APIs; o motor e deterministico e recebe o instante de
  referencia do chamador (nenhuma leitura de relogio).

Este modulo NAO executa operacoes, NAO esta integrado ao cliente HTTP do
diagnostico (``scripts/diagnosticar_fontes.py``) e NAO altera relatorios
historicos. Classificacoes documentais nao sao parecer juridico.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .configuracao import ErroConfiguracao, carregar_configuracao, carregar_yaml
from .models import CollectionMethod, ErroValidacao, validar_url

__all__ = [
    "Modalidade",
    "CODIGO_DOCUMENTAL",
    "CategoriaFonte",
    "TipoEscopo",
    "EscopoUrl",
    "Finalidade",
    "TipoEvidencia",
    "SituacaoRevisao",
    "SituacaoAprovacao",
    "SituacaoVigencia",
    "Motivo",
    "EvidenciaDocumental",
    "AprovacaoHumana",
    "Autorizacao",
    "PoliticaFonte",
    "PoliticaPermissoes",
    "ContextoOperacao",
    "Decisao",
    "DecisaoComposta",
    "ARQUIVO_PERMISSOES",
    "VERSAO_PERMISSOES",
    "FUSO_REFERENCIA",
    "requisitos",
    "avaliar",
    "autorizar",
    "avaliar_eliminacao",
    "validar_permissoes",
    "carregar_permissoes",
    "carregar_politica_permissoes",
    "impressao_digital",
]

ARQUIVO_PERMISSOES = "permissoes_fontes.yaml"
VERSAO_PERMISSOES = 1
# Dia civil de referencia para a validade das autorizacoes (mesmo fuso de regras.yaml).
FUSO_REFERENCIA = "America/Sao_Paulo"

_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DATA_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# --------------------------------------------------------------------------
# Enumeracoes
# --------------------------------------------------------------------------


class Modalidade(str, Enum):
    """15 modalidades independentes (P01-P15 da matriz documental da Fase 1B.1B.4)."""

    COLETA_TITULOS_LINKS = "coleta_titulos_links"
    COLETA_OUTROS_METADADOS = "coleta_outros_metadados"
    COLETA_TRECHOS = "coleta_trechos"
    COLETA_INTEGRAL = "coleta_integral"
    ARMAZENAMENTO_TEMPORARIO = "armazenamento_temporario"
    ARMAZENAMENTO_PERSISTENTE = "armazenamento_persistente"
    ENVIO_IA_METADADOS = "envio_ia_metadados"
    ENVIO_IA_TRECHOS = "envio_ia_trechos"
    ENVIO_IA_INTEGRAL = "envio_ia_integral"
    GERACAO_RESUMOS = "geracao_resumos"
    PUBLICACAO_TITULOS_LINKS = "publicacao_titulos_links"
    PUBLICACAO_RESUMOS = "publicacao_resumos"
    PUBLICACAO_TRECHOS = "publicacao_trechos"
    RETENCAO = "retencao"
    USO_PROFISSIONAL = "uso_profissional"


CODIGO_DOCUMENTAL: Mapping[Modalidade, str] = {m: f"P{i:02d}" for i, m in enumerate(Modalidade, 1)}

_MODALIDADES_COLETA = frozenset(
    {
        Modalidade.COLETA_TITULOS_LINKS,
        Modalidade.COLETA_OUTROS_METADADOS,
        Modalidade.COLETA_TRECHOS,
        Modalidade.COLETA_INTEGRAL,
    }
)
# Modalidades que guardam dados ao longo do tempo: exigem prazo de retencao.
_MODALIDADES_COM_PRAZO = frozenset({Modalidade.ARMAZENAMENTO_PERSISTENTE, Modalidade.RETENCAO})


class CategoriaFonte(str, Enum):
    OPERACIONAL = "operacional"  # config/fontes.yaml
    CANDIDATA = "candidata"  # cadastro de candidatas (nunca elegivel para coleta)


class Finalidade(str, Enum):
    """Finalidades declaradas de uma operacao.

    - ``briefing_interno``: producao do briefing executivo para uso
      profissional da empresa (premissa conservadora: potencialmente comercial).
    - ``publicacao_publica_nao_monetizada``: disponibilizacao publica do
      briefing, sem monetizacao direta.

    Ambas ocorrem no contexto profissional do briefing; por isso toda
    modalidade exige tambem P15 (``uso_profissional``) autorizado PARA A MESMA
    finalidade. E uma premissa conservadora do projeto, nao uma afirmacao de
    obrigacao juridica universal.
    """

    BRIEFING_INTERNO = "briefing_interno"
    PUBLICACAO_PUBLICA_NAO_MONETIZADA = "publicacao_publica_nao_monetizada"


class TipoEvidencia(str, Enum):
    LICENCA = "licenca"
    TERMOS_DE_USO = "termos_de_uso"
    AUTORIZACAO_ESCRITA = "autorizacao_escrita"
    OUTRO_FUNDAMENTO_APROVADO = "outro_fundamento_aprovado"


class SituacaoRevisao(str, Enum):
    PENDENTE = "pendente"
    CONCLUIDA = "concluida"


class SituacaoAprovacao(str, Enum):
    PENDENTE = "pendente"
    APROVADA = "aprovada"
    NEGADA = "negada"


class SituacaoVigencia(str, Enum):
    ATIVA = "ativa"
    SUSPENSA = "suspensa"
    REVOGADA = "revogada"


class Motivo(str, Enum):
    """Motivos estruturados e estaveis das decisoes."""

    AUTORIZADA = "autorizada"
    ELIMINACAO_PERMITIDA = "eliminacao_permitida"
    FONTE_DESCONHECIDA = "fonte_desconhecida"
    FONTE_CANDIDATA = "fonte_candidata"
    FONTE_OPERACIONAL_DESABILITADA = "fonte_operacional_desabilitada"
    POLITICA_AUSENTE = "politica_ausente"
    MODALIDADE_DESCONHECIDA = "modalidade_desconhecida"
    AUTORIZACAO_AUSENTE = "autorizacao_ausente"
    APROVACAO_HUMANA_PENDENTE = "aprovacao_humana_pendente"
    APROVACAO_HUMANA_NEGADA = "aprovacao_humana_negada"
    ESCOPO_INCOMPATIVEL = "escopo_incompativel"
    METODO_INCOMPATIVEL = "metodo_incompativel"
    FINALIDADE_INCOMPATIVEL = "finalidade_incompativel"
    AUTORIZACAO_AINDA_NAO_VIGENTE = "autorizacao_ainda_nao_vigente"
    AUTORIZACAO_VENCIDA = "autorizacao_vencida"
    AUTORIZACAO_SUSPENSA = "autorizacao_suspensa"
    AUTORIZACAO_REVOGADA = "autorizacao_revogada"
    REVISAO_DOCUMENTAL_PENDENTE = "revisao_documental_pendente"
    CONDICOES_NAO_SATISFEITAS = "condicoes_nao_satisfeitas"


# --------------------------------------------------------------------------
# Validadores (erros como ErroValidacao; o carregador converte em ErroConfiguracao)
# --------------------------------------------------------------------------


def _id(valor: Any, campo: str) -> str:
    if not isinstance(valor, str) or not _ID_RE.match(valor):
        raise ErroValidacao(campo, f"identificador invalido {valor!r} (padrao: {_ID_RE.pattern})")
    return valor


def _texto(valor: Any, campo: str, *, opcional: bool = False) -> str | None:
    if valor is None and opcional:
        return None
    if not isinstance(valor, str) or not valor.strip():
        raise ErroValidacao(campo, "texto nao vazio obrigatorio")
    return valor


def _inteiro_positivo(valor: Any, campo: str, *, opcional: bool = True) -> int | None:
    if valor is None and opcional:
        return None
    # bool e subclasse de int: rejeitado explicitamente
    if type(valor) is not int or valor < 1:
        raise ErroValidacao(campo, "inteiro positivo obrigatorio (booleanos e textos nao sao aceitos)")
    return valor


def _enum(cls: type[Enum], valor: Any, campo: str) -> Any:
    if isinstance(valor, cls):
        return valor
    if not isinstance(valor, str):
        raise ErroValidacao(campo, f"texto esperado para {cls.__name__}")
    try:
        return cls(valor)
    except ValueError:
        validos = [m.value for m in cls]  # type: ignore[attr-defined]
        raise ErroValidacao(campo, f"valor desconhecido {valor!r}; validos: {validos}") from None


def _data(valor: Any, campo: str, *, opcional: bool = False) -> date | None:
    if valor is None and opcional:
        return None
    if isinstance(valor, date) and not isinstance(valor, datetime):
        return valor
    if not isinstance(valor, str) or not _DATA_RE.match(valor):
        raise ErroValidacao(campo, "data 'AAAA-MM-DD' entre aspas obrigatoria")
    try:
        return date.fromisoformat(valor)
    except ValueError:
        raise ErroValidacao(campo, f"data invalida {valor!r}") from None


def _datas_como_texto(dados: Mapping[str, Any], campo: str, chaves: Iterable[str]) -> None:
    """No YAML, datas devem vir entre aspas (evita conversao implicita do carregador)."""
    for chave in chaves:
        valor = dados.get(chave)
        if valor is not None and not isinstance(valor, str):
            raise ErroValidacao(f"{campo}.{chave}", "data 'AAAA-MM-DD' entre aspas obrigatoria")


def _tupla(valor: Any, campo: str, conv: Any, *, nao_vazia: bool = False) -> tuple:
    if not isinstance(valor, (list, tuple)):
        raise ErroValidacao(campo, "lista esperada")
    itens = tuple(conv(v, f"{campo}[{i}]") for i, v in enumerate(valor))
    if nao_vazia and not itens:
        raise ErroValidacao(campo, "lista nao vazia obrigatoria")
    if len(set(itens)) != len(itens):
        raise ErroValidacao(campo, "itens duplicados")
    return itens


def _chaves(dados: Any, campo: str, obrig: set[str], opc: set[str] = frozenset()) -> Mapping[str, Any]:  # type: ignore[assignment]
    if not isinstance(dados, Mapping):
        raise ErroValidacao(campo, "mapeamento esperado")
    faltando = sorted(obrig - set(dados))
    if faltando:
        raise ErroValidacao(campo, f"campos obrigatorios ausentes: {faltando}")
    extras = sorted(set(dados) - obrig - set(opc))
    if extras:
        raise ErroValidacao(campo, f"campos desconhecidos: {extras}")
    return dados


class TipoEscopo(str, Enum):
    """Semantica de um escopo de URL. O padrao e ``url_exata``; subarvore so se explicita."""

    URL_EXATA = "url_exata"
    SUBARVORE_CAMINHO = "subarvore_caminho"


_PORTA_PADRAO = {"https": 443}
_HEX = frozenset("0123456789abcdefABCDEF")


def _validar_utf8(sequencia: bytearray, campo: str) -> None:
    if sequencia:
        try:
            bytes(sequencia).decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise ErroValidacao(campo, "bytes codificados com '%' nao formam UTF-8 valido") from None


@dataclass(frozen=True)
class _UrlAnalisada:
    esquema: str
    host: str
    porta: int  # porta efetiva
    caminho: str
    consulta: str | None  # None = sem "?"


def _analisar_url(url: Any, campo: str) -> _UrlAnalisada:
    """Analise conservadora (sem normalizacao permissiva) de uma URL de escopo ou de contexto.

    Alem de :func:`briefing.models.validar_url` (https, sem credenciais, sem
    controle, host com ponto, porta valida), rejeita qualquer forma que um
    servidor remoto possa interpretar de modo diferente do parser local:
    fragmento, barra invertida, curinga, caracteres fora do ASCII, ``;``,
    segmentos vazios, ``.`` e ``..``, ``%`` malformado e QUALQUER caractere
    ASCII codificado com ``%`` (ex.: ``%2e``, ``%2f``, ``%5c``, ``%25``, que
    tambem cobre codificacao dupla). Bytes nao ASCII codificados (``%C3%A9``)
    sao aceitos somente se cada sequencia contigua for UTF-8 estrito, e sao
    comparados literalmente. Nada e decodificado nem resolvido.
    """
    if isinstance(url, str):
        for proibido, motivo in (("#", "fragmento"), ("\\", "barra invertida"), ("*", "curinga")):
            if proibido in url:
                raise ErroValidacao(campo, f"URL com {motivo} nao e aceita")
        if not url.isascii():
            raise ErroValidacao(campo, "URL com caractere nao ASCII (use codificacao %XX)")
    url = validar_url(url, campo)
    partes = urlsplit(url)
    esquema = partes.scheme.lower()
    host = partes.hostname or ""
    if host.endswith(".") or "%" in host or partes.netloc.lower().split(":")[0] != host:
        raise ErroValidacao(campo, "host ambiguo")
    caminho = partes.path
    if not caminho.startswith("/"):
        raise ErroValidacao(campo, "caminho deve comecar com '/'")
    if ";" in caminho:
        raise ErroValidacao(campo, "';' no caminho nao e aceito (parametros de caminho ambiguos)")
    segmentos = caminho[1:].split("/")
    for i, seg in enumerate(segmentos):
        if seg == "" and i != len(segmentos) - 1:
            raise ErroValidacao(campo, "segmento vazio ('//') nao e aceito")
        if seg in (".", ".."):
            raise ErroValidacao(campo, "segmentos '.' e '..' nao sao aceitos")
    if url.endswith("?"):
        raise ErroValidacao(campo, "'?' sem consulta e ambiguo")
    alvo = caminho + ("?" + partes.query if partes.query else "")
    # Cada sequencia contigua de bytes %XX deve formar UTF-8 estrito (sem bytes
    # soltos, truncamento, formas longas, surrogates ou valores > U+10FFFF).
    # A decodificacao serve so a validacao; a URL continua comparada literalmente.
    sequencia = bytearray()
    i = 0
    while i < len(alvo):
        if alvo[i] == "%":
            par = alvo[i + 1:i + 3]
            if len(par) != 2 or not set(par) <= _HEX:
                raise ErroValidacao(campo, "codificacao '%' malformada")
            if int(par, 16) < 0x80:
                raise ErroValidacao(campo, "caractere ASCII codificado com '%' e ambiguo (ex.: %2e, %2f, %25)")
            sequencia.append(int(par, 16))
            i += 3
            continue
        _validar_utf8(sequencia, campo)
        sequencia.clear()
        i += 1
    _validar_utf8(sequencia, campo)
    porta = partes.port if partes.port is not None else _PORTA_PADRAO[esquema]
    return _UrlAnalisada(esquema, host, porta, caminho, partes.query if partes.query else None)


@dataclass(frozen=True)
class EscopoUrl:
    """Escopo de URL de uma autorizacao.

    - ``url_exata`` (padrao): esquema, host, porta efetiva, caminho e consulta
      devem coincidir exatamente (comparacao literal, sem normalizacao).
    - ``subarvore_caminho`` (somente explicita): o caminho autorizado e seus
      descendentes por limite de segmento (``/noticias`` abrange
      ``/noticias/x``, nunca ``/noticias-restritas``); nao admite consulta,
      nem no escopo nem na URL avaliada.

    Em ambos os tipos, o escopo nao pode equivaler ao dominio inteiro.
    """

    url: str
    tipo: TipoEscopo = TipoEscopo.URL_EXATA

    def __post_init__(self) -> None:
        object.__setattr__(self, "tipo", _enum(TipoEscopo, self.tipo, "tipo"))
        u = _analisar_url(self.url, "url")
        if u.caminho == "/" and u.consulta is None:
            raise ErroValidacao("url", "escopo generico (dominio inteiro) nao e aceito; informe caminho ou produto")
        if self.tipo is TipoEscopo.SUBARVORE_CAMINHO and u.consulta is not None:
            raise ErroValidacao("url", "subarvore_caminho nao admite consulta; use url_exata")

    def abrange(self, url: str) -> bool:
        """Verdadeiro somente se ``url`` esta no escopo. URLs ambiguas nunca estao."""
        try:
            u = _analisar_url(url, "url")
        except ErroValidacao:
            return False
        e = _analisar_url(self.url, "url")
        if (u.esquema, u.host, u.porta) != (e.esquema, e.host, e.porta):
            return False
        if self.tipo is TipoEscopo.URL_EXATA:
            return (u.caminho, u.consulta) == (e.caminho, e.consulta)
        if u.consulta is not None:
            return False
        base = e.caminho.rstrip("/")
        return u.caminho == e.caminho or u.caminho.startswith(base + "/")


def _escopo_url(valor: Any, campo: str) -> EscopoUrl:
    """Aceita EscopoUrl, mapeamento ``{url, tipo?}`` ou texto (texto = ``url_exata``)."""
    try:
        if isinstance(valor, EscopoUrl):
            return valor
        if isinstance(valor, str):
            return EscopoUrl(valor)
        d = _chaves(valor, campo, {"url"}, {"tipo"})
        return EscopoUrl(d["url"], d.get("tipo", TipoEscopo.URL_EXATA))
    except ErroValidacao as exc:
        if exc.campo.startswith(campo):
            raise
        raise ErroValidacao(f"{campo}.{exc.campo}", exc.motivo) from None


# --------------------------------------------------------------------------
# Contratos de evidencia, aprovacao e autorizacao
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class EvidenciaDocumental:
    """Documento que fundamenta uma autorizacao. O hash, sozinho, nao autoriza nada.

    ``data_documento`` e ``sha256`` sao opcionais: ausencia e preservada (nunca
    inventada). ``data_consulta`` e obrigatoria.
    """

    tipo: TipoEvidencia
    documento: str
    url: str
    data_consulta: date
    limitacoes: str
    versao: str | None = None
    data_documento: date | None = None
    sha256: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "tipo", _enum(TipoEvidencia, self.tipo, "tipo"))
        _texto(self.documento, "documento")
        validar_url(self.url, "url")
        object.__setattr__(self, "data_consulta", _data(self.data_consulta, "data_consulta"))
        _texto(self.limitacoes, "limitacoes")
        _texto(self.versao, "versao", opcional=True)
        object.__setattr__(self, "data_documento", _data(self.data_documento, "data_documento", opcional=True))
        if self.sha256 is not None and (not isinstance(self.sha256, str) or not _SHA256_RE.match(self.sha256)):
            raise ErroValidacao("sha256", "SHA-256 hexadecimal minusculo com 64 caracteres")
        if self.data_documento is not None and self.data_documento > self.data_consulta:
            raise ErroValidacao("data_documento", "posterior a data da consulta")

    @classmethod
    def from_dict(cls, dados: Any, campo: str = "evidencia") -> "EvidenciaDocumental":
        d = _chaves(dados, campo, {"tipo", "documento", "url", "data_consulta", "limitacoes"},
                    {"versao", "data_documento", "sha256"})
        _datas_como_texto(d, campo, ("data_consulta", "data_documento"))
        return cls(**d)


@dataclass(frozen=True)
class AprovacaoHumana:
    """Decisao humana explicita. Pendente nao tem responsavel nem data; decidida exige ambos."""

    situacao: SituacaoAprovacao
    responsavel: str | None = None
    data_decisao: date | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "situacao", _enum(SituacaoAprovacao, self.situacao, "situacao"))
        _texto(self.responsavel, "responsavel", opcional=True)
        object.__setattr__(self, "data_decisao", _data(self.data_decisao, "data_decisao", opcional=True))
        if self.situacao is SituacaoAprovacao.PENDENTE:
            if self.responsavel is not None or self.data_decisao is not None:
                raise ErroValidacao("situacao", "aprovacao pendente nao pode ter responsavel nem data de decisao")
        elif self.responsavel is None or self.data_decisao is None:
            raise ErroValidacao("situacao", "aprovacao humana incompleta: responsavel e data_decisao obrigatorios")

    @classmethod
    def from_dict(cls, dados: Any, campo: str = "aprovacao") -> "AprovacaoHumana":
        d = _chaves(dados, campo, {"situacao"}, {"responsavel", "data_decisao"})
        _datas_como_texto(d, campo, ("data_decisao",))
        return cls(**d)


@dataclass(frozen=True)
class Autorizacao:
    """Registro de autorizacao de UMA modalidade para UMA fonte, com escopo definido.

    Um registro pode existir com revisao ou aprovacao pendente (documentacao em
    andamento); o motor o trata como bloqueio. Nao ha registro sem evidencia.
    """

    modalidade: Modalidade
    finalidades: tuple[Finalidade, ...]
    campos: tuple[str, ...]
    evidencias: tuple[EvidenciaDocumental, ...]
    revisao_documental: SituacaoRevisao
    aprovacao: AprovacaoHumana
    valida_de: date
    valida_ate: date
    metodos: tuple[CollectionMethod, ...] = ()
    escopo_urls: tuple[EscopoUrl, ...] = ()
    produtos: tuple[str, ...] = ()
    vigencia: SituacaoVigencia = SituacaoVigencia.ATIVA
    atribuicao: str | None = None
    limite_requisicoes_dia: int | None = None
    prazo_retencao_dias: int | None = None
    limitacoes: str | None = None

    def __post_init__(self) -> None:
        m = _enum(Modalidade, self.modalidade, "modalidade")
        object.__setattr__(self, "modalidade", m)
        object.__setattr__(self, "finalidades",
                           _tupla(self.finalidades, "finalidades", lambda v, c: _enum(Finalidade, v, c), nao_vazia=True))
        object.__setattr__(self, "campos", _tupla(self.campos, "campos", _id))
        if not self.campos and m is not Modalidade.USO_PROFISSIONAL:
            raise ErroValidacao("campos", "campos de dados abrangidos obrigatorios")
        ev = self.evidencias
        if not isinstance(ev, (list, tuple)) or not ev:
            raise ErroValidacao("evidencias", "autorizacao sem evidencia documental nao e aceita")
        if not all(isinstance(e, EvidenciaDocumental) for e in ev):
            raise ErroValidacao("evidencias", "EvidenciaDocumental esperada")
        object.__setattr__(self, "evidencias", tuple(ev))
        object.__setattr__(self, "revisao_documental", _enum(SituacaoRevisao, self.revisao_documental, "revisao_documental"))
        if not isinstance(self.aprovacao, AprovacaoHumana):
            raise ErroValidacao("aprovacao", "AprovacaoHumana esperada")
        object.__setattr__(self, "valida_de", _data(self.valida_de, "valida_de"))
        object.__setattr__(self, "valida_ate", _data(self.valida_ate, "valida_ate"))
        object.__setattr__(self, "metodos",
                           _tupla(self.metodos, "metodos", lambda v, c: _enum(CollectionMethod, v, c)))
        object.__setattr__(self, "escopo_urls", _tupla(self.escopo_urls, "escopo_urls", _escopo_url))
        object.__setattr__(self, "produtos", _tupla(self.produtos, "produtos", _id))
        object.__setattr__(self, "vigencia", _enum(SituacaoVigencia, self.vigencia, "vigencia"))
        _texto(self.atribuicao, "atribuicao", opcional=True)
        _texto(self.limitacoes, "limitacoes", opcional=True)
        _inteiro_positivo(self.limite_requisicoes_dia, "limite_requisicoes_dia")
        _inteiro_positivo(self.prazo_retencao_dias, "prazo_retencao_dias")

        # Coerencia (combinacoes contraditorias sao rejeitadas)
        if m in _MODALIDADES_COLETA and not self.metodos:
            raise ErroValidacao("metodos", "modalidade de coleta exige metodo(s) de coleta")
        if m not in _MODALIDADES_COLETA and self.metodos:
            raise ErroValidacao("metodos", "metodo de coleta so se aplica as modalidades de coleta")
        if not self.escopo_urls and not self.produtos:
            raise ErroValidacao("escopo_urls", "escopo obrigatorio: URLs especificas ou produtos")
        if m in _MODALIDADES_COM_PRAZO and self.prazo_retencao_dias is None:
            raise ErroValidacao("prazo_retencao_dias", "obrigatorio para armazenamento persistente e retencao")
        if self.valida_ate < self.valida_de:
            raise ErroValidacao("valida_ate", "anterior a valida_de")
        consulta_max = max(e.data_consulta for e in self.evidencias)
        decidida = self.aprovacao.situacao is not SituacaoAprovacao.PENDENTE
        if decidida:
            if self.revisao_documental is not SituacaoRevisao.CONCLUIDA:
                raise ErroValidacao("aprovacao", "decisao humana registrada com revisao documental pendente")
            if self.aprovacao.data_decisao < consulta_max:  # type: ignore[operator]
                raise ErroValidacao("aprovacao.data_decisao", "anterior a consulta da evidencia")
            if self.aprovacao.data_decisao > self.valida_de:  # type: ignore[operator]
                raise ErroValidacao("valida_de", "validade iniciada antes da decisao humana")
        elif self.vigencia is not SituacaoVigencia.ATIVA:
            raise ErroValidacao("vigencia", "suspensao ou revogacao exige decisao humana registrada")

    @classmethod
    def from_dict(cls, dados: Any, campo: str = "autorizacao") -> "Autorizacao":
        obrig = {"modalidade", "finalidades", "campos", "evidencias", "revisao_documental", "aprovacao",
                 "valida_de", "valida_ate"}
        opc = {"metodos", "escopo_urls", "produtos", "vigencia", "atribuicao", "limite_requisicoes_dia",
               "prazo_retencao_dias", "limitacoes"}
        d = dict(_chaves(dados, campo, obrig, opc))
        _datas_como_texto(d, campo, ("valida_de", "valida_ate"))
        evid = d.pop("evidencias")
        if not isinstance(evid, list):
            raise ErroValidacao(f"{campo}.evidencias", "lista esperada")
        d["evidencias"] = tuple(EvidenciaDocumental.from_dict(e, f"{campo}.evidencias[{i}]") for i, e in enumerate(evid))
        d["aprovacao"] = AprovacaoHumana.from_dict(d["aprovacao"], f"{campo}.aprovacao")
        return cls(**d)


@dataclass(frozen=True)
class PoliticaFonte:
    source_id: str
    categoria: CategoriaFonte
    autorizacoes: tuple[Autorizacao, ...] = ()

    def __post_init__(self) -> None:
        _id(self.source_id, "source_id")
        object.__setattr__(self, "categoria", _enum(CategoriaFonte, self.categoria, "categoria"))
        if not isinstance(self.autorizacoes, (list, tuple)) or not all(
            isinstance(a, Autorizacao) for a in self.autorizacoes
        ):
            raise ErroValidacao("autorizacoes", "lista de Autorizacao esperada")
        object.__setattr__(self, "autorizacoes", tuple(self.autorizacoes))
        vistos = [a.modalidade for a in self.autorizacoes]
        repetidas = sorted({m.value for m in vistos if vistos.count(m) > 1})
        if repetidas:
            raise ErroValidacao("autorizacoes", f"mais de um registro para a mesma modalidade: {repetidas}")

    def autorizacao(self, modalidade: Modalidade) -> Autorizacao | None:
        for a in self.autorizacoes:
            if a.modalidade is modalidade:
                return a
        return None


@dataclass(frozen=True)
class PoliticaPermissoes:
    """Politicas por fonte + estado dos cadastros (habilitacao e categoria).

    Elegibilidade operacional e cumulativa: presenca no cadastro operacional
    validado, ``enabled: true``, nao ser candidata, politica valida e
    autorizacoes aplicaveis. Ausencia da lista de candidatas NAO torna uma
    fonte elegivel: fora do cadastro operacional ela e ``fonte_desconhecida``.
    """

    versao: int
    politicas: Mapping[str, PoliticaFonte]
    operacionais: Mapping[str, bool]  # source_id -> enabled (config/fontes.yaml)
    candidatas: frozenset[str]

    def __post_init__(self) -> None:
        """Coerencia interna (defesa em profundidade alem de :func:`validar_permissoes`)."""
        if type(self.versao) is not int or self.versao != VERSAO_PERMISSOES:
            raise ErroValidacao("versao", f"versao inteira {VERSAO_PERMISSOES} esperada")
        if not isinstance(self.operacionais, Mapping) or not all(
            isinstance(k, str) and isinstance(v, bool) for k, v in self.operacionais.items()
        ):
            raise ErroValidacao("operacionais", "mapeamento source_id -> bool esperado")
        if not isinstance(self.candidatas, frozenset) or not all(isinstance(c, str) for c in self.candidatas):
            raise ErroValidacao("candidatas", "frozenset de source_id esperado")
        comuns = sorted(set(self.operacionais) & self.candidatas)
        if comuns:
            raise ErroValidacao("candidatas", f"source_id operacional e candidata ao mesmo tempo: {comuns}")
        for sid, pol in self.politicas.items():
            if not isinstance(pol, PoliticaFonte) or pol.source_id != sid:
                raise ErroValidacao(f"politicas.{sid}", "PoliticaFonte do mesmo source_id esperada")
            if sid in self.operacionais:
                esperado = CategoriaFonte.OPERACIONAL
            elif sid in self.candidatas:
                esperado = CategoriaFonte.CANDIDATA
            else:
                raise ErroValidacao(f"politicas.{sid}", "politica para fonte ausente dos cadastros")
            if pol.categoria is not esperado:
                raise ErroValidacao(f"politicas.{sid}", f"categoria divergente do cadastro ({esperado.value})")
        # Copias defensivas expostas somente para leitura (dataclass congelada nao
        # impede mutacao de dicionarios internos).
        object.__setattr__(self, "politicas", MappingProxyType(dict(self.politicas)))
        object.__setattr__(self, "operacionais", MappingProxyType(dict(self.operacionais)))

    def combinacoes(self) -> tuple[tuple[str, Modalidade], ...]:
        """Todas as combinacoes fonte x modalidade, em ordem deterministica."""
        return tuple((sid, m) for sid in sorted(self.politicas) for m in Modalidade)


# --------------------------------------------------------------------------
# Contexto e decisoes
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ContextoOperacao:
    """Operacao pretendida. ``momento`` e fornecido pelo chamador (relogio controlado).

    Condicoes verificaveis: ``atribuicao_garantida`` (a saida preserva a
    atribuicao exigida), ``requisicoes_no_dia`` (incluindo a atual) e
    ``dias_retencao`` (prazo pretendido de guarda).
    """

    source_id: str
    modalidade: Modalidade | str
    finalidade: Finalidade
    momento: datetime
    metodo: CollectionMethod | None = None
    url: str | None = None
    produto: str | None = None
    campos: tuple[str, ...] = ()
    atribuicao_garantida: bool = False
    requisicoes_no_dia: int | None = None
    dias_retencao: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.source_id, str) or not self.source_id:
            raise ErroValidacao("source_id", "texto nao vazio obrigatorio")
        if not isinstance(self.modalidade, (Modalidade, str)):
            raise ErroValidacao("modalidade", "Modalidade ou texto esperado")
        object.__setattr__(self, "finalidade", _enum(Finalidade, self.finalidade, "finalidade"))
        if not isinstance(self.momento, datetime) or self.momento.utcoffset() is None:
            raise ErroValidacao("momento", "datetime com fuso obrigatorio")
        if self.metodo is not None:
            object.__setattr__(self, "metodo", _enum(CollectionMethod, self.metodo, "metodo"))
        if self.url is not None:
            validar_url(self.url, "url")
        if self.produto is not None:
            _id(self.produto, "produto")
        object.__setattr__(self, "campos", _tupla(self.campos, "campos", _id))
        if not isinstance(self.atribuicao_garantida, bool):
            raise ErroValidacao("atribuicao_garantida", "valor booleano obrigatorio")
        if self.requisicoes_no_dia is not None:
            _inteiro_positivo(self.requisicoes_no_dia, "requisicoes_no_dia")
        if self.dias_retencao is not None:
            _inteiro_positivo(self.dias_retencao, "dias_retencao")

    def com_modalidade(self, modalidade: Modalidade) -> "ContextoOperacao":
        dados = {k: getattr(self, k) for k in self.__dataclass_fields__}
        dados["modalidade"] = modalidade
        return ContextoOperacao(**dados)


@dataclass(frozen=True)
class Decisao:
    permitido: bool
    motivo: Motivo
    source_id: str
    modalidade: str
    detalhe: str = ""
    evidencias: tuple[str, ...] = ()  # URLs das evidencias consideradas
    responsavel: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "permitido": self.permitido,
            "motivo": self.motivo.value,
            "source_id": self.source_id,
            "modalidade": self.modalidade,
            "detalhe": self.detalhe,
            "evidencias": list(self.evidencias),
            "responsavel": self.responsavel,
        }


@dataclass(frozen=True)
class DecisaoComposta:
    """Decisao de uma operacao que depende de varias modalidades (todas obrigatorias)."""

    permitido: bool
    decisoes: tuple[Decisao, ...]

    @property
    def bloqueios(self) -> tuple[Decisao, ...]:
        return tuple(d for d in self.decisoes if not d.permitido)


# Pre-requisitos cumulativos (cada um avaliado com sua PROPRIA autorizacao; nunca deduzidos).
_PRE_REQUISITOS: Mapping[Modalidade, tuple[Modalidade, ...]] = {
    Modalidade.ARMAZENAMENTO_PERSISTENTE: (Modalidade.RETENCAO,),
    Modalidade.ENVIO_IA_TRECHOS: (Modalidade.COLETA_TRECHOS,),
    Modalidade.ENVIO_IA_INTEGRAL: (Modalidade.COLETA_INTEGRAL,),
    Modalidade.PUBLICACAO_TRECHOS: (Modalidade.COLETA_TRECHOS,),
    Modalidade.PUBLICACAO_TITULOS_LINKS: (Modalidade.COLETA_TITULOS_LINKS,),
    Modalidade.PUBLICACAO_RESUMOS: (Modalidade.GERACAO_RESUMOS,),
}


def requisitos(modalidade: Modalidade) -> tuple[Modalidade, ...]:
    """Modalidades exigidas cumulativamente para realizar ``modalidade``.

    Premissa conservadora: toda modalidade exige tambem ``uso_profissional``;
    armazenamento persistente exige ``retencao``; envio de trechos/integral a IA
    e publicacao de trechos ou de titulos/links exigem a respectiva coleta;
    publicacao de resumos exige tambem a geracao (e a geracao NAO autoriza a
    publicacao). Nao ha deducao no sentido inverso (nenhuma modalidade implica
    outra).

    Exigir a autorizacao VIGENTE de coleta nao comprova a PROCEDENCIA de um
    conteudo ja obtido (que foi coletado de forma autorizada, quando e sob qual
    registro). A rastreabilidade por conteudo fica para fase futura.
    """
    modalidade = _enum(Modalidade, modalidade, "modalidade")
    req = [modalidade, *_PRE_REQUISITOS.get(modalidade, ())]
    if modalidade is not Modalidade.USO_PROFISSIONAL:
        req.append(Modalidade.USO_PROFISSIONAL)
    return tuple(req)


def _negar(ctx: ContextoOperacao, motivo: Motivo, detalhe: str = "", aut: Autorizacao | None = None) -> Decisao:
    mod = ctx.modalidade.value if isinstance(ctx.modalidade, Modalidade) else str(ctx.modalidade)
    return Decisao(False, motivo, ctx.source_id, mod, detalhe,
                   tuple(e.url for e in aut.evidencias) if aut else (),
                   aut.aprovacao.responsavel if aut else None)


def avaliar(politica: PoliticaPermissoes, ctx: ContextoOperacao) -> Decisao:
    """Decisao de UMA modalidade isolada. Deterministico; nao executa nada.

    Resultado favoravel aqui NAO autoriza uma operacao: a execucao futura deve
    usar :func:`autorizar` (ou interface equivalente), que exige todas as
    modalidades cumulativas de :func:`requisitos`.
    """
    sid = ctx.source_id
    if sid not in politica.operacionais and sid not in politica.candidatas:
        return _negar(ctx, Motivo.FONTE_DESCONHECIDA)
    try:
        mod = _enum(Modalidade, ctx.modalidade, "modalidade")
    except ErroValidacao:
        return _negar(ctx, Motivo.MODALIDADE_DESCONHECIDA)
    ctx = ctx if ctx.modalidade is mod else ctx.com_modalidade(mod)
    if sid in politica.candidatas:
        return _negar(ctx, Motivo.FONTE_CANDIDATA, "candidata nao e elegivel sem promocao formal ao cadastro operacional")
    pol = politica.politicas.get(sid)
    if pol is None:
        return _negar(ctx, Motivo.POLITICA_AUSENTE)
    if not politica.operacionais[sid]:
        return _negar(ctx, Motivo.FONTE_OPERACIONAL_DESABILITADA)
    aut = pol.autorizacao(mod)
    if aut is None:
        return _negar(ctx, Motivo.AUTORIZACAO_AUSENTE)
    if aut.vigencia is SituacaoVigencia.REVOGADA:
        return _negar(ctx, Motivo.AUTORIZACAO_REVOGADA, aut=aut)
    if aut.vigencia is SituacaoVigencia.SUSPENSA:
        return _negar(ctx, Motivo.AUTORIZACAO_SUSPENSA, aut=aut)
    if aut.revisao_documental is not SituacaoRevisao.CONCLUIDA:
        return _negar(ctx, Motivo.REVISAO_DOCUMENTAL_PENDENTE, aut=aut)
    if aut.aprovacao.situacao is SituacaoAprovacao.PENDENTE:
        return _negar(ctx, Motivo.APROVACAO_HUMANA_PENDENTE, aut=aut)
    if aut.aprovacao.situacao is SituacaoAprovacao.NEGADA:
        return _negar(ctx, Motivo.APROVACAO_HUMANA_NEGADA, aut=aut)
    dia = ctx.momento.astimezone(ZoneInfo(FUSO_REFERENCIA)).date()
    if dia < aut.valida_de:
        return _negar(ctx, Motivo.AUTORIZACAO_AINDA_NAO_VIGENTE, f"vigente a partir de {aut.valida_de}", aut)
    if dia > aut.valida_ate:
        return _negar(ctx, Motivo.AUTORIZACAO_VENCIDA, f"vencida em {aut.valida_ate}", aut)
    if ctx.finalidade not in aut.finalidades:
        return _negar(ctx, Motivo.FINALIDADE_INCOMPATIVEL, aut=aut)
    if mod in _MODALIDADES_COLETA and (ctx.metodo is None or ctx.metodo not in aut.metodos):
        return _negar(ctx, Motivo.METODO_INCOMPATIVEL, aut=aut)
    # Escopo: cada dimensao informada deve estar contida no escopo autorizado e
    # pelo menos uma dimensao deve coincidir. Coleta exige URL dentro do escopo.
    if ctx.url is not None:
        try:
            _analisar_url(ctx.url, "url")
        except ErroValidacao as exc:
            return _negar(ctx, Motivo.ESCOPO_INCOMPATIVEL, f"URL ambigua ou insegura: {exc.motivo}", aut)
    url_ok = ctx.url is not None and any(e.abrange(ctx.url) for e in aut.escopo_urls)
    produto_ok = ctx.produto is not None and ctx.produto in aut.produtos
    if ctx.url is not None and aut.escopo_urls and not url_ok:
        return _negar(ctx, Motivo.ESCOPO_INCOMPATIVEL, "URL fora do escopo autorizado", aut)
    if ctx.produto is not None and aut.produtos and not produto_ok:
        return _negar(ctx, Motivo.ESCOPO_INCOMPATIVEL, "produto fora do escopo autorizado", aut)
    if mod in _MODALIDADES_COLETA and not url_ok:
        return _negar(ctx, Motivo.ESCOPO_INCOMPATIVEL, "coleta exige URL dentro do escopo autorizado", aut)
    if not (url_ok or produto_ok):
        return _negar(ctx, Motivo.ESCOPO_INCOMPATIVEL, "URL ou produto fora do escopo autorizado", aut)
    fora = sorted(set(ctx.campos) - set(aut.campos))
    if fora and not (mod is Modalidade.USO_PROFISSIONAL and not aut.campos):
        return _negar(ctx, Motivo.ESCOPO_INCOMPATIVEL, f"campos nao abrangidos: {fora}", aut)
    if aut.atribuicao is not None and not ctx.atribuicao_garantida:
        return _negar(ctx, Motivo.CONDICOES_NAO_SATISFEITAS, "atribuicao exigida nao garantida", aut)
    if aut.limite_requisicoes_dia is not None and (
        ctx.requisicoes_no_dia is None or ctx.requisicoes_no_dia > aut.limite_requisicoes_dia
    ):
        return _negar(ctx, Motivo.CONDICOES_NAO_SATISFEITAS, "limite de requisicoes diarias", aut)
    if aut.prazo_retencao_dias is not None and mod in (_MODALIDADES_COM_PRAZO | {Modalidade.ARMAZENAMENTO_TEMPORARIO}):
        if ctx.dias_retencao is None or ctx.dias_retencao > aut.prazo_retencao_dias:
            return _negar(ctx, Motivo.CONDICOES_NAO_SATISFEITAS, "prazo de retencao excedido ou nao informado", aut)
    return Decisao(True, Motivo.AUTORIZADA, sid, mod.value, "",
                   tuple(e.url for e in aut.evidencias), aut.aprovacao.responsavel)


def autorizar(politica: PoliticaPermissoes, ctx: ContextoOperacao) -> DecisaoComposta:
    """Decisao de uma OPERACAO: a modalidade pedida e todos os seus :func:`requisitos`.

    E a interface que a execucao futura deve consultar. Sem fallback: um
    bloqueio nunca e trocado por outra modalidade menos restritiva.
    """
    try:
        mods = requisitos(ctx.modalidade)  # type: ignore[arg-type]
    except ErroValidacao:
        return DecisaoComposta(False, (avaliar(politica, ctx),))
    decisoes = tuple(avaliar(politica, ctx.com_modalidade(m)) for m in mods)
    return DecisaoComposta(all(d.permitido for d in decisoes), decisoes)


def avaliar_eliminacao(source_id: str) -> Decisao:
    """Eliminacao segura de dados ja guardados: nunca depende de autorizacao.

    A ausencia de autorizacao de retencao impede GUARDAR, nunca APAGAR. Esta
    funcao representa exclusivamente uma decisao de conformidade: nao apaga
    nada, nao concede acesso ao sistema de arquivos e nao autoriza excluir
    recursos arbitrarios. A futura implementacao devera restringir a exclusao
    aos dados gerenciados pelo proprio pipeline.
    """
    if not isinstance(source_id, str) or not source_id:
        raise ErroValidacao("source_id", "texto nao vazio obrigatorio")
    return Decisao(True, Motivo.ELIMINACAO_PERMITIDA, source_id, Modalidade.RETENCAO.value,
                   "eliminacao segura nao depende de autorizacao de retencao")


# --------------------------------------------------------------------------
# Carregamento
# --------------------------------------------------------------------------


def _converter(arquivo: Path, prefixo: str, fn: Any, *args: Any) -> Any:
    try:
        return fn(*args)
    except ErroValidacao as exc:
        campo = exc.campo if exc.campo.startswith(prefixo) else f"{prefixo}.{exc.campo}"
        raise ErroConfiguracao(arquivo, campo, exc.motivo) from None
    except TypeError as exc:  # argumentos inesperados ao construir dataclasses
        raise ErroConfiguracao(arquivo, prefixo, f"estrutura invalida ({exc})") from None


def validar_permissoes(
    dados: Any,
    *,
    operacionais: Mapping[str, bool],
    candidatas: Iterable[str] | None = None,
    arquivo: str | Path = "<memoria>",
) -> PoliticaPermissoes:
    """Valida o conteudo de ``permissoes_fontes.yaml``.

    A secao ``operacionais`` deve coincidir exatamente com o cadastro
    operacional informado (``source_id`` -> ``enabled``). A secao
    ``candidatas`` e a lista de bloqueio das fontes candidatas: se
    ``candidatas`` for informado, deve coincidir exatamente com ele; caso
    contrario, os identificadores da propria secao sao usados (o pacote nao le
    o cadastro de candidatas; a correspondencia e verificada nos testes).
    """
    arq = Path(arquivo)
    for sid, hab in operacionais.items():
        if not isinstance(hab, bool):
            raise ErroConfiguracao(arq, f"operacionais.{sid}", "habilitacao deve ser booleana")
    externas = None if candidatas is None else frozenset(candidatas)
    if externas is not None:
        comuns = sorted(set(operacionais) & externas)
        if comuns:
            raise ErroConfiguracao(arq, "cadastros", f"source_id operacional e candidata ao mesmo tempo: {comuns}")
    if not isinstance(dados, Mapping):
        raise ErroConfiguracao(arq, "<raiz>", "mapeamento esperado")
    raiz = _converter(arq, "<raiz>", _chaves, dados, "<raiz>", {"versao", "padrao", "operacionais", "candidatas"})
    if type(raiz["versao"]) is not int or raiz["versao"] != VERSAO_PERMISSOES:
        raise ErroConfiguracao(arq, "versao", f"versao inteira {VERSAO_PERMISSOES} esperada")
    if raiz["padrao"] != "negar":
        raise ErroConfiguracao(arq, "padrao", "somente 'negar' e aceito")

    politicas: dict[str, PoliticaFonte] = {}
    vistas: dict[str, set[str]] = {}
    for secao, categoria in (("operacionais", CategoriaFonte.OPERACIONAL), ("candidatas", CategoriaFonte.CANDIDATA)):
        itens = raiz[secao]
        if not isinstance(itens, list):
            raise ErroConfiguracao(arq, secao, "lista esperada")
        vistos = vistas.setdefault(secao, set())
        for i, item in enumerate(itens):
            pref = f"{secao}[{i}]"
            item = _converter(arq, pref, _chaves, item, pref, {"source_id"}, {"autorizacoes"})
            sid = _converter(arq, pref, _id, item["source_id"], f"{pref}.source_id")
            if sid in politicas:
                raise ErroConfiguracao(arq, f"{pref}.source_id", f"source_id duplicado {sid!r}")
            if categoria is CategoriaFonte.OPERACIONAL and sid not in operacionais:
                motivo = ("registrada na secao errada (fonte candidata)" if externas and sid in externas
                          else "source_id desconhecido no cadastro operacional")
                raise ErroConfiguracao(arq, f"{pref}.source_id", f"{motivo}: {sid!r}")
            if categoria is CategoriaFonte.CANDIDATA:
                if sid in operacionais:
                    raise ErroConfiguracao(arq, f"{pref}.source_id",
                                           f"registrada na secao errada (fonte operacional): {sid!r}")
                if externas is not None and sid not in externas:
                    raise ErroConfiguracao(arq, f"{pref}.source_id", f"source_id desconhecido nas candidatas: {sid!r}")
            vistos.add(sid)
            auts_raw = item.get("autorizacoes", [])
            if not isinstance(auts_raw, list):
                raise ErroConfiguracao(arq, f"{secao}.{sid}.autorizacoes", "lista esperada")
            auts = tuple(
                _converter(arq, f"{secao}.{sid}.autorizacoes[{j}]", Autorizacao.from_dict, a,
                           f"{secao}.{sid}.autorizacoes[{j}]")
                for j, a in enumerate(auts_raw)
            )
            politicas[sid] = _converter(arq, f"{secao}.{sid}", PoliticaFonte, sid, categoria, auts)
    for secao, esperados in (("operacionais", set(operacionais)),
                             ("candidatas", set(externas) if externas is not None else None)):
        if esperados is None:
            continue
        faltando = sorted(esperados - vistas[secao])
        if faltando:
            raise ErroConfiguracao(arq, secao, f"registros obrigatorios ausentes: {faltando}")
    return PoliticaPermissoes(VERSAO_PERMISSOES, dict(politicas), dict(operacionais), frozenset(vistas["candidatas"]))


def carregar_permissoes(
    caminho: str | Path, *, operacionais: Mapping[str, bool], candidatas: Iterable[str] | None = None
) -> PoliticaPermissoes:
    """Le ``permissoes_fontes.yaml`` (YAML seguro) e valida contra os cadastros informados."""
    arquivo = Path(caminho)
    return validar_permissoes(carregar_yaml(arquivo), operacionais=operacionais, candidatas=candidatas,
                              arquivo=arquivo)


def carregar_politica_permissoes(
    diretorio: str | Path | None = None, *, ambiente: Mapping[str, str] | None = None
) -> PoliticaPermissoes:
    """Carrega a politica real a partir do diretorio de configuracao resolvido.

    Usa :func:`briefing.configuracao.carregar_configuracao` sem alterar seu
    contrato (temas, fontes e regras) e le em seguida ``permissoes_fontes.yaml``
    do MESMO diretorio. Nao depende do cwd. O cadastro de candidatas nao e
    lido pelo pacote (invariante historica); os testes verificam que a lista
    de bloqueio coincide com ele.
    """
    cfg = carregar_configuracao(diretorio, ambiente=ambiente)
    arq = cfg.diretorio / ARQUIVO_PERMISSOES
    if not arq.is_file():
        raise ErroConfiguracao(arq, cfg.origem, f"arquivo obrigatorio ausente: {ARQUIVO_PERMISSOES}")
    operacionais = {sid: fonte.enabled for sid, fonte in cfg.fontes.items()}
    return carregar_permissoes(arq, operacionais=operacionais)


def impressao_digital(politica: PoliticaPermissoes) -> str:
    """SHA-256 da tabela de decisoes estruturais (fonte, categoria, modalidades autorizadas)."""
    linhas = [
        f"{sid}|{politica.politicas[sid].categoria.value}|"
        + ",".join(sorted(a.modalidade.value for a in politica.politicas[sid].autorizacoes))
        for sid in sorted(politica.politicas)
    ]
    return hashlib.sha256("\n".join(linhas).encode("utf-8")).hexdigest()
