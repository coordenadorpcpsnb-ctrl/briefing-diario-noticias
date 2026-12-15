# briefing-diario-noticias

Automação do **briefing executivo diário de notícias** para a gestão de empresas
dos setores florestal e siderúrgico: pesquisa, validação, análise, geração e
publicação em <https://coordenadorpcpsnb-ctrl.github.io/briefing-diario-noticias/>,
sem dependência operacional de conversas ou tarefas agendadas de assistentes de IA.

> **Estado atual (Fases 1A, 1A.1 e 1A.2):** existe apenas a **fundação técnica** — contratos de
> dados, motor determinístico da janela temporal, configuração declarativa
> validada e testes. **Não há** coleta de notícias, uso de APIs, inteligência
> artificial, indicadores, geração de HTML, publicação ou workflows. As edições
> em `docs/` continuam sendo produzidas pelo processo anterior.

## Arquitetura geral (planejada)

Pipeline em estágios desacoplados, cada um com contrato de dados próprio:

```
coleta -> normalização -> validação temporal -> deduplicação -> validação de fontes
       -> auditoria de cobertura -> indicadores -> análise por IA -> validação da saída
       -> renderização HTML -> publicação -> monitoramento
```

A IA nunca será autoridade exclusiva para datas, links, cotações ou integridade
de arquivos: esses pontos são validados por código determinístico.

Nesta fase, existem somente os estágios de **contratos** e **validação temporal**.

## Estrutura de arquivos

```
pyproject.toml            # pacote Python (src layout), dependências
requirements/
  runtime.lock            # dependências de execução: versões exatas + hashes SHA-256
  dev.lock                # execução + desenvolvimento (pytest), universal Linux/Windows
  build.in, build.lock    # dependências de build (setuptools, wheel) + hashes
ferramentas/
  gerar_locks.sh          # regeneração dos locks (uv fixado, somente na manutenção)
  verificacao_ci.py       # verificações de configuração e de instalação convencional
  verificar_docs_baseline.py  # integridade de docs/ contra a baseline 9d2f2d9
auditoria/
  docs-baseline-9d2f2d9.sha256  # hashes SHA-256 completos de docs/ na baseline
.github/workflows/ci.yml  # CI (somente verificação; sem deploy, coleta ou secrets)
.github/workflows/diagnostico_fontes.yml  # diagnóstico de fontes, SOMENTE manual (Fase 1B.1A)
scripts/diagnosticar_fontes.py            # ferramenta temporária de diagnóstico (stdlib)
config/diagnostico_fontes.yaml            # allowlist e endpoints CANDIDATOS do diagnóstico
config/
  temas.yaml              # 7 temas editoriais
  fontes.yaml             # cadastro de fontes (nenhuma habilitada para coleta)
  regras.yaml             # regras de negócio (fonte única dos parâmetros da janela)
  permissoes_fontes.yaml  # permissões por fonte e modalidade (padrão negar; nenhuma autorização)
src/briefing/
  models.py               # contratos de dados (dataclasses validadas)
  janela.py               # janela temporal e elegibilidade
  configuracao.py         # carregamento seguro e validação dos YAML
  permissoes.py           # contrato de permissões e motor de decisão (sem rede, sem execução)
tests/                    # pytest, sem rede, sem APIs, sem relógio do sistema
docs/                     # portal e edições publicadas (preservados, não gerados aqui)
```

## Requisitos e instalação

- Python **3.12** (referência; `requires-python >= 3.12`).
- Dependências de execução: `PyYAML` e `tzdata`. Desenvolvimento: `pytest`.
  Build: `setuptools` e `wheel`.
- `tzdata` fornece a base IANA de fusos ao `zoneinfo` quando o sistema
  operacional não a possui.
- Plataformas no CI: `ubuntu-24.04` e `windows-2025`, ambas com Python 3.12. A
  compatibilidade só é **comprovada** pelo resultado efetivo do job B de cada
  execução (veja os checks da PR); localmente, apenas Linux foi testado.
  macOS não é verificado.

### Instalação reproduzível (locks com hashes)

Dependências externas são instaladas **somente** a partir dos locks, com
`--require-hashes` (o pip recusa qualquer artefato cujo hash não confira) e
`--no-deps` (nenhuma resolução adicional). O próprio projeto é local e não tem
hash publicado: é instalado com `--no-deps` (e `--no-index` para o wheel), sem
resolver nada novo.

Desenvolvimento (projeto editável, como no CI):

```bash
python3.12 -m venv .venv
```

```bash
.venv/bin/python -m pip install --require-hashes --no-deps -r requirements/dev.lock -r requirements/build.lock
```

```bash
.venv/bin/python -m pip install --no-deps --no-build-isolation -e .
```

```bash
.venv/bin/python -m pip check
```

No Windows, use `.venv\Scripts\python.exe` no lugar de `.venv/bin/python`.
`--no-build-isolation` faz o build usar o setuptools/wheel instalados a partir
de `build.lock`, em vez de baixar versões não fixadas.

### Instalação convencional (wheel + configuração externa)

Os arquivos YAML **não** são empacotados no wheel. Três etapas separadas:

1. Build controlado (dependências de build verificadas):

```bash
python3.12 -m venv /tmp/build && /tmp/build/bin/python -m pip install --require-hashes --no-deps -r requirements/build.lock
```

```bash
/tmp/build/bin/python -m pip wheel --no-deps --no-build-isolation -w dist .
```

2. Instalação em ambiente limpo: dependências externas com hashes e depois o
   wheel local, sem nova resolução:

```bash
python3.12 -m venv /tmp/inst && /tmp/inst/bin/python -m pip install --require-hashes --no-deps -r requirements/runtime.lock
```

```bash
/tmp/inst/bin/python -m pip install --no-deps --no-index dist/*.whl && /tmp/inst/bin/python -m pip check
```

3. Execução fora do checkout, com configuração externa:

```bash
cd /tmp && BRIEFING_CONFIG_DIR=/caminho/para/config /tmp/inst/bin/python -c "from briefing.configuracao import carregar_configuracao; print(carregar_configuracao().origem)"
```

### Resolução do diretório de configuração

`carregar_configuracao(diretorio=None)` usa, nesta ordem, **sem fallback
silencioso**:

1. o diretório informado pelo chamador (se inválido → erro);
2. a variável `BRIEFING_CONFIG_DIR` (se definida, mesmo vazia, e inválida → erro);
3. `config/` do checkout, somente se o pacote estiver em `<raiz>/src/briefing/`
   e `<raiz>/pyproject.toml` for deste projeto (não depende do diretório de
   trabalho e não procura em ancestrais);
4. erro explícito.

O diretório precisa conter `temas.yaml`, `fontes.yaml` e `regras.yaml` como
arquivos regulares. A configuração carregada registra `diretorio` e `origem`.

### Estratégia de locks e atualização de dependências

- Os locks são gerados por `ferramentas/gerar_locks.sh` com **uv 0.11.32**
  (`uv pip compile --universal --python-version 3.12 --generate-hashes`). O uv
  serve **apenas para gerar** os locks; instalação e CI usam somente pip.
- Por que não pip-tools: o `pip-compile` resolve só para a plataforma em que
  roda, e o pytest exige `colorama` apenas no Windows. O lock universal registra
  `colorama==0.4.6 ; sys_platform == 'win32'`, de modo que um único arquivo
  serve para Linux e Windows, sem listas duplicadas por plataforma.
- `tests/test_dependencias.py` verifica a consistência: todo pacote fixado com
  hash; os locks satisfazem `pyproject.toml` (`dependencies`, extra `dev`,
  `[build-system].requires`); `runtime.lock` e `dev.lock` são idênticos nos
  pacotes comuns; e o ambiente instalado corresponde exatamente ao `dev.lock`.

Atualização:

1. Em ambiente limpo, `pip install "uv==0.11.32"`.
2. `bash ferramentas/gerar_locks.sh` mantém as versões; com `--upgrade`, busca
   versões novas.
3. Revise `git diff requirements/`: versões, pacotes novos ou removidos, notas
   de versão.
4. Valide os hashes reinstalando em ambiente virtual limpo com
   `--require-hashes` (passos acima) e rode `pytest`.
5. Faça o commit dos locks junto com a alteração e deixe o CI confirmar em
   Linux e Windows.

Não há atualização automática de dependências.

## Execução dos testes

```bash
.venv/bin/python -m pytest
```

Os testes são determinísticos: não acessam internet, APIs pagas ou o relógio do
sistema (a data de execução é sempre argumento explícito). A suíte exige um
ambiente instalado pelos locks (`test_dependencias.py` compara versões).

Verificações adicionais, também usadas no CI:

```bash
.venv/bin/python ferramentas/verificacao_ci.py configuracao
```

```bash
.venv/bin/python ferramentas/verificar_docs_baseline.py
```

## Integração contínua (`.github/workflows/ci.yml`)

**Gatilhos:** `pull_request` para `main`, `push` em `main` e `workflow_dispatch`
(que só aparece depois que o workflow existe na branch padrão). Sem
`pull_request_target`, sem agendamento, sem filtros de caminho, sem coleta,
sem deploy e sem secrets.

**Segurança:**
- `permissions: contents: read`, sem redefinição por job;
- checkout com `persist-credentials: false`;
- Actions fixadas por SHA completo de commit (verificado nos repositórios
  oficiais):
  - `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1` (v7.0.1)
  - `actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` (v7.1.0)
- nenhuma expressão `${{ }}` dentro de `run:`; nenhum `curl` ou `wget`.

**Controle operacional:**
- concorrência por workflow e PR/ref, cancelando execuções obsoletas da mesma PR;
- `timeout-minutes` em todos os jobs;
- runners nomeados explicitamente;
- sem `continue-on-error`;
- cache de pip do `setup-python`, com chave por plataforma e por
  `requirements/*.lock`. Os hashes continuam sendo verificados, e a ausência de
  cache só torna a execução mais lenta.

| Job | Ambiente | O que verifica |
|---|---|---|
| A — Qualidade e regressão | ubuntu-24.04, Python 3.12 | instalação por hashes, `pip check`, suíte completa, YAML/contratos/janelas/continuidade (`verificacao_ci.py configuracao`) |
| B — Portabilidade e instalação | matriz ubuntu-24.04 e windows-2025, Python 3.12 | build do wheel com dependências de build fixadas; instalação convencional em venv limpo; execução fora do checkout com `BRIEFING_CONFIG_DIR` (7/25/33, janelas de segunda e de terça a sexta, erro sem configuração, fallback `tzdata` com `PYTHONTZPATH` vazio); `test_portabilidade.py` com o pacote instalado; suíte completa na plataforma |
| C — Integridade e segurança | ubuntu-24.04, Python 3.12 | `docs/` idêntico à baseline 9d2f2d9 (SHA-256 completos e `git diff`); segurança estrutural do workflow; consistência dos locks; higiene do repositório (sem caches nem credenciais reais); `git diff --check` em relação à base |

**Interpretação dos resultados:**
- O CI só está aprovado quando **todos** os jobs, incluindo as duas entradas da
  matriz, terminam com *success* **no SHA do HEAD atual** da PR. Para eventos
  `pull_request`, o GitHub testa a referência sintética de merge
  (`refs/pull/N/merge`).
- Jobs pendentes, cancelados ou ignorados **não** contam como aprovação.
- Testes locais e testes do GitHub Actions são evidências distintas: só os do
  Actions comprovam o comportamento no Windows.

**Diagnóstico de falhas:**
- Abra a execução do job que falhou e leia o passo em vermelho.
  - Falha de hash na instalação: lock adulterado, desatualizado ou com pacote
    sem hash; regenere com o script e revise.
  - Falha de `pip check`: incompatibilidade entre as versões fixadas.
  - Falha de teste: o nome do teste e o `-ra` mostram a causa.
  - Falha em `verificar_docs_baseline.py`: algo mudou em `docs/`.
  - Falha nos testes de workflow: uma regra de segurança foi violada.
- Reproduza localmente com os mesmos comandos dos passos (instalação por
  hashes).
- Reexecute apenas depois de entender a causa.

**Política de `docs/`:** nesta fase, nenhuma alteração em `docs/` é aceita. Na
Fase 6, a política deverá evoluir para permitir, de forma controlada, novas
edições, atualização autorizada do manifesto e do portal e revisões
históricas aprovadas. Isso ainda não está implementado.

## Diagnóstico de fontes (Fases 1B.1A e 1B.1A.1)

Ferramenta **temporária e exclusivamente diagnóstica** para verificar, a partir
do GitHub Actions, se as fontes respondem e em que formato. **Não** coleta
notícias, **não** gera briefing, **não** publica, **não** habilita fontes e
**não** altera `config/fontes.yaml`, `temas.yaml` ou `regras.yaml`.

- **Configuração separada:** `config/diagnostico_fontes.yaml` (`versao: 2`),
  com a allowlist de hosts, os grupos e os endpoints candidatos. Cada candidato
  tem proveniência, justificativa, **natureza** declarada e começa como
  `nao_confirmado`.
- **Grupos (únicos valores aceitos):**
  - `florestal` (padrão): as 5 fontes obrigatórias;
  - `oficial_brasileiro`;
  - `imprensa_nacional`;
  - `imprensa_internacional`;
  - `completo`: as 25 fontes de `fontes.yaml`, com os 54 endpoints
    históricos (originais e complementares). É o conjunto histórico das fontes
    **operacionais cadastradas**; **não** inclui as fontes candidatas;
  - `complementar_florestal`, `complementar_oficial_brasileiro`,
    `complementar_imprensa_nacional` (Fase 1B.1B.1): consultam **somente** os
    endpoints marcados com `grupo_complementar` (ver abaixo);
  - `ampliacao_ia`, `ampliacao_pesquisa_florestal`, `ampliacao_aco_carvao`,
    `ampliacao_custos_infraestrutura`, `ampliacao_clima` (Fase 1B.1B.2B):
    consultam **somente** os endpoints das fontes **candidatas** (ver abaixo).

  O workflow não aceita URLs nem comandos livres.

### Segurança de rede

Só a biblioteca padrão, sem dependência nova.

- Somente `https` na porta 443, para hosts da allowlist, sem credenciais na URL
  e sem IP literal; sem proxy.
- DNS resolvido **uma vez** por requisição. **Todos** os IPs precisam ser
  públicos; são bloqueados loopback, redes privadas, link-local, multicast,
  reservados, CGNAT, metadados de nuvem e IPv4 mapeado em IPv6.
- A conexão TCP é aberta **para o IP já validado**, sem nova resolução (o que
  neutraliza DNS rebinding), e o IP do par é conferido depois de conectar.
- TLS com verificação de certificado e de hostname (SNI = host autorizado), no
  mínimo TLS 1.2.
- Redirecionamentos são **registrados e não seguidos**; não há retry
  automático.
- O conteúdo retornado nunca é executado nem usado para montar comandos.

### Orçamento global (Fase 1B.1A.1)

Relógio **monotônico**, com valores em `limites` no YAML:

| Etapa | Orçamento |
|---|---|
| Preparação e instalação do job | o tempo real é medido (marco `DIAG_INICIO_JOB_EPOCH`) |
| Requisições do diagnóstico | até 10 min (`orcamento_total_s` 660 − `reserva_relatorios_s` 60) |
| Finalização dos relatórios | reserva de 1 min |
| Validação, upload e margem | ao menos 2 min (`marco_final_job_s` 780 = 13 min de job; job com 15 min) |

- O primeiro passo do workflow grava o instante de início do job. O script
  usa `min(660 s, 780 s − tempo já decorrido no job)`, ou seja, não presume
  que começa no instante inicial do job.
- Antes de **cada** requisição e de **cada** pausa entre requisições, o script
  confere se ainda há tempo para a pausa mais `tempo_minimo_requisicao_s`
  (3 s). Se não houver, a operação não começa.
- Quando o orçamento acaba, a execução termina como
  `parcial_orcamento_esgotado`. Os endpoints restantes ficam `nao_consultado`
  com motivo `orcamento_esgotado`: isso **não** significa que estejam
  indisponíveis.
- Esses valores são orçamentos, não garantias de duração.

### Prazo efetivo por requisição

Prazo **absoluto** = `min(20 s, tempo restante do orçamento)`. Ele cobre DNS,
validação dos IPs, TCP, TLS, envio, cabeçalhos, corpo e descompressão.

- **DNS:** `getaddrinfo` não tem timeout, e uma thread bloqueada não pode ser
  cancelada. Por isso a resolução roda num **processo auxiliar**
  (`python -I -c <código fixo> <host>`), sem shell. O host já foi validado por
  expressão regular e é passado como argumento. No fim do prazo, o processo é
  encerrado com `kill()` e coletado com `communicate()`/`wait()`: não ficam
  processos órfãos nem threads. A conexão usa o IP literal retornado, sem
  segunda resolução, o que preserva a proteção contra DNS rebinding.
  Funciona em Linux e Windows (o CI roda os testes nos dois).
- **TCP:** `min(5 s, restante)`.
- **TLS:** handshake explícito com `min(10 s, restante)`.
- **Envio, cabeçalhos e corpo:** o socket TLS é envolvido por
  `_SocketComPrazo`, que **recalcula** o tempo restante antes de cada
  `send`/`recv` (inclusive os feitos internamente por `http.client`). Um
  servidor que envia poucos bytes por vez não consegue prolongar a requisição
  além do prazo. Os testes demonstram isso com `socketpair` local.
- **Etapa da falha:** a etapa em que a falha ocorreu é registrada em
  `etapa_falha` (`dns`, `conexao_tls`, `envio`, `cabecalhos`, `corpo` ou
  `descompressao`).

### Encerramento controlado e persistência incremental

- O relatório é gravado como **checkpoint** antes da primeira requisição e
  depois de cada endpoint.
- JSON e Markdown são gravados **atomicamente**: arquivo temporário no mesmo
  diretório, depois `fsync` e `os.replace`.
- Se uma gravação falhar, o último checkpoint válido permanece.
  `--validar-relatorio` usa o JSON como fonte de verdade e **regenera** o
  Markdown se ele divergir.
- `SIGTERM`, como no cancelamento do passo, gera um relatório
  `parcial_interrompido`.

Estados de execução (`execucao.estado`):

| Estado | Significado | Código de saída |
|---|---|---|
| `em_andamento` | checkpoint intermediário, presente só se o processo terminou sem gravar o relatório final | — |
| `completo` | todos os endpoints do grupo foram tratados | 0 |
| `parcial_orcamento_esgotado` | encerramento controlado por tempo; **não** é falha de segurança | 0 |
| `parcial_interrompido` | sinal de encerramento recebido | 1 |
| `parcial_falha_infraestrutura` | erro inesperado; registrado em `erros`, sem mascaramento | 1 |
| `falha_configuracao` | configuração inválida; nenhuma requisição foi feita | 2 |

Falhas de segurança ou de validação do relatório encerram com código 2, e a
falha de gravação do relatório com código 1. Nenhum resultado parcial
significa aprovação operacional.

### Sanitização e proteção contra injeção

- Todo texto externo passa por `sanitizar_texto` **antes** de ser persistido:
  `Location`, `Retry-After`, `Content-Type`, `rel=alternate`, `canonical`,
  links de termos, datas e mensagens de exceção.
  - Remove sequências ANSI, caracteres de controle e de formatação Unicode,
    inclusive bidirecionais e de largura zero.
  - Transforma quebras de linha em espaço.
  - Trunca de forma determinística, com o indicador `truncado`.
  - Limites por campo: URL 512, campos curtos 128, datas 64 e detalhes 300
    caracteres.
  - A quantidade também é limitada: 10 alternates, 5 links de termos,
    5 datas de JSON-LD por tipo e 5 itens de feed.
- Valores separados:
  - **valor bruto**: só em memória, nunca persistido;
  - **valor interno validado**: URL absoluta completa, usada apenas para
    decidir `host_autorizado`;
  - **representação para relatório**: `{"texto", "truncado", "inerte": true}`,
    redigida (sem credenciais nem parâmetros sensíveis), sanitizada e
    truncada.

  Uma URL descoberta **nunca** é usada para nova requisição.
- **Markdown inerte** (`diagnostico_fontes.md` e `GITHUB_STEP_SUMMARY`): toda
  pontuação relevante é escapada, `& < >` viram entidades, e esquemas e domínios
  são "desarmados" (`https[:]//exemplo[.]org`). Assim, valores externos não
  produzem links, imagens, HTML, blocos de código nem colunas extras na tabela.
- **Logs:** cada linha recebe o prefixo `diagnostico: `, é sanitizada e tem
  `::` neutralizado, para que nenhum comando do GitHub Actions seja
  interpretado.

### Classificação multidimensional (schema 2.0)

Cada endpoint recebe `dimensoes` independentes:

- `acessibilidade`: `acessivel`, `bloqueado_robots`, `acesso_restrito`,
  `autenticacao_requerida`, `captcha_identificado`, `rate_limit`,
  `servico_indisponivel`, `erro_dns`, `erro_tls`, `timeout`,
  `erro_conexao`, `redirecionamento`, `endpoint_nao_encontrado`,
  `erro_servidor`, `bloqueio_seguranca`, `limite_excedido`,
  `resposta_invalida`, `falha_infraestrutura` ou `nao_consultado`;
- `validade_estrutural`: `rss|atom|rdf_valido_com_itens`,
  `rss|atom|rdf_valido_vazio`, `html_valido`, `formato_inesperado`,
  `xml_invalido`, `xml_recusado_seguranca` ou `nao_inspecionado`;
- `natureza_cadastrada`: hipótese documental, não confirmada. Valores:
  `feed_jornalistico`, `pagina_noticias`, `pagina_institucional`,
  `repositorio_cientifico`, `documentacao_tecnica`, `endpoint_descoberta` ou
  `natureza_desconhecida`;
- `utilidade_jornalistica`:
  - `observada`: feed jornalístico com itens que têm título, link e data;
  - `provavel`;
  - `desconhecida`;
  - `inadequada`: sempre para `repositorio_cientifico` e
    `documentacao_tecnica`. O feed do Alice (Embrapa) é repositório técnico e
    nunca é contado como jornalístico;
- `qualidade_temporal`: contagens com denominador explícito
  (`itens_avaliados`, `com_data_publicacao`, `com_horario`,
  `com_fuso_explicito`, `com_data_atualizacao`,
  `data_publicacao_ausente_ou_invalida`, `temporalmente_interpretaveis`).
  Sem itens, `adequada = null`, sem percentual. Horário e fuso nunca são
  inventados;
- `autorizacao = pendente_avaliacao_humana` e `habilitacao = nao_habilitada`,
  **sempre** nesta fase. O validador rejeita qualquer outro valor.

**Acessibilidade ≠ autorização ≠ habilitação.**

- Responder HTTP 200 só mostra que o endpoint está acessível.
- A autorização de uso depende de avaliação humana dos termos.
- A habilitação depende de alteração aprovada em `fontes.yaml`.

As 15 `contagens` do relatório são separadas por dimensão. Exemplos:
`feeds_validos_com_itens` e `endpoints_utilidade_jornalistica_observada`.
`endpoints_autorizacao_confirmada` e `fontes_operacionalmente_habilitadas`
ficam sempre em zero.

### Compressão, Crawl-delay e Retry-After

- **Compressão:** gzip, inclusive com membros concatenados, e deflate (zlib ou
  bruto), com limite de saída. Cada erro tem classe própria:
  - `limite_resposta_excedido`;
  - `limite_descompressao_excedido` (bomba de compressão);
  - `conteudo_comprimido_invalido` (corrompido ou truncado);
  - `codificacao_nao_suportada` (ex.: `br`);
  - `resposta_truncada` (`IncompleteRead`).
- **robots.txt:** é consultado antes dos caminhos de conteúdo.
  - Se proibir o caminho, o caminho não é acessado.
  - Se não puder ser avaliado (403, 5xx, falha de rede), o comportamento é
    *fail-closed*: o conteúdo não é consultado.
  - 404 significa ausência de regras.
  - robots.txt **não** é autorização jurídica.
- **Crawl-delay:** o intervalo usado é `max(2 s, Crawl-delay)`. Se o delay for
  maior que o orçamento restante, o host é interrompido
  (`crawl_delay_excede_orcamento`) e não se espera. Um valor inválido é
  ignorado e registrado (`declaracao_invalida_ignorada`).
- **HTTP 429 e HTTP 503 com `Retry-After`:** o host é bloqueado no restante da
  execução, sem retry. O `Retry-After` é registrado como `segundos`,
  `data_http`, `invalido` ou `ausente`. Um 503 **sem** `Retry-After` é
  `erro_servidor` e não bloqueia o host.

### Workflow (`diagnostico_fontes.yml`)

- Somente `workflow_dispatch`, `contents: read`, sem secrets, checkout sem
  credenciais, Actions fixadas por SHA, `ubuntu-24.04`, instalação pelos locks.
- Passos e limites:
  - job: 15 min;
  - passo do diagnóstico: `timeout-minutes: 12`;
  - **validação** dos relatórios: `if: always()`, `timeout-minutes: 1`. O
    resumo do job recebe o Markdown só depois que ele foi validado;
  - **upload**: `if: always() && steps.validar.outcome == 'success'`,
    `timeout-minutes: 2`, retenção de 7 dias. Só sobe o que passou na
    validação.
- `always()` **não** garante execução depois de um timeout global ou do
  cancelamento do job. A proteção principal é o encerramento controlado do
  próprio script antes do limite.
- Não há `continue-on-error`.
- Como o repositório é **público**, logs e artefatos não são armazenamento
  confidencial.

**Interpretação das falhas:** `erro_dns`, `timeout`, `erro_tls` e
`erro_conexao` são problemas de acesso, **não** inexistência da fonte. `403` é
`bloqueio_acesso`, **não** necessariamente paywall.

Execução local, somente validação, sem rede:

```bash
.venv/bin/python scripts/diagnosticar_fontes.py --validar-config
```

```bash
.venv/bin/python scripts/diagnosticar_fontes.py --validar-relatorio DIR
```

Os testes (`tests/test_diagnostico_fontes.py`, 271 testes nos grupos A–O)
rodam offline, com DNS, conexões e relógio simulados.

- O grupo H usa apenas `socketpair` local e processos auxiliares locais que
  não resolvem nomes.
- Controles negativos da Fase 1B.1A.1: 12 mutações (10 obrigatórias e
  2 extras) tentadas e aplicadas, 12 detectadas, 0 sobreviventes, 0 inválidas
  e 0 reaplicadas, com restauração conferida por SHA-256.
- Números corrigidos da Fase 1B.1A:
  - testes: 135, sendo A25, B49, C21, D27, E5 e F8;
  - mutações: 9 tentativas, 8 aplicadas, 7 detectadas, 1 sobrevivente (DTD
    sem entidades, agora coberta pelo grupo O) e 1 inválida, reaplicada.

Execução manual futura: Actions → "Diagnóstico de fontes (manual)" → Run
workflow → escolher o grupo. Pela documentação do GitHub, `workflow_dispatch`
**só fica disponível depois que o workflow está na branch padrão** (`main`).
O cliente conecta diretamente, sem proxy. Por isso ele não funciona em
ambientes que exigem proxy de saída, como o ambiente de desenvolvimento usado
na Fase 1B.1.

### Diagnóstico complementar (Fase 1B.1B.1)

As quatro execuções manuais de 02/12/2026 rodaram sobre o commit `05a9393`:

| Grupo | Run |
|---|---|
| `florestal` | 46891361834 |
| `oficial_brasileiro` | 46892292218 |
| `imprensa_nacional` | 46893218259 |
| `imprensa_internacional` | 46893825839 |

Elas revelaram feeds anunciados (`rel=alternate`) e redirecionamentos. Os
candidatos complementares ficam em `config/diagnostico_fontes.yaml`, com
campos adicionais:

- `grupo_complementar`, `prioridade` (`alta`, `media` ou `baixa`) e
  `evidencia` (`origem`, `run_id`, `endpoint_origem` e `data`);
- `origem` pode ser `rel_alternate` ou `redirecionamento`, com run e endpoint
  original **da mesma fonte**, ou `busca_documental`, sem run.

A seleção é **por endpoint**:

- os grupos originais consultam só os endpoints originais das suas fontes,
  exatamente os 40 de antes;
- cada `complementar_*` consulta só os seus endpoints;
- `completo` consulta todos os 54.

Os 14 complementares estão nos hosts já autorizados, sem nenhum host novo. A
configuração rejeita:

- grupo inexistente;
- fonte fora do grupo original correspondente;
- URL já cadastrada;
- evidência incompleta ou inconsistente com a proveniência.

Foram descartados os feeds de comentários (Mais Floresta, Forests News,
InfoMoney) e de Web Stories (InfoMoney). Um endereço anunciado no HTML
**não** é autorização de uso, e nenhum candidato está habilitado.

### Fontes candidatas e ampliação estratégica (Fase 1B.1B.2B)

As fontes em investigação ficam num cadastro **isolado**,
`config/fontes_candidatas.yaml` (`versao: 1`), usado somente pelo
diagnóstico:

- `config/fontes.yaml` não muda, e o carregador operacional
  (`src/briefing/configuracao.py`) não conhece candidatas.
- Uma candidata **não pode** ser habilitada por esse cadastro: campos de
  habilitação são proibidos e não existe promoção automática.
- Contrato estrito de cada candidata:
  - `source_id` único, sem colisão com fontes operacionais;
  - `family` limitada ao vocabulário existente (`SourceFamily`); quando a
    correspondência é aproximada, isso fica registrado em `notes`;
  - `themes` com os 7 temas operacionais;
  - `subthemes`, que são etiquetas **documentais**;
  - `nature` (primária, secundária ou institucional), `relevance`,
    `evidence_class` (E2 ou E3), `legal_status` (J0 a J2);
  - `confirmation_status: nao_confirmado`;
  - `evidence` com URL, título, classificação e origem;
  - `investigation_date` e `notes`.
- **25 candidatas e 25 endpoints** em 5 grupos de ampliação:

  | Grupo | Endpoints |
  |---|---:|
  | `ampliacao_ia` | 5 |
  | `ampliacao_pesquisa_florestal` | 6 |
  | `ampliacao_aco_carvao` | 4 |
  | `ampliacao_custos_infraestrutura` | 7 |
  | `ampliacao_clima` | 3 |

- **22 hosts novos**, aprovados individualmente. Conab, ANTT e ANTAQ usam o
  `www.gov.br`, já autorizado. Totais: **79 endpoints e 51 hosts**.
- Evidência de cada endpoint: `resultado_busca_dominio_oficial`, de
  02/12/2026. **Não** é inspeção direta, diagnóstico nem autorização.
- O diagnóstico só requisita as URLs **declaradas** para o grupo e o
  robots.txt dos seus hosts. Qualquer outra URL é recusada, mesmo num host
  autorizado.
- As URLs são únicas em todo o arquivo, independentemente da ordem.
- Os relatórios registram `origem_cadastral` (`operacional_cadastrada` ou
  `candidata_em_investigacao`). O campo é opcional na validação, então os
  relatórios históricos continuam válidos. Nenhum relatório afirma
  habilitação ou autorização de candidatas.
- A NVIDIA fica em **backlog jurídico**, sem endpoint nem host.

Correções documentais do relatório da Fase 1B.1B.2A (o relatório original foi
preservado como evidência histórica):

1. A matriz individual tem **8 candidatos E2 e 18 E3**, não 9 e 17. Sem a
   NVIDIA, restam 7 E2 e 18 E3.
2. G1, Valor e O Globo são **três** veículos do Grupo Globo.
3. Nenhuma fonte está operacionalmente ativa ou habilitada.
4. As classificações de independência editorial são **preliminares**.
5. `corporate_primary` já existe em `SourceFamily`. Nenhuma família nova foi
   criada; o relatório a marcava indevidamente como nova.
6. Fastmarkets não é descartada por inteiro: notícias públicas, API comercial
   e indicadores licenciados devem ser investigados separadamente.
7. BHKP fica no backlog da Fase 4.
8. NVIDIA fica em backlog jurídico.
9. A rastreabilidade dos endpoints aprovados foi complementada com título,
   origem, classificação, data e limitações no YAML.
10. O inventário de 39 linhas agrupa instituições diferentes em algumas
    linhas, como "DNIT / Ministério dos Transportes" e "WMO + NOAA CPC". Por
    isso, linhas, instituições e serviços não coincidem.

Backlog acrescentado nesta fase (não implementado):

- **NVIDIA:** avaliação jurídica antes de qualquer diagnóstico.
- **Fastmarkets:** separar notícias públicas de produtos licenciados.
- **AMS e AMIF:** confirmar denominação institucional e domínio oficial.
- **O Papel / ABTCP:** localizar páginas públicas atuais.
- **ANDA:** separar notícias de indicadores.
- **Cobertura ainda insuficiente:** fertilizantes, carvão vegetal e
  biorredutores.
- **Listagens a confirmar:** ANEEL, DNIT e Ministério dos Transportes.
- **ABM:** encontrar a listagem principal, já que o endpoint atual é a
  página 3.
- **INPE:** confirmar a página de notícias sem filtro.
- **IBÁ:** diagnosticar o feed anunciado por `rel=alternate`.
- **Endpoints anuais:** worldsteel e ANTAQ dependem do ano de 2026 (risco de
  desatualização da URL, não necessariamente de indisponibilidade).
- **IA:** buscar mais fontes independentes.
- **Feeds:** feeds curtos, atualidade, ordenação e datas `-0000`.
- **Avaliação jurídica:** coleta, armazenamento, processamento por IA e
  publicação.

#### Reforço de validação (Fase 1B.1B.2B.1)

Correções feitas após a auditoria da PR #4. Nenhum cadastro, host ou endpoint
foi alterado.

- **Agregadores:** no conjunto total de hosts, `deepmind.google` é uma exceção
  individual e o único host que pode conter "google". A regra original
  continua intacta sobre os 29 hosts históricos. O teste também demonstra que
  a regra detecta hosts hipotéticos como `news.google.com.br`, `google.com`,
  `feeder.co`, `feedspot`, `follow.it` e `rss.app`.
- **Guarda de URLs:**
  - falha segura: antes de `executar()` definir o grupo, nenhuma URL é
    permitida, nem mesmo robots.txt;
  - testes permanentes cobrem os 74 endpoints de outros grupos e 31 variantes
    (normalização, caminhos não declarados, robots.txt, protocolos, portas,
    parâmetros e credenciais), todas recusadas sem chegar ao transporte.
- **Isolamento dos grupos:**
  - fonte candidata em grupo histórico é rejeitada na carga, e não apenas
    filtrada na seleção;
  - fonte candidata com `grupo_complementar` é rejeitada com mensagem
    explícita.
- **Validação estrita do cadastro de candidatas:**
  - `versao` precisa ser o inteiro 1 (`1.0` era aceito);
  - os tipos de `family` e `themes` são verificados antes de qualquer
    operação de conjunto, então valores inválidos geram `ErroDiagnostico` em
    vez de `TypeError`;
  - `source_id` e `subthemes` exigem correspondência integral da expressão
    regular (uma quebra de linha final era aceita).

### Grupo complementar das candidatas (Fase 1B.1B.2E)

Os diagnósticos reais dos cinco grupos de ampliação, executados em 08/12/2026
sobre o commit `521fbba`, registraram endereços anunciados por `rel=alternate`
e um destino de redirecionamento. Nenhum deles foi seguido. Esta fase cadastra
exatamente **8** desses endereços num grupo novo, `ampliacao_complementar`,
apenas para um diagnóstico futuro. **Nenhum foi consultado** nesta fase.

**Arquitetura (três tipos de grupo distintos):**

- `GRUPOS_AMPLIACAO_ORIGINAIS`: os 5 grupos de ampliação originais. Exigem
  evidência documental (`busca_documental`) e rejeitam evidência de
  descoberta.
- `GRUPO_AMPLIACAO_COMPLEMENTAR` (`ampliacao_complementar`): só endpoints de
  fontes **candidatas**. Exige:
  - proveniência `descoberto_em_diagnostico_anterior`;
  - evidência com exatamente `origem` (`rel_alternate` ou
    `redirecionamento`), `run_id` (inteiro genuíno positivo), `endpoint_origem`,
    `data` e `limitacoes`.

  `GRUPOS_AMPLIACAO` passa a ser os originais mais este grupo.
- `GRUPOS_COMPLEMENTARES` (campo `grupo_complementar`): continuam exclusivos
  das fontes **operacionais**. Candidatas nunca usam esse campo.

**Validação da origem:** é feita depois da carga, com um índice completo dos
endpoints, então a ordem dos registros de candidatas no YAML é irrelevante. O
`endpoint_origem` precisa:

- existir no cadastro;
- ser distinto do endpoint descoberto;
- pertencer à mesma fonte candidata;
- pertencer a um grupo de ampliação original.

Ficam rejeitados:

- origem operacional;
- origem de outra candidata;
- origem que seja outro endpoint complementar, o que impede cadeias e ciclos;
- autorreferência.

A unicidade global das URLs foi preservada. O carregador não consulta a API do
GitHub: o `run_id` é validado só estruturalmente, e a correspondência com os
artefatos foi conferida documentalmente na Fase 1B.1B.2D.

**Os 8 endpoints.** Em todos, a natureza é `natureza_desconhecida`, a data da
evidência é `2026-12-08` e o estado é `nao_confirmado`. O tipo é o formato
**esperado**, não confirmado.

| # | URL | Fonte | Tipo | Origem | Endpoint de origem | Run |
|---|---|---|---|---|---|---|
| 1 | `https://sif.org.br/noticias/feed/` | sif | rss | rel_alternate | `https://sif.org.br/noticias/` | 48064894471 |
| 2 | `https://sif.org.br/feed/` | sif | rss | rel_alternate | `https://sif.org.br/noticias/` | 48064894471 |
| 3 | `https://worldsteel.org/feed/` | worldsteel | rss | rel_alternate | `https://worldsteel.org/media/press-releases/2026/` | 48065291245 |
| 4 | `https://worldsteel.org/media/press-releases/2026/feed/` | worldsteel | rss | rel_alternate | `https://worldsteel.org/media/press-releases/2026/` | 48065291245 |
| 5 | `https://www.ipea.gov.br/portal/noticias?format=feed&type=rss` | ipea | rss | rel_alternate | `https://www.ipea.gov.br/portal/noticias` | 48065688931 |
| 6 | `https://www.ipea.gov.br/portal/noticias?format=feed&type=atom` | ipea | atom | rel_alternate | `https://www.ipea.gov.br/portal/noticias` | 48065688931 |
| 7 | `https://www.microsoft.com/en-us/research/feed/` | microsoft_research | rss | rel_alternate | `https://www.microsoft.com/en-us/research/blog/` | 48066916093 |
| 8 | `https://www.gov.br/antaq/pt-br/central-de-conteudos/noticias/2026` | antaq | pagina_html | redirecionamento (HTTP 302) | `https://www.gov.br/antaq/pt-br/noticias/2026` | 48065688931 |

**Artefatos que sustentam as descobertas.** São SHA-256 dos ZIPs baixados do
GitHub Actions e conferidos com o digest da API. Os ZIPs e os relatórios brutos
**não** foram incorporados ao repositório.

| Grupo | Run | Execution ID | SHA-256 do artefato |
|---|---|---|---|
| ampliacao_pesquisa_florestal | 48064894471 | gha-48064894471-1 | `3c5f054cb4c251ddea952d2e5ac65aae227400319f2aae4aff322eed2c9d0d93` |
| ampliacao_aco_carvao | 48065291245 | gha-48065291245-1 | `0296f48f9b36adb2e95af70555500e201b577b4f6db344cd8684be17c96b4459` |
| ampliacao_custos_infraestrutura | 48065688931 | gha-48065688931-1 | `7077322004de80a33cfa4ea69aaccd81b3316e086ec974b21f08a32a35a4ac07` |
| ampliacao_ia | 48066916093 | gha-48066916093-1 | `f88367aaac5e745119e2d0c64dace32c249a8add3bc4ee15d48fa31fe7600786` |

O grupo `ampliacao_clima` (run 48066074943) não teve descobertas.

**Fora desta seleção:** os feeds de comentários (`sif.org.br/comments/feed/`,
`worldsteel.org/comments/feed/`), `sif.org.br/web-stories/feed/`, a NVIDIA e o
feed do IBÁ.

**Limitações registradas em cada endpoint:**

- descoberta registrada no diagnóstico anterior;
- endereço não consultado;
- validade estrutural não confirmada;
- utilidade e metadados temporais não confirmados;
- autorização jurídica pendente.

Os itens 4 e 8 dependem do ano de 2026.

**Contagens e isolamento:**

- **Contagens:** 87 endpoints (54 históricos, 25 de ampliação original e 8
  complementares); 51 hosts, sem ampliação da allowlist; 14 grupos; 25 fontes
  operacionais e 25 candidatas; nenhuma habilitada.
- **Seleção e guarda:**
  - `completo` continua com 54 endpoints e sem candidatas;
  - a seleção exata dos 13 grupos anteriores é comparada com a baseline
    `521fbba` por impressão digital SHA-256 nos testes;
  - o novo grupo permite somente as 8 URLs e o robots.txt dos 5 hosts (13
    requisições num cenário favorável);
  - os grupos anteriores continuam recusando essas 8 URLs.
- **Relatórios:**
  - schema 2.0 preservado, com `origem_cadastral: candidata_em_investigacao`;
  - os 5 relatórios reais de 08/12/2026 continuam válidos com o código desta
    fase.

**Correções documentais da consolidação (Fase 1B.1B.2D):**

1. Um aviso em `<noscript>` pedindo JavaScript (Conab, ANTT) **não comprova**
   dependência efetiva de JavaScript.
2. O HTTP 500 da ABM **não comprova** invalidade permanente da página.
3. O destino alternativo do robots.txt da S&P Global (resposta 301, não
   seguida) **permanece não confirmado**.
4. A família `specialized_press` não comprova a independência de **cada**
   notícia.
5. URLs anuais (worldsteel, ANTAQ) indicam **risco de desatualização**, não
   necessariamente indisponibilidade.

**Backlog acrescentado (não implementado):**

- **Monitoramento longitudinal:** frequência de publicação e estabilidade dos
  feeds e endpoints, preferencialmente na Fase 1B.5 ou na Fase 7. Novas
  rodadas de diagnóstico **não** são condição para iniciar os coletores.
- **Ordem de cadastro:** a validação de origem dos complementares
  **operacionais** (Fase 1B.1B.1) ainda depende da ordem relativa dos
  registros, porque a origem precisa vir antes. O comportamento foi
  preservado. Os testes de ordem desta fase reordenam somente registros de
  candidatas.
- Os demais itens do backlog consolidado na Fase 1B.1B.2D seguem válidos:
  - carvão vegetal e biorredutores;
  - fontes independentes de IA;
  - ABM, AMS e AMIF;
  - rediagnóstico de INMET, EPE e INPE;
  - avaliação jurídica;
  - metadados temporais de páginas;
  - Conab, ONS, IPEF, IUFRO, SteelOrbis e S&P Global;
  - IBÁ, fertilizantes e ANDA, Fastmarkets;
  - NVIDIA;
  - datas com `-0000` e `Z`;
  - `TypeError` para `source_id` não textual em endpoints;
  - celulose BHKP (Fase 4).

### Backlog técnico registrado (não implementado)

- **Fase 1B.2 (cliente HTTP definitivo):**
  - refinar a detecção de CAPTCHA;
  - tratar com segurança os redirecionamentos legítimos;
  - classificar as restrições de acesso;
  - definir políticas de requisição por host.
- **Fase 1B.3 (RSS e Atom):**
  - tratar `-0000` de forma fundamentada;
  - distinguir publicação de atualização;
  - avaliar a atualidade dos feeds;
  - lidar com itens sem GUID e com feeds fora de ordem;
  - avaliar todos os itens, sem parar cedo por data;
  - parametrizar o ano no feed do BCB.
- **Fase 1B.4 (HTML):**
  - validar a data em cada página individual;
  - distinguir a data da listagem da data da notícia;
  - extrair a data de publicação original;
  - refinar a detecção de links de termos de uso.
- **Fases 1B.5 e 1C:**
  - coleta periódica de fontes de alta frequência;
  - armazenamento intermediário de metadados;
  - risco de perder notícias em feeds curtos;
  - monitoramento da frequência de atualização.
- **Fase 2:**
  - deduplicação entre feeds;
  - identificação de conteúdo sindicado;
  - independência das fontes;
  - validação temporal individual.

### Componentes para reaproveitamento na Fase 1B.2

A Fase 1B.2 avaliará extrair estes componentes de `scripts/` para
`src/briefing/rede/` ou estrutura equivalente:

- `validar_url_destino` e `ip_e_publico`: política de destinos;
- `resolver_com_prazo`: DNS com prazo, em processo auxiliar;
- `_ConexaoFixada` e `_SocketComPrazo`: IP fixado, TLS e prazo absoluto;
- `ler_limitado` e `descomprimir`;
- `Orcamento`;
- `sanitizar_texto`, `campo_externo`, `url_externa`, `md_texto` e `linha_log`;
- `inspecionar_feed`: expat endurecido;
- `gravar_atomico`.

A unificação definitiva da redação de URLs (`redigir_url`) fica para essa
fase.

## Permissões das fontes (Fase 1B.2A)

Contrato mínimo, implementado em `src/briefing/permissoes.py` e
`config/permissoes_fontes.yaml`. Ele **decide**; não executa nenhuma operação.
Também **não** está integrado ao diagnóstico nem a um cliente HTTP. A extração
do núcleo de rede fica para a 1B.2B e a integração para a 1B.2C.

**Estado atual: todas as 50 fontes (25 operacionais e 25 candidatas) × 15
modalidades = 750 combinações estão bloqueadas.** Nenhuma fonte real tem
autorização, nem as oficiais. O motivo é `fonte_operacional_desabilitada` nas
operacionais (todas com `enabled: false`) e `fonte_candidata` nas candidatas.
Habilitar uma fonte operacional sem um registro de autorização resulta em
`autorizacao_ausente`.

### Camadas separadas

Cada camada é independente, e nenhuma implica a seguinte:

1. evidência documental;
2. interpretação jurídica;
3. decisão humana;
4. habilitação da fonte (`enabled` em `fontes.yaml`);
5. autorização de cada operação;
6. execução.

Nada é autorizado por padrão (`padrao: negar`). Nenhum destes itens autoriza
operação alguma:

- feed RSS;
- HTTP 200;
- licença genérica;
- `robots.txt` permissivo;
- política de privacidade;
- ausência de proibição expressa;
- cadastro em `fontes.yaml`;
- `enabled: true`.

O limite técnico de 600 caracteres do trecho também não é autorização
jurídica. Esta documentação não é parecer jurídico.

### Modalidades (identificadores estáveis)

| Código | Identificador | Código | Identificador |
|---|---|---|---|
| P01 | `coleta_titulos_links` | P09 | `envio_ia_integral` |
| P02 | `coleta_outros_metadados` | P10 | `geracao_resumos` |
| P03 | `coleta_trechos` | P11 | `publicacao_titulos_links` |
| P04 | `coleta_integral` | P12 | `publicacao_resumos` |
| P05 | `armazenamento_temporario` | P13 | `publicacao_trechos` |
| P06 | `armazenamento_persistente` | P14 | `retencao` |
| P07 | `envio_ia_metadados` | P15 | `uso_profissional` |
| P08 | `envio_ia_trechos` | | |

**Modalidades independentes.** Não existe permissão genérica nem dedução entre
modalidades. Também não existe fallback: se o envio de trechos à IA estiver
bloqueado, o sistema não passa a enviar só os metadados.

**Exigências cumulativas** (`requisitos()` e `autorizar()`). Toda modalidade
exige também `uso_profissional`. Além disso:

- `armazenamento_persistente` exige `retencao`;
- `envio_ia_trechos` e `publicacao_trechos` exigem `coleta_trechos`;
- `envio_ia_integral` exige `coleta_integral`;
- `publicacao_titulos_links` exige `coleta_titulos_links` (acrescentada na
  1B.2A.1, por coerência com `publicacao_trechos`);
- `publicacao_resumos` exige `geracao_resumos`.

A geração de resumos **não** autoriza a publicação deles.

Algumas modalidades ficam sem pré-requisito de coleta, porque a escolha
depende de decisão humana e o contrato não deduz nada:

- `envio_ia_metadados`: os metadados podem vir de P01 ou de P02;
- `geracao_resumos`: a base pode ser trechos, conteúdo integral ou o envio à
  IA;
- `armazenamento_temporario`.

**Autorização não é procedência.** O contrato distingue cinco coisas
diferentes:

1. a autorização vigente para coletar;
2. a comprovação de que um conteúdo específico foi coletado de forma
   autorizada (procedência);
3. a autorização para armazenar;
4. a autorização para transferir à IA;
5. a autorização para publicar.

Exigir a autorização vigente de coleta não comprova a procedência regular de
um conteúdo obtido antes. A rastreabilidade por conteúdo (registro, momento e
escopo de cada item coletado) fica para uma fase futura. Esta fase não cria
rastreamento de artigos.

**Finalidades.** Há duas:

- `briefing_interno`: produção do briefing para uso profissional da empresa;
- `publicacao_publica_nao_monetizada`: disponibilização pública, sem
  monetização direta.

Ambas fazem parte do uso profissional do briefing. Por isso toda modalidade
exige também P15 (`uso_profissional`) autorizado **para a mesma finalidade**.
Isso é uma premissa conservadora do projeto (uso profissional
potencialmente comercial), não uma afirmação de obrigação jurídica universal.

**Eliminação segura.** `avaliar_eliminacao()` sempre permite eliminar dados, e
essa decisão não depende de autorização de retenção. A função representa
apenas uma decisão de conformidade:

- não apaga nada;
- não concede acesso ao sistema de arquivos;
- não autoriza excluir recursos arbitrários.

A implementação futura deverá restringir a exclusão aos dados gerenciados
pelo próprio pipeline.

### Contrato de evidência e aprovação (para autorizações futuras)

Cada registro em `autorizacoes` vale para **uma** modalidade de **uma** fonte
operacional. Não pode haver mais de um registro por modalidade.

**Campos obrigatórios:**

- `modalidade`;
- `finalidades`: `briefing_interno` e/ou `publicacao_publica_nao_monetizada`;
- `campos`: dispensado somente em `uso_profissional`;
- `metodos`: obrigatório nas coletas P01–P04 e proibido nas demais
  modalidades;
- escopo: `escopo_urls` e/ou `produtos` (ver "Escopo de URLs" abaixo);
- `evidencias`: ao menos uma;
- `revisao_documental`: `pendente` ou `concluida`;
- `aprovacao`: `situacao`, `responsavel` e `data_decisao`;
- `valida_de` e `valida_ate`.

**Campos opcionais:**

- `vigencia`: `ativa`, `suspensa` ou `revogada`;
- `atribuicao`;
- `limite_requisicoes_dia`;
- `prazo_retencao_dias`: obrigatório em P06 e P14;
- `limitacoes`.

**Evidência documental:**

- `tipo`: `licenca`, `termos_de_uso`, `autorizacao_escrita` ou
  `outro_fundamento_aprovado`;
- `documento`;
- `url` oficial (HTTPS);
- `data_consulta`;
- `limitacoes`;
- campos opcionais: `versao`, `data_documento` e `sha256`.

A ausência de data do documento ou de hash é preservada, nunca inventada. O
hash, sozinho, não autoriza nada.

**Regras de coerência** (violações são rejeitadas no carregamento):

- Aprovação humana registrada exige revisão documental concluída.
- Aprovação `aprovada` ou `negada` exige responsável e data.
- `pendente` não pode ter responsável nem data.
- A data de consulta deve ser menor ou igual à data da decisão, e esta menor
  ou igual a `valida_de`.
- `valida_ate` deve ser maior ou igual a `valida_de`.
- Suspensão e revogação exigem decisão registrada.
- No YAML, as datas devem vir entre aspas (`"AAAA-MM-DD"`).
- Booleanos não são aceitos como números.

### Escopo de URLs (Fase 1B.2A.1)

Cada item de `escopo_urls` é um texto (equivale a `url_exata`) ou um mapa
`{url, tipo}`. O tipo padrão é `url_exata`; `subarvore_caminho` só vale
quando declarado explicitamente.

- **`url_exata`:** esquema, host, porta efetiva, caminho e consulta devem
  coincidir literalmente. Há só duas equivalências:
  - `:443` explícito equivale à porta padrão do HTTPS;
  - o host é comparado sem distinção de maiúsculas, como no DNS.

  O caminho distingue maiúsculas. A barra final também conta (`/a` é
  diferente de `/a/`). Os parâmetros de consulta precisam ser idênticos, na
  mesma ordem.
- **`subarvore_caminho`:** abrange o caminho autorizado e seus descendentes,
  respeitando os limites de segmento. Por exemplo, `/noticias` abrange
  `/noticias/x` e nunca `/noticias-restritas`. Não admite consulta, nem no
  escopo nem na URL avaliada.

Escopos e URLs avaliadas passam pela mesma análise conservadora. Ela não
decodifica nada e não resolve `.` nem `..`, porque não presume que o servidor
remoto interprete caminhos como o parser local.

São **rejeitados** no escopo:

- esquemas diferentes de HTTPS;
- credenciais;
- caracteres de controle;
- fragmento (`#`);
- barra invertida;
- curinga;
- caracteres não ASCII sem codificação;
- `;` no caminho;
- segmentos vazios (`//`), `.` e `..`;
- `%` malformado;
- qualquer caractere ASCII codificado com `%`, como `%2e`, `%2f`, `%5c` e
  `%25` (este último cobre a codificação dupla);
- `?` sem consulta;
- host com ponto final;
- escopo equivalente ao domínio inteiro.

Bytes UTF-8 codificados (`%C3%AD`) só são aceitos quando cada sequência
contígua de `%XX` forma UTF-8 estrito. São rejeitados, por exemplo:

- bytes soltos (`%FF`, `%80`);
- formas longas (`%C0%AE`, `%C0%AF`);
- sequências truncadas (`%E2%82`);
- surrogates (`%ED%A0%80`);
- valores acima de U+10FFFF (`%F4%90%80%80`).

A decodificação serve apenas a essa validação. A comparação continua sendo
literal: `%C3%A9` é diferente de `%c3%a9`.
Hosts e subdomínios diferentes, assim como portas diferentes, ficam fora do
escopo. No motor, uma URL de contexto ambígua sempre resulta em
`escopo_incompativel`, mesmo quando um produto coincidiria.

### Motor de decisão

**`avaliar()` decide uma modalidade isolada.** Um resultado favorável nela não
autoriza uma operação. A execução futura deverá usar `autorizar()`, ou uma
interface equivalente, que verifica todas as modalidades cumulativas.

`avaliar(politica, ContextoOperacao)` devolve uma `Decisao` com estes campos:
`permitido`, `motivo`, `source_id`, `modalidade`, `detalhe`, `evidencias` e
`responsavel`.

O `ContextoOperacao` informa:

- fonte, modalidade, finalidade;
- `momento` (com fuso, fornecido pelo chamador);
- método, URL e/ou produto, campos;
- condições verificáveis: atribuição garantida, requisições no dia e dias de
  retenção.

O motor é determinístico: não lê o relógio e não faz DNS, HTTP nem chamadas a
APIs. A validade é avaliada pelo dia civil em `America/Sao_Paulo`.

Os motivos são verificados nesta ordem:

1. `fonte_desconhecida`
2. `modalidade_desconhecida`
3. `fonte_candidata` (vale mesmo com política positiva: a candidata só se
   torna elegível por promoção formal ao cadastro operacional, em fase
   própria)
4. `politica_ausente`
5. `fonte_operacional_desabilitada`
6. `autorizacao_ausente`
7. `autorizacao_revogada`, `autorizacao_suspensa`
8. `revisao_documental_pendente`
9. `aprovacao_humana_pendente`, `aprovacao_humana_negada`
10. `autorizacao_ainda_nao_vigente`, `autorizacao_vencida`
11. `finalidade_incompativel`
12. `metodo_incompativel`
13. `escopo_incompativel`
14. `condicoes_nao_satisfeitas`
15. `autorizada`

### Cadastros e carregamento

`carregar_politica_permissoes(diretorio=None, *, ambiente=None)` segue a mesma
resolução de diretório de `carregar_configuracao`: argumento, depois
`BRIEFING_CONFIG_DIR`, depois o checkout. O carregamento não depende do cwd, e
o contrato dos três YAML obrigatórios não muda. O YAML é lido pelo mesmo
carregador seguro, que rejeita tags inseguras, chaves duplicadas e campos
desconhecidos.

- A seção `operacionais` deve coincidir exatamente com `fontes.yaml`.
- A seção `candidatas` é a lista de bloqueio das fontes de
  `fontes_candidatas.yaml`.

O pacote mantém a invariante histórica de não ler o cadastro de candidatas.
Por isso a correspondência das candidatas é verificada pelos testes, e não
pelo carregador.

**A elegibilidade operacional é cumulativa.** Uma fonte só é elegível se
atender a todas estas condições:

1. estar no cadastro operacional validado;
2. ter `enabled: true`;
3. não ser candidata;
4. ter política válida;
5. ter as autorizações aplicáveis.

Remover uma fonte da lista de candidatas não a torna elegível: fora do
cadastro operacional, ela é `fonte_desconhecida`.

`PoliticaPermissoes` também valida a própria coerência ao ser construída:

- operacionais e candidatas são disjuntas;
- toda política pertence a uma fonte cadastrada;
- a categoria de cada política coincide com o cadastro.

Além disso, `politicas` e `operacionais` são expostos como cópias defensivas
somente leitura (`MappingProxyType`). Depois da construção, não é possível
inserir, remover ou substituir políticas nem alterar a habilitação de uma
fonte. Mudanças nos dicionários passados ao construtor também não afetam a
política já construída.

### Representação futura do bloqueio na coleta (proposta, não implementada)

O enum `CollectionStatus` **não** foi alterado. Propostas para uma fase
futura:

- **(a)** usar `SOURCE_NOT_QUERIED` com `error_code` estruturado
  `permissao_<motivo>`, por exemplo `permissao_autorizacao_ausente`;
- **(b)** criar uma extensão versionada do contrato com um estado próprio,
  como `blocked_not_authorized`.

Em ambos os casos, uma fonte bloqueada **nunca** recebe `SUCCESS_EMPTY`.
Ausência de autorização não significa ausência de notícias.

### Superfícies públicas (controles futuros, ainda não implementados)

Antes de qualquer armazenamento, envio à IA ou publicação, cada uma destas
superfícies precisará de controle próprio, verificado contra as permissões:

- commits;
- artifacts do Actions;
- logs;
- caches;
- step summaries;
- arquivos temporários;
- prompts;
- respostas brutas da IA;
- HTML público em `docs/`.

**Nenhuma delas está protegida por este módulo hoje.** Esta fase não cria
armazenamento, retenção, envio à IA nem publicação.

### Observações documentais da auditoria (sem alteração de cadastros)

Registradas apenas como observação para fases futuras. Não alteram cadastros,
prioridades configuradas nem permissões.

- Prioridade estratégica alta: OpenAI, INMET, NOAA CPC, ANTT.
- Prioridade média: Microsoft Research, Conab.
- Prioridade alta de cobertura temática: fertilizantes, ANDA, carvão vegetal,
  biorredutores.
- BHKP com prioridade alta na futura Fase 4.
- A API de busca é importante para os 7 temas.
- Há indícios de CAPTCHA nas páginas de IBÁ, Valor, G1 e InfoMoney. A
  limitação está registrada e não deve ser contornada.

## Regras temporais aprovadas

- Fuso: `America/Sao_Paulo` (IANA via `zoneinfo`; nunca offset fixo UTC−3).
- Execução: segunda a sexta. Sábado e domingo são rejeitados com erro explícito.
- Intervalo **semiaberto**: `início <= publicação < fim_exclusivo`, com fim
  exclusivo às **08:00:00** do dia de execução. Para o leitor, a janela termina
  às **07h59** (o limite inclusivo 07:59:59 não é usado internamente porque
  excluiria frações de segundo).

| Edição | Início | Fim exclusivo | Duração nominal |
|---|---|---|---|
| Segunda | sexta anterior 08:00:00 | segunda 08:00:00 | 72 h |
| Terça a sexta | dia anterior 00:00:00 | dia 08:00:00 | 32 h |

Exemplos:

| Edição | Início | Fim exclusivo |
|---|---|---|
| Sexta 27/11/2026 | 26/11/2026 00:00:00 | 27/11/2026 08:00:00 |
| Segunda 30/11/2026 | 27/11/2026 08:00:00 | 30/11/2026 08:00:00 |
| Terça 01/12/2026 | 30/11/2026 00:00:00 | 01/12/2026 08:00:00 |

Continuidade: o fim de sexta coincide exatamente com o início de segunda (sem
lacuna e sem sobreposição); entre segunda e sexta há **sobreposição intencional
de 8 horas** entre edições consecutivas, a ser tratada pela deduplicação
(Fase 2, ainda não implementada).

**Feriados:** política inicial — feriados de segunda a sexta seguem as regras
normais. Não há calendário de feriados; a política pode ser revista.

Os parâmetros ficam em `config/regras.yaml` (`janela_temporal`), que é a fonte
única de verdade; `janela.py` não contém constantes de horário.

### Registro de decisão — janela de segunda-feira

| | |
|---|---|
| Data da decisão | 27/11/2026 |
| Regra anterior | segunda-feira começava na sexta-feira às 18h00 |
| Regra aprovada | segunda-feira começa na sexta-feira às 08h00 |
| Justificativa | eliminar a lacuna semanal de dez horas (sexta 08h00–18h00) sem cobertura |

As edições de 24, 25 e 26/11/2026 foram produzidas sob a regra vigente naquelas
datas e não são classificadas como incorretas por não atenderem à nova regra.

## Tratamento de metadados incompletos

Três níveis são mantidos separados:

1. **Metadado recebido** — `RawPublicationMetadata`: valores brutos (ISO 8601
   nesta fase), possivelmente inválidos ou contraditórios.
2. **Metadado validado** — `Article`: só aceita combinações coerentes; nunca
   aceita datetime sem fuso, nunca cria meia-noite fictícia para datas sem
   horário e nunca usa `retrieved_at` ou `updated_at` como data de publicação.
3. **Decisão temporal** — `TemporalDecision`, com estado explícito:

| Estado | Quando | Elegível? |
|---|---|---|
| `ELIGIBLE_CONFIRMED` | instante com fuso dentro da janela | sim |
| `ELIGIBLE_DATE_ONLY` | sem horário; dia civil inteiro dentro da janela | sim |
| `PENDING_TIME_CONFIRMATION` | sem horário; dia civil parcialmente na janela | não |
| `PENDING_TIMEZONE_CONFIRMATION` | horário/data sem fuso comprovado | não |
| `PENDING_PUBLICATION_DATE` | sem data original (mesmo com data de atualização) | não |
| `REJECTED_OUTSIDE_WINDOW` | fora da janela | não |
| `REJECTED_INVALID_METADATA` | valor inválido, fuso IANA inválido ou contradição | não |

O dia civil é `[00:00 local, 00:00 local do dia seguinte)` no fuso **documentado**
da publicação; o fuso nunca é inferido do idioma ou país do veículo.
Elegibilidade temporal **não** é aprovação editorial nem confirmação independente.

## Contratos de dados (`src/briefing/models.py`)

- `SourceConfig` — fonte cadastrada. *Cadastrada ≠ habilitada*: só pode ser
  habilitada com cadastro completo, URL válida, método de coleta com a URL que o
  método exige e acesso verificado. *Obrigatória ≠ disponível*.
- `ThemeConfig` — tema editorial.
- `PublicationEvidence` — evidência estruturada (RSS, JSON-LD `datePublished`,
  metadado HTML, data visível, API, outro, desconhecido). Os tipos são
  possibilidades futuras, não coletores implementados.
- `RawPublicationMetadata` — metadado recebido.
- `Article` — notícia validada; `article_id` = SHA-256 de `source_id` + URL
  original (estável, sem aleatoriedade).
  - `source_excerpt` — **exclusivamente** um trecho/descrição fornecido pela
    fonte, normalizado; **não** é análise editorial nem resumo executivo (estes
    terão modelo próprio na Fase 3, ainda não implementado).
  - `excerpt_truncated` — `True` quando o trecho foi reduzido ao limite;
    `True` sem `source_excerpt` é rejeitado.
  - Limite técnico em `config/regras.yaml` → `limites.source_excerpt_max_chars`
    (600, **provisório**; não é garantia jurídica de conformidade com direitos
    autorais). Fonte única: nenhuma constante no código.
  - Caminho para descrições recebidas: `Article.criar_a_partir_da_fonte(
    trecho_bruto=..., limite_trecho=cfg.regras.source_excerpt_max_chars, ...)`.
    Uma descrição extensa é truncada e sinalizada, **nunca** causa a perda do
    artigo, e não altera ID, título, URL, autor, datas, evidência ou
    elegibilidade temporal. `verificar_limite_trecho()` confere artigos já
    construídos. O modelo não carrega YAML.
  - `normalizar_trecho(texto, limite)` → `(trecho, truncado)`: `None` ou texto
    vazio/só espaços → `(None, False)`; aplica Unicode NFC, colapsa espaços e
    remove bordas; corta por caractere (nunca por byte), sem separar marcas
    combinantes e sem reticências. Determinístico, sem IA e sem rede.
  - Alteração de contrato (Fase 1A.1): `summary` foi substituído por
    `source_excerpt` + `excerpt_truncated`. Não havia dados persistidos, logo
    não há migração; `from_dict` rejeita o campo antigo.
- `PublicationWindow` — janela semiaberta.
- `TemporalDecision` — decisão com `status`, `reason_code`, descrição, janela e
  `eligible` explícito.
- `CollectionResult` — contrato de resultado de **uma** operação de coleta
  (coletores não implementados). `coleta_vazia_confirmada` é `True` somente
  para `success_empty`: a operação terminou corretamente e retornou zero itens.
  Falha técnica, acesso restrito, coleta parcial ou fonte não consultada nunca
  são coleta vazia.
  - **Coleta vazia ≠ ausência temática.** A propriedade não indica ausência de
    notícias em um tema, no período, em todos os canais da fonte, nem
    cobertura suficiente ou confirmação editorial. Concluir ausência temática
    cabe à futura auditoria de cobertura (Fase 2), que exigirá três famílias de
    fontes efetivamente consultadas. (A propriedade antiga `confirma_ausencia`
    foi removida na Fase 1A.1, sem alias.)

`from_dict` é estrito (rejeita campos desconhecidos); `to_dict` gera JSON puro.

## Configuração

- **Temas** (`config/temas.yaml`): `politica`, `economia`,
  `mercados_financeiros`, `inteligencia_artificial`, `inovacoes_florestais`
  (nacional e internacional); `mercado_aco`, `setor_florestal` (somente Brasil).
  Meta editorial de 3 a 5 notícias quando disponíveis — não obriga preenchimento.
  Palavras-chave ainda não são usadas (sem classificação automática).
- **Fontes** (`config/fontes.yaml`): 25 fontes, **nenhuma habilitada**, todas
  com acesso `unverified`, sem `rss_url` e sem método de coleta (nada foi testado
  nesta fase). `url_provenance` indica a origem de cada URL: 5 fornecidas pelo
  responsável, 7 observadas nas edições históricas, 10 de conhecimento público
  (não verificadas operacionalmente) e 3 pendentes de URL (ministérios, em
  cadastro **pendente**, endereço específico não verificado). As cinco fontes
  florestais obrigatórias (Mais Floresta, Malinovski, Imaflora, Embrapa
  Florestas, Forests News) usam as URLs fornecidas pelo responsável como pontos
  de partida, não como feeds confirmados.
- **Famílias de fontes**: `news_agency`, `general_press`, `financial_press`,
  `government`, `scientific_institution`, `industry_association`,
  `specialized_press`, `corporate_primary`, `civil_society`. Critério: natureza
  editorial predominante do emissor. A família **não comprova independência**:
  duas republicações da mesma agência, ou notícias que reproduzem apenas o
  mesmo comunicado primário, não são confirmações independentes (regra a
  implementar na Fase 2).
- **Regras** (`config/regras.yaml`): cada regra tem `status` —
  `implementada`, `declarada_fase_futura`, `politica_proposta` (ex.: execução
  08h03, publicação até 08h30) ou `decisao_pendente`. Aparecer no YAML **não**
  torna a regra operacional; um teste garante que as regras marcadas como
  implementadas coincidem com as implementadas no código.

A validação rejeita IDs e chaves YAML duplicados, tags YAML inseguras, temas
inexistentes, famílias e enums inválidos, escopos incompatíveis, campos ausentes
ou de tipo incorreto, URLs malformadas, não-HTTPS ou com credenciais (mensagens
redigem credenciais), fontes habilitadas sem método/URL/acesso verificado e
incoerências entre `mandatory` e `mandatory_themes`. A validação de URL é
**exclusivamente sintática** — não comprova que a URL existe.

## Limitações conhecidas

- Nenhuma URL de fonte foi testada; endereços com `public_knowledge_untested`
  podem estar desatualizados.
- Grupos econômicos (`ownership_group`), agências de origem e fusos das fontes
  não foram registrados (pendentes de verificação).
- Apenas ISO 8601 é interpretado em metadados brutos; RFC 2822 (feeds RSS)
  fica para a Fase 1B.
- Horários locais ambíguos/inexistentes em transições de horário de verão
  (inexistentes hoje em `America/Sao_Paulo`) usam a regra padrão do `zoneinfo`.
- Fora do checkout (instalação convencional), a configuração precisa ser
  fornecida por argumento ou `BRIEFING_CONFIG_DIR`; os YAML não vão no wheel.
- Reprodutibilidade: as dependências externas e de build estão fixadas e
  verificadas por hash, mas a versão do próprio `pip` (e a patch do Python 3.12
  no CI) não é fixada; o build do wheel **não** foi comprovado como
  reproduzível byte a byte.
- Não há ferramenta de cobertura de código nem de análise de vulnerabilidades
  (ex.: pip-audit). Testes aprovados **não** comprovam ausência de
  vulnerabilidades nem cobertura integral.
- Os testes de segurança do workflow são estruturais (padrões no YAML) e
  complementam, mas não substituem, revisão humana.
- O limite de 600 caracteres do trecho é técnico e provisório; truncamento
  respeita caracteres e marcas combinantes, mas não clusters de grafemas
  complexos (ex.: emojis compostos por ZWJ) — em geral inofensivo, porém
  documentado.
- O CI não tem proteção de branch associada (configuração administrativa fora
  do escopo): um check com falha não bloqueia o merge automaticamente.
- O contrato de permissões (Fase 1B.2A) ainda não está integrado ao
  diagnóstico nem a nenhum coletor. Ele decide, mas não impede operações por
  si só. A correspondência da lista de candidatas com
  `fontes_candidatas.yaml` é garantida por testes, não pelo carregador.
- A impressão digital estrutural (`impressao_digital`) cobre só fonte,
  categoria e modalidades autorizadas. Ela não substitui um hash integral das
  evidências e das autorizações.
- O pacote `briefing` ainda não faz requisições HTTP. A proteção contra SSRF
  existe só no script de diagnóstico (`scripts/diagnosticar_fontes.py`). A
  extração dela é **requisito obrigatório da Fase 1B.2**, antes de qualquer
  coletor.
- O diagnóstico ainda **não foi executado** contra fontes reais; o prazo
  efetivo e o orçamento foram demonstrados apenas com testes offline
  (relógio simulado, `socketpair` e processos locais).

## Roadmap

| Fase | Escopo | Estado |
|---|---|---|
| 0 | Diagnóstico e baseline | concluída |
| 1A | Fundação técnica e regras temporais | integrada à main (PR #1) |
| 1A.1 | Correções de contratos, portabilidade e configuração | integrada à main (PR #1) |
| 1A.2 | CI e reprodutibilidade | integrada à main (PR #1) |
| 1B.1 | Investigação documental das fontes | concluída com ressalvas (acesso bloqueado no ambiente de desenvolvimento) |
| 1B.1A | Diagnóstico operacional via GitHub Actions | integrada à main (PR #2) |
| 1B.1A.1 | Segurança e robustez operacional do diagnóstico | integrada à main (PR #2) |
| 1B.1B | Execução manual dos diagnósticos (4 grupos) | concluída (02/12/2026; nenhuma fonte habilitada) |
| 1B.1B.1 | Diagnóstico complementar dos endpoints | integrada à main (PR #3); executada em 02/12/2026 |
| 1B.1B.2A | Investigação documental para ampliação | concluída (relatório auditado) |
| 1B.1B.2B | Cadastro isolado de candidatas e grupos de ampliação | integrada à main (PR #4) |
| 1B.1B.2C–2D | Execução e consolidação dos 5 grupos de ampliação | concluídas (08/12/2026; nenhuma fonte habilitada) |
| 1B.1B.2E | Grupo complementar das candidatas (`ampliacao_complementar`) | integrada à main (PR #5) |
| 1B.1B.3–4 | Execução, validação e matriz definitiva de encaminhamento | concluídas (documentais; nenhuma fonte habilitada) |
| 1B.2A | Contrato mínimo de permissões das fontes (`permissoes.py`) | **etapa atual** (todas as 750 combinações bloqueadas) |
| 1B.2B | Extração do núcleo de rede para `src/briefing/` | não iniciada |
| 1B.2C | Integração das permissões ao núcleo de rede | não iniciada |
| 1B | Coletores RSS e fontes diretas (com proteção SSRF) | não iniciada |
| 1C | Workflow experimental de coleta | não iniciada |
| 1D | Avaliação e integração de API de pesquisa | não iniciada |
| 2 | Validação, deduplicação e auditoria | não iniciada |
| 3 | Integração de inteligência artificial | não iniciada |
| 4 | Indicadores econômicos | não iniciada |
| 5 | Geração padronizada do HTML | não iniciada |
| 6 | Publicação automatizada | não iniciada |
| 7 | Testes integrados e monitoramento | não iniciada |
| 8 | Entrada em produção | não iniciada |
