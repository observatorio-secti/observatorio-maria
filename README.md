# Observatório Maria · API

API da **Maria**, agente de IA do Observatório Maria voltado à pesquisa científica, tecnológica e de inovação na Bahia. A API gerencia conversas, gera respostas com modelos de linguagem via LangChain (inclusive em streaming), mantém o catálogo dos bancos de dados que a IA vai consultar e é observável de ponta a ponta com OpenTelemetry.

---

## ✨ O que já existe

| Área | Funcionalidade |
|---|---|
| **Conversas** | Criar, listar (paginado, mais recentes primeiro), detalhar, renomear e excluir (as mensagens vão junto). Título automático a partir da primeira pergunta. |
| **Chat** | Envio de mensagem com resposta completa ou em **streaming (SSE)**, com o texto chegando enquanto é gerado. O histórico da conversa é enviado como contexto ao modelo. |
| **Contrato de conteúdo** | Mensagens em **blocos tipados** (`text`, `chart`, `table`, `researchers`, `productions`, `research_groups`, `graduate_programs`, `dataset`), prontos para gráficos, tabelas e cards no frontend. |
| **Ranking de pesquisadores** | Busca por tema no Simcc ordenada por relevância, com o critério da busca V2 do Simcc, evidências em cada card e a data dos dados. |
| **Construtor de tabelas** | A ferramenta `build_dataset` monta a especificação de uma tabela (grão, colunas, filtros e janela de anos) com o catálogo e a prévia do simcc-back e a entrega como bloco `dataset`. Só monta a tabela: o download é feito na página "Exportar dados" do SimCC, por administradores. Desligada sem `SIMCC_API_URL`. |
| **Modelos de IA** | Três níveis internos (`fast`, `medium`, `advanced`), configuráveis por ambiente e independentes de provedor. Não são expostos nem escolhidos pelo cliente. |
| **Confiabilidade** | Persistência atômica: pergunta e resposta só são gravadas quando a geração termina. Falhas e interrupções não deixam registros parciais. |
| **Observabilidade** | Traces, métricas e logs via OpenTelemetry. O caminho de cada resposta da IA fica visível no Arize Phoenix. Stack local com Grafana, Tempo, Loki e Prometheus. |
| **Catálogo de dados** | Descreve bancos externos para a IA: o que o modelo **enxerga**, como interpreta cada tabela e coluna e o que pode **consultar**. Seed via YAML, sincronização somente leitura com o schema real, exportação e prévia do contexto. Primeira fonte: o banco do módulo de fomento. |
| **Defasagem do schema** | Verificação periódica (e sob demanda) se a origem mudou desde a última sincronização, com o diff do que mudou, sincronização automática opcional e leitura dos valores de enum, apontando os que ainda não têm descrição. |
| **Segurança e Privacidade** | Quarentena semântica contra prompt injection indireto (`<untrusted_database_data>`), mascaramento preventivo de PII (CPF e e-mail via LGPD), limites de consulta (timeout, teto de linhas, consultas por chamada), limite de perguntas por conversa e teto opcional de tokens. |
| **Demo** | Página em `/demo/` para conversar com a Maria, visualizar o contrato de blocos e configurar o catálogo de dados. |

---

## 🧱 Stack

- **Python** 3.12–3.14, **FastAPI** (SSE nativo), **Pydantic Settings**.
- **LangChain** (`init_chat_model`, independente de provedor), começando com **OpenAI**.
- **SQLAlchemy 2.0 assíncrono** (`aiosqlite` em dev, `psycopg` para PostgreSQL) e **Alembic**. A introspecção dos bancos externos usa o `Inspector` do SQLAlchemy.
- **PyYAML** para o seed e a exportação do catálogo.
- **OpenTelemetry** + **OpenInference**. Na stack local: **Collector**, **Grafana Tempo**, **Loki**, **Prometheus**, **Grafana** e **Arize Phoenix** (todos open source, sem assinatura).
- **Pytest** + **pytest-asyncio**, **Ruff**, **Taskipy** e **Poetry**.

---

## 🏗️ Arquitetura

```text
Cliente (frontend / demo)
   │  HTTP JSON  ·  SSE
   ▼
routers/            ← HTTP: validação, códigos de status, tradução para SSE
   │  Depends(...)
   ▼
services/chat.py    ← regra de negócio: contexto, geração em stream, persistência atômica
   │                    │
   ▼                    ▼
models.py (banco)   llm/registry.py (ModelRegistry → BaseChatModel do LangChain)
                        │
observability/  ◄───────┘ span maria.chat, métricas GenAI e logs → OTLP → Collector

routers/catalog.py  ← configuração do catálogo de dados
   │
   ▼
catalog/            ← introspecção somente leitura → banco de origem (ex.: fomento)
                       seed/exportação YAML · prévia do contexto do modelo
```

- **As rotas são finas** e tudo é injetado via `Depends`: sessão do banco, registro de modelos, tracer e callbacks. Nos testes, cada peça é trocada por um fake.
- **O fluxo de geração é um só:** `ChatService.stream_message` gera os eventos, e o envio comum (`send_message`) consome esse mesmo fluxo.
- **O código depende apenas da interface `BaseChatModel` do LangChain**, então trocar de provedor é questão de configuração.

### Estrutura de diretórios

```text
.
├── pyproject.toml / poetry.lock     # Dependências, Ruff, Pytest e Taskipy
├── alembic.ini · migrations/        # Migrações do banco (Alembic async)
├── Dockerfile · compose.prod.yaml   # Imagem e deploy em produção
├── docs/deploy.md                   # Guia de deploy ao lado das fontes de dados
├── catalog/                         # Seeds YAML do catálogo (um arquivo por fonte)
│   ├── fomento.yaml
│   ├── simcc.yaml
│   └── oda.yaml
├── evals/
│   ├── reference.yaml               # Perguntas de referência para `task eval`
│   └── results/                     # Relatórios JSON das avaliações (fora do git)
├── observability/                   # Stack local de observabilidade (Docker Compose)
│   ├── compose.yaml
│   ├── otel-collector.yaml          # Roteamento: Tempo, Phoenix, Prometheus e Loki
│   ├── tempo.yaml · loki.yaml · prometheus.yml
│   └── grafana/                     # Datasources correlacionados e dashboard "Maria · API e IA"
├── openspec/                        # Specs do sistema e mudanças (planejamento)
├── src/observatorio_maria/
│   ├── app.py                       # FastAPI, routers, handler 503, demo e telemetria
│   ├── settings.py                  # Configurações (Pydantic Settings)
│   ├── database.py                  # Engine async e get_session
│   ├── models.py                    # Conversas, mensagens e tabelas do catálogo
│   ├── schemas.py                   # Schemas da API, blocos, eventos SSE e catálogo
│   ├── catalog/
│   │   ├── introspection.py         # Leitura somente leitura do schema de origem
│   │   ├── sync.py                  # Fusão do schema com o catálogo
│   │   ├── drift.py                 # Impressão digital, diff, verificação e ciclo periódico
│   │   ├── yaml_io.py               # Formato YAML, seed e exportação
│   │   ├── seed.py                  # Comando `task seed`
│   │   └── context.py               # Texto que o modelo recebe sobre uma fonte
│   ├── llm/
│   │   ├── registry.py              # ModelTier, ModelRegistry e get_model_registry
│   │   └── prompts.py               # Prompt de sistema da Maria
│   ├── query/                       # Ferramentas do agente sobre as fontes
│   │   ├── validator.py · execution.py  # Validação do SQL e execução somente leitura
│   │   ├── row_scope.py              # Escopo obrigatório dos grupos ODA/SIMCC
│   │   ├── oda_validation.py         # Enums e busca textual da fonte ODA
│   │   ├── federation.py · federated_validator.py  # Consultas entre fontes (DuckDB)
│   │   ├── match_text.py · sanitization.py  # MATCH_TEXT, quarentena e mascaramento
│   │   ├── datasets.py              # Cliente do construtor de tabelas do simcc-back (catálogo e prévia)
│   │   ├── cards.py                 # Hidratação dos cards de pesquisadores e produções
│   │   ├── ranking.py               # Ranking de pesquisadores sobre o índice de busca do Simcc
│   │   └── tool.py                  # QueryRunner e ferramentas LangChain
│   ├── services/
│   │   ├── chat.py                  # ChatService (stream_message / send_message)
│   │   └── assembly.py              # Divide o texto e posiciona gráficos e tabelas
│   ├── evaluation/                  # Comando `task eval` (avaliação com modelo real)
│   │   ├── reference.py             # Formato e carregamento das perguntas de referência
│   │   ├── checks.py                # Critérios numbers, list e sources
│   │   ├── judge.py                 # Critério judge (modelo-juiz)
│   │   ├── runner.py                # Execução pelo ChatService numa cópia do banco
│   │   ├── verify.py                # Conferência das respostas esperadas (--check-expected)
│   │   └── report.py                # Relatório no terminal e em JSON
│   ├── routers/
│   │   ├── health.py                # /health
│   │   ├── conversations.py         # /conversations, mensagens e streaming
│   │   └── catalog.py               # /catalog: fontes, entidades, colunas e relacionamentos
│   ├── observability/
│   │   ├── telemetry.py             # Setup do OpenTelemetry (OTLP)
│   │   └── genai.py                 # Métricas GenAI (callback) e tracer OpenInference
│   └── demo/                        # Página de demonstração (HTML, CSS e JS)
└── tests/                           # Testes assíncronos com fakes do LangChain
```

---

## 🚀 Começando

### Pré-requisitos

- Python 3.12, 3.13 ou 3.14 e [Poetry](https://python-poetry.org/) 2.x.
- Uma chave da OpenAI (`OPENAI_API_KEY`).
- Docker com Compose, opcional, para a stack de observabilidade.

### 1. Instalar

```bash
poetry install
```

O `poetry.toml` já cria o `.venv` dentro do projeto. Use `poetry run <comando>` ou ative com `source .venv/bin/activate`.

### 2. Configurar

```bash
cp .env.example .env
```

Preencha ao menos o `OPENAI_API_KEY`. Sem a stack de observabilidade rodando, defina `OTEL_SDK_DISABLED=true` (veja [Configuração](#️-configuração)).

### 3. Criar o banco

```bash
alembic upgrade head
```

Para carregar o catálogo das fontes, defina as URLs das fontes que estiverem disponíveis e rode o seed (veja [Catálogo de dados](#-catálogo-de-dados)):

```bash
task seed
```

### 4. Rodar

```bash
task run
```

- API: http://localhost:8000
- Documentação interativa: http://localhost:8000/docs
- Demo: http://localhost:8000/demo/

### 5. Observabilidade (opcional)

```bash
docker compose -f observability/compose.yaml up -d
```

Com a stack no ar e `OTEL_SDK_DISABLED=false`, a API passa a enviar telemetria automaticamente (veja [Observabilidade](#-observabilidade)).

---

## 🚢 Deploy em produção

A Maria sobe em um projeto Docker Compose próprio (`compose.prod.yaml`), ao lado do observatório de fomento, do Simcc e do ODA, sem alterar os composes deles. Guarda conversas e catálogo num SQLite dentro de um volume Docker, sem servidor de banco próprio, só **lê** os bancos de origem pelas redes Docker e expõe a API na porta `11309`.

```bash
docker compose -f compose.prod.yaml up -d --build
```

Antes de subir, crie/configure usuários somente leitura nos bancos do fomento, Simcc e ODA e configure as redes e URLs correspondentes. Para o ODA, use `ODA_NETWORK` (padrão `maria_IA`) e `ODA_DATABASE_URL`. O passo a passo completo está em [docs/deploy.md](docs/deploy.md).

---

## ⚙️ Configuração

As variáveis são lidas do ambiente e do `.env` pelo `Settings` (pydantic-settings), e o ambiente tem prioridade. As variáveis do `.env` que não são campos do `Settings`, como as credenciais dos provedores (`OPENAI_API_KEY`), as URLs das fontes (`*_DATABASE_URL`) e as do OpenTelemetry, são exportadas para o ambiente na inicialização da API e do `task eval`, porque esses componentes leem o ambiente diretamente.

| Variável | Descrição | Padrão |
|---|---|---|
| `DATABASE_URL` | URL do banco com **driver assíncrono** | `sqlite+aiosqlite:///./observatorio.db` |
| `ENVIRONMENT` | Nome do ambiente | `development` |
| `DEMO_ENABLED` | Serve a demo em `/demo/` | `true` |
| `ROOT_PATH` | Prefixo público da API atrás de proxy reverso, sem barra final (ex.: `/api-maria`). Faz o `/docs` e a demo funcionarem pelo prefixo, com o proxy removendo-o ou não | vazio |
| `CORS_ORIGINS` | Origens liberadas via CORS para clientes no navegador em outro domínio/porta (ex.: o `simcc-front`), separadas por vírgula. Vazio desliga o CORS | vazio |
| `OPENAI_API_KEY` | Credencial da OpenAI, lida pelo SDK do provedor | — |
| `LLM_FAST_MODEL` / `LLM_MEDIUM_MODEL` / `LLM_ADVANCED_MODEL` | Modelo de cada nível interno, no formato `provedor:modelo` | `openai:gpt-6-luna` |
| `LLM_*_MODEL_KWARGS` | Parâmetros extras do modelo, em JSON | `{"reasoning_effort": "low"}` |
| `OTEL_SDK_DISABLED` | Desliga toda a telemetria | `false` |
| `OTEL_SERVICE_NAME` | Nome do serviço nos sinais | `observatorio-maria` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Endpoint OTLP/HTTP do Collector | `http://localhost:4318` |
| `OPENINFERENCE_HIDE_INPUTS` / `OPENINFERENCE_HIDE_OUTPUTS` | Oculta o texto das mensagens nos traces (LGPD) | `false` |
| `CATALOG_CHECK_INTERVAL_SECONDS` | Intervalo da verificação de defasagem do catálogo (também roda ao iniciar). `0` desliga | `3600` |
| `CATALOG_OBSERVED_VALUES_MAX` | Máximo de valores distintos para uma coluna de texto ter seus valores lidos da origem; acima disso é texto livre | `50` |
| `CATALOG_CONTEXT_VALUES_MAX` | Máximo de valores observados para uma coluna com listagem `auto` listá-los no contexto do modelo. Acima disso, os valores continuam guardados, mas não vão para o prompt | `20` |
| `QUERY_MAX_ROWS` | Limite máximo de linhas devolvidas por consulta | `100` |
| `QUERY_TIMEOUT_SECONDS` | Limite de tempo de execução por consulta na origem | `15` |
| `QUERY_MAX_PER_CALL` | Máximo de consultas SQL executadas por chamada do modelo | `4` |
| `QUERY_MAX_ESTIMATED_COST` | Custo estimado máximo de consulta via EXPLAIN no PostgreSQL (0 desliga) | `100000` |
| `QUERY_FEDERATED_MEMORY_LIMIT` | Memória de cada consulta entre fontes | `512MB` |
| `QUERY_FEDERATED_THREADS` | Threads de cada consulta entre fontes | `2` |
| `QUERY_FEDERATED_MAX_CONCURRENT` | Consultas entre fontes ao mesmo tempo; as demais esperam, dentro do tempo limite | `2` |
| `MARIA_AGENT_MAX_MODEL_CALLS` | Orçamento máximo de chamadas ao modelo por resposta da Maria | `6` |
| `CONVERSATION_MAX_QUESTIONS` | Perguntas por conversa. Na seguinte, a API responde 429 e orienta a iniciar uma nova conversa. `0` desliga | `10` |
| `CONVERSATION_TOKEN_CEILING` | Teto opcional de tokens acumulados por conversa, como trava de custo. `0` desliga | `0` |
| `HISTORY_MAX_ROWS` | Linhas de cada gráfico e tabela anteriores enviadas ao modelo no histórico. `0` envia só o resumo | `20` |
| `FOMENTO_DATABASE_URL` | URL do banco do fomento, com driver assíncrono (`postgresql+psycopg://…`). O nome da variável é definido por fonte no catálogo | — |
| `SIMCC_API_URL` | URL base pública do simcc-back (ex.: `https://host/simcc/api`), usada pelo construtor de tabelas (`/v2/datasets`, sem autenticação). Vazio desliga a ferramenta `build_dataset` | — |
| `SIMCC_DATABASE_URL` | URL do banco de leitura do Simcc (`postgresql+psycopg://…/simcc`), usada pela fonte `simcc` | — |
| `ODA_DATABASE_URL` | URL somente leitura do PostgreSQL do ODA (`postgresql+psycopg://oda_leitura:…@postgres:5432/oda_db`) | — |
| `ODA_NETWORK` | Rede Docker externa compartilhada com o PostgreSQL do ODA | `maria_IA` |

---

## 🌐 API

| Método | Rota | Descrição |
|---|---|---|
| GET | `/health` | Verifica a API e o banco |
| POST | `/conversations` | Cria uma conversa (`title` opcional) |
| GET | `/conversations?offset=0&limit=20` | Lista conversas, mais recentes primeiro (`limit` ≤ 100) |
| GET | `/conversations/{id}` | Detalha uma conversa, com `questions_asked` e `questions_limit` (nulo com o limite desligado) |
| PATCH | `/conversations/{id}` | Renomeia (`{"title": "..."}`) |
| DELETE | `/conversations/{id}` | Exclui a conversa e as mensagens (204) |
| GET | `/conversations/{id}/messages` | Histórico em ordem cronológica |
| POST | `/conversations/{id}/messages` | Envia `{"content": "..."}` e retorna `{user_message, assistant_message}` |
| POST | `/conversations/{id}/messages/stream` | Igual ao anterior, mas a resposta chega em **Server-Sent Events** |

Os endpoints do catálogo estão em [Catálogo de dados](#-catálogo-de-dados).

O corpo de envio aceita **somente** `content` (1 a 10.000 caracteres). Campos extras, como tentar escolher o modelo, são rejeitados com 422.

### Mensagens e blocos de conteúdo

```json
{
  "id": "…", "conversation_id": "…", "role": "assistant",
  "content": [{"type": "text", "text": "Markdown…"}],
  "created_at": "2026-10-23T08:00:00Z"
}
```

`content` é uma lista de blocos discriminados por `type`. O frontend renderiza cada bloco conforme o tipo e **deve ignorar tipos desconhecidos**. Assim, novos blocos não quebram clientes antigos.

```json
[
  {"type": "text", "text": "Em 2024 houve aumento nas bolsas:"},
  {"type": "chart", "chart_type": "bar", "title": "Bolsas por ano",
   "x": {"key": "ano", "label": "Ano", "type": "category"},
   "series": [{"key": "bolsas", "label": "Bolsas", "unit": "un"}],
   "data": [{"ano": "2023", "bolsas": 120}, {"ano": "2024", "bolsas": 150}]},
  {"type": "table", "title": "Detalhe",
   "columns": [{"key": "ano", "label": "Ano"}, {"key": "bolsas", "label": "Bolsas", "type": "number"}],
   "rows": [{"ano": "2023", "bolsas": 120}]}
]
```

Hoje a Maria produz blocos `text`, `chart`, `table`, `researchers`, `productions`, `research_groups`, `graduate_programs` e `dataset` a partir de consultas a fontes de dados ativas do catálogo.

O bloco `text` vem primeiro e explica as visualizações: o que mostram, o principal destaque e as ressalvas. Depois de pedir gráficos, tabelas ou cards estruturados, o modelo é chamado mais uma vez, sem ferramentas, para escrever essa explicação, e a última chamada do orçamento também é sem ferramentas. Uma resposta só com visualizações ou cards é aceita como exceção, quando o modelo não devolve texto.

Além de gráficos (`ChartBlock`) e tabelas (`TableBlock`) — reservados para respostas analíticas e agregadas —, a Maria oferece ferramentas especializadas para listar ou encontrar entidades com **divisão de responsabilidades**: a Maria entrega a referência oficial (`id`) + fallback mínimo + evidência (no ranking), e o frontend hidrata os detalhes completos diretamente nas APIs oficiais (`simcc-v2` / `ODA`):
- `show_researchers`: gera um bloco `researchers` com referência oficial e fallback mínimo (`id`, `name`, `affiliations` opcional). Campos legados (`lattes_id`, `orcid`, `photo_url`, `abstract`, `city`, `state`, `territory`, `graduation`, `openalex_id`, `metrics`) permanecem opcionais no schema apenas para leitura de histórico antigo.
- `search_researchers`: encontra pesquisadores que trabalham com um tema e os ordena por relevância, com o mesmo critério da busca V2 do Simcc (ver **Ranking de pesquisadores** em 🗂️ Catálogo de dados). Cria o bloco `researchers` na ordem do ranking, com `ranking` no bloco e `evidence` em cada card, sem passar por `show_researchers`.
- `show_productions`: gera um bloco `productions` a partir de `id` ou `canonical_id` com fallback mínimo (`id`, `type`, `title`, `type_label`, `year`). Aceita os **12 tipos** da `simcc-v2`: `article`, `book`, `book_chapter`, `patent`, `software`, `event`, `research_project`, `brand`, `guidance`, `report`, `magazine_text` e `event_work`. Os campos `authors` e `details` permanecem opcionais apenas para leitura de histórico antigo.
- `show_research_groups`: gera um bloco `research_groups` com grupos de pesquisa do ODA (sempre dentro do recorte institucional SIMCC) a partir de `gp.id` (ID ODA) ou `dgp_id`, entregando o contrato enxuto (`id`, `name`, `institution_label`).
- `show_graduate_programs`: gera um bloco `graduate_programs` com programas de pós-graduação do Simcc a partir de `graduate_program_id` (ou `id`/`code`), entregando o contrato enxuto (`id`, `name`, `acronym`, `institution_label`).
- `build_dataset`: monta uma tabela para exportar (`title` e `spec`) com o catálogo e a prévia do construtor de tabelas do simcc-back (`GET /v2/datasets/catalog` e `POST /v2/datasets/preview`, públicos). Só existe com `SIMCC_API_URL` e conta no limite de consultas por chamada. Chaves de colunas fora do catálogo para o grão são recusadas com a lista das válidas, e a recusa 422 do simcc-back (`invalid_column`, `invalid_filter`) volta ao modelo com a mensagem e os detalhes. O catálogo fica em cache por 10 minutos. A Maria não gera arquivo: o download é feito na página "Exportar dados" do SimCC, por administradores.

Bloco `dataset`, com a `spec` pronta para a página de exportação, até 10 linhas da prévia e `total_rows` com o total da tabela. As células de lista vêm como listas de texto, e `columns[].type` é `string`, `integer`, `number`, `list` ou `date`:

```json
{"type": "dataset", "title": "Programas com artigos A1 e A2", "source": "simcc",
 "spec": {"grain": "graduate_program", "columns": ["name", "institution", "articles_a1"],
          "filters": {"collection": ["simcc"]}, "window": {"year_start": 2021, "year_end": 2024},
          "sort": {"key": "articles_a1", "order": "desc"}},
 "columns": [{"key": "name", "label": "Nome", "type": "string"},
             {"key": "institution", "label": "Instituição (sede)", "type": "string"},
             {"key": "articles_a1", "label": "Artigos A1", "type": "integer"}],
 "rows": [{"name": "Saúde Coletiva", "institution": "UFBA", "articles_a1": 84}],
 "total_rows": 62,
 "notices": ["Cada produção conta uma vez por linha. Somar linhas repete produções em coautoria."]}
```

No histórico enviado ao modelo, um bloco `dataset` anterior aparece com a `spec` (JSON), as colunas, o total e os avisos, para pedidos como "agora adicione patentes" editarem a spec anterior. Ele não recebe identificador `h1`, `h2`…: não é reapresentado com `show_table`. As linhas mostradas ao modelo na resposta da ferramenta vão em `<untrusted_database_data>`, mascaradas.

Num bloco `researchers` vindo de `search_researchers`, `total` é o número de pesquisadores encontrados (os cards são os mais relevantes, até 20) e `truncated` é falso. Os campos novos são opcionais, e blocos gravados sem eles continuam válidos:

```json
{"type": "researchers", "title": "Especialistas em dengue", "total": 438, "truncated": false,
 "ranking": {"term": "dengue",
             "criterion": "Ordem por relevância do termo no resumo do currículo e nas produções, com o mesmo critério da busca do Simcc.",
             "fields": ["Títulos de artigos, livros, capítulos, patentes, softwares e eventos", "Palavras-chave e resumos dos artigos (OpenAlex)", "Áreas de atuação", "Nome e resumo do currículo"],
             "data_as_of": "2026-11-08T03:00:00Z"},
 "researchers": [{"id": "…", "name": "…",
                  "affiliations": [{"institution_name": "Universidade Federal da Bahia", "institution_acronym": "UFBA"}],
                  "evidence": {"total": 38, "by_type": {"ARTICLE": 30, "PATENT": 8},
                               "items": [{"type": "ARTICLE", "title": "…", "year": 2025},
                                         {"type": "PROFILE", "title": null, "year": null}]}}]}
```

`evidence.items` traz até 3 evidências pela maior relevância. Os tipos são `ARTICLE`, `BOOK`, `BOOK_CHAPTER`, `PATENT`, `SOFTWARE`, `PARTICIPATION_EVENT`, `AREA_SPECIALTY` e `PROFILE` (o resumo do currículo, sem o texto). `data_as_of` é a data do último refresh do índice de busca do Simcc e pode ser nula.

O modelo pode posicionar cada visualização no texto com `[[bloco:N]]`, usando o `block_index` devolvido pela ferramenta. Nesse caso, `content` tem vários blocos `text`, e o cliente deve renderizar a lista em ordem. Blocos não citados vêm depois do texto, marcadores inválidos são removidos, e o marcador nunca chega ao cliente.

Em `show_chart` e `show_table`, o modelo informa rótulos em `labels` (coluna → rótulo) e, nos gráficos, unidades em `units` (série → unidade). As chaves dos blocos continuam sendo as colunas do resultado. Sem rótulo, a coluna usa a chave legível: `total_bolsas` vira `Total bolsas`. Rótulo de coluna fora do bloco é ignorado.

Para comparar categorias ao longo de `x`, `show_chart` recebe `group_by` com a coluna de categoria e uma só coluna em `series`, em gráficos `bar`, `line` ou `area`. A API gera uma série por valor, uma linha de `data` por valor de `x`, e grava a coluna em `group` (`key`, `label`). A chave da série vem do valor, em ASCII (`Bolsa PQ-1A` vira `bolsa_pq_1a`), e o rótulo mantém o texto original. Combinação sem dados fica `null`, e grupo nulo vira `Não informado`. Eixos `number` e `date` saem ordenados. Clientes não precisam tratar esses gráficos à parte: `group` é opcional, e mensagens gravadas sem o campo voltam com ele nulo.

O pedido é recusado, e o modelo recebe o motivo, em três casos: `x` repetido sem `group_by` (dispersão aceita), par de `x` e grupo repetido e mais de 5 grupos. Nada é somado no servidor, porque médias e percentuais não podem ser somados: o modelo refaz a consulta.

`chart_type` aceita `bar`, `line`, `area`, `pie`, `donut` e `scatter`. Gráficos `bar` também têm `orientation` (`vertical`, o padrão, ou `horizontal`) e `stacking` (nulo, o padrão, `absolute` ou `percent`). O empilhamento exige ao menos duas séries, informadas em `series` ou geradas por `group_by`. Com `percent`, `data` continua com os valores absolutos, e o cliente calcula a proporção, tratando nulo como zero. Negativos são recusados nesse modo. `pie` e `donut` aceitam até 5 registros, e `donut` aceita uma só série. Clientes que ignorem `orientation` e `stacking` desenham barras comuns com os dados corretos, e mensagens gravadas voltam com os valores padrão.

No bloco `table`, uma coluna tem o tipo `string` quando a chave traz o termo `ano` ou `year` (`ano_inicio`, `start_year`) e todos os valores são inteiros de 1900 a 2100. Assim, clientes não formatam `2020` como `2.020`. Os valores continuam numéricos nas linhas, e a regra também vale para blocos já gravados.

`chart` e `table` têm `truncated`, verdadeiro quando o resultado foi cortado por `QUERY_MAX_ROWS`. Mensagens gravadas sem o campo valem como `false`. Um `LIMIT` escrito na própria consulta não marca o campo.

`chart` e `table` também trazem `origin`, gravado a partir da consulta usada: nomes das fontes (`sources`), descrição (`description`, com CPF e e-mail mascarados), momento da consulta (`queried_at`) e, entre fontes, `coverage` com `keys` e `found`. O SQL não entra no bloco. Mensagens gravadas sem o campo voltam com `origin` nulo.

No histórico enviado ao modelo, gráficos e tabelas anteriores trazem o resumo e até `HISTORY_MAX_ROWS` linhas, com células de até 200 caracteres. Esses valores vão sempre em `<untrusted_database_data>`, mascarados, mesmo que o bloco gravado seja antigo e não esteja. Gráficos e tabelas novos já nascem com CPF e e-mail mascarados.

Esses blocos anteriores também ficam disponíveis como resultados `h1`, `h2`…, em ordem cronológica, citados no histórico com as chaves das colunas. Em gráficos agrupados, os rótulos das séries vêm do banco e só aparecem nos valores em quarentena. Assim, `show_chart` e `show_table` reapresentam os dados sem consultar as origens, e o novo bloco herda `truncated` e `origin`, com a data da consulta original. Só o que foi gravado no bloco pode ser reusado.

Respostas que consultaram dados terminam com um bloco `suggestions` (`questions`, com até 3 perguntas de continuação), gerado no nível `fast` depois da resposta. Se a geração falhar, o bloco só não vem. Ele fica fora do histórico enviado ao modelo e não aparece na última pergunta permitida da conversa.

### Streaming (Server-Sent Events)

`POST /conversations/{id}/messages/stream` emite os eventos nesta ordem:

| Evento | Dados | Quando |
|---|---|---|
| `message.user` | `MessagePublic` da pergunta | Logo no início |
| `activity` | `{"kind": "query", "source": "…", "description": "…"}` | Antes de cada consulta a uma fonte de dados |
| `content.delta` | Fragmento de texto (`type: "text", text: "…"`) ou bloco inteiro (`type: "chart"` / `"table"` / `"researchers"` / `"productions"` / `"research_groups"` / `"graduate_programs"` / `"suggestions"`, `block: {…}`), com `index` crescente: a posição do bloco na resposta | Conforme texto é gerado ou blocos de dados são entregues, na ordem da resposta |
| `message.assistant` | `MessagePublic` da resposta, **já persistida** | Ao final |
| `error` | `{"detail": "…"}` | Se o modelo falhar depois de iniciado o stream; nada é gravado |

```bash
curl -N -X POST http://localhost:8000/conversations/<id>/messages/stream \
  -H 'Content-Type: application/json' -d '{"content": "O que é a FAPESB?"}'
```

Como o `EventSource` do navegador só faz `GET`, o cliente usa `fetch` e lê o corpo como stream. A demo (`src/observatorio_maria/demo/app.js`, função `streamEvents`) tem um exemplo completo.

Se o cliente fechar a conexão no meio, a geração é interrompida e nada é gravado. Em produção, configure o proxy reverso para não fazer buffer (por exemplo, `X-Accel-Buffering: no` no Nginx), senão o efeito de streaming se perde.

### Erros

| Status | Quando |
|---|---|
| 404 | Conversa inexistente |
| 422 | Corpo inválido ou campos extras |
| 502 | O modelo falhou no envio comum; nada é gravado |
| 503 | Os modelos não puderam ser configurados (ex.: falta `OPENAI_API_KEY`) |

---

## 🗂️ Catálogo de dados

O catálogo descreve os bancos de outros sistemas que a Maria vai consultar. Ele fica no banco da própria Maria, e os bancos de origem **nunca são alterados**: a sincronização abre uma conexão somente leitura e só lê o schema.

```text
catalog/fomento.yaml  ┐
catalog/simcc.yaml    │
catalog/oda.yaml      ├─task seed────────┐
catalog/concepts.yaml ┘                  │
                                          ▼
bancos de origem ──sincronizar──▶  catálogo (banco da Maria)  ◀── API / demo
                   (só leitura)           │
                                          ▼
                                 prévia do contexto do modelo
```

Há três fontes:

| Fonte | Banco | Conteúdo |
|---|---|---|
| `fomento` | Banco do módulo de fomento (`FOMENTO_DATABASE_URL`) | Bolsas, projetos, bolsistas, instituições, áreas e territórios |
| `simcc` | Banco de leitura do Simcc (`SIMCC_DATABASE_URL`) | Currículo Lattes: artigos, livros, capítulos, patentes, softwares, participação em eventos e projetos de pesquisa |
| `oda` | Banco do ODA (`ODA_DATABASE_URL`) | Grupos de pesquisa SIMCC, instituição sede, pesquisadores, linhas de pesquisa e setores de aplicação |

**Grupos do ODA no SIMCC.** A Maria aplica um recorte obrigatório: só consulta grupos cuja instituição vinculada como `SEDE` seja uma das 11 instituições do SIMCC. O mesmo escopo limita instituições, pesquisadores, linhas e setores associados a esses grupos. O filtro atua na árvore SQL validada, e entidades ODA fora da lista permitida são recusadas; não depende das instruções do modelo. Parceiras não são tratadas como sede. A conexão é somente leitura e não cria objetos no PostgreSQL do ODA.

O critério institucional segue `shared/database/src/simcc.ts` do ODA: siglas SIMCC, prefixo `IFBA -` para campi e FIOCRUZ com `Moniz` no nome. Não há correspondência ampla pelo nome da universidade. A busca textual resolve aliases e CTEs antes de incluir filtros; os rótulos de enum são verificados pelos metadados sincronizados (ex.: `sede`, não `SEDE`). As categorias observadas também são lidas com o escopo SIMCC; falhas descartam valores ODA antigos. Consultas entre fontes com o ODA (`query_across_sources`) usam a ligação `oda.public.pesquisador.lattes_id = simcc.public.researcher.lattes_id` e recebem o mesmo recorte SIMCC nas tabelas ODA e na contagem de cobertura. Pesquisadores em consultas exclusivas do ODA são apresentados em tabela a partir do resultado consultado, sem hidratação no Simcc. Conte grupos e pessoas por IDs distintos após junções.

Na fonte ODA, a proteção de colunas somente para agregação resolve cada alias no seu próprio escopo, inclusive em subconsultas e CTEs. A busca textual considera todos os ramos de `UNION`: cada origem precisa ser pesquisável. Os enums também são conferidos em `COALESCE` e `CASE`; conversões explícitas para texto continuam sendo comparações textuais. Falhas de conexão antes da leitura descartam categorias ODA antigas. O entrypoint de produção inclui `catalog/oda.yaml`, criando a fonte quando ainda não existe sem sobrescrever edições.

**Simcc.** As tabelas base do Simcc têm uma linha por pesquisador autor e servem para perguntas sobre pesquisadores. As views `mv_canonical_*` têm uma linha por produção, sem repetir coautores, e servem para totais. As instruções da fonte explicam isso ao modelo. Arrays, JSON, `tsvector` e campos internos do ETL do Simcc ficam ocultos. Nome, ORCID e resumo do currículo têm acesso `full`, por decisão do projeto: a Maria pode citar pesquisadores, inclusive ao relacionar com bolsistas do fomento. Para mudar isso, passe as colunas para `aggregate` ou oculte-as pela API ou pela demo. Um pesquisador pode ter várias instituições, ligadas por `researcher_institution`; o antigo `researcher.institution_id` fica fora do contexto, e as instruções orientam `COUNT(DISTINCT ...)` ao contar pesquisadores por instituição.

**Ranking de pesquisadores.** Perguntas por tema ("quem pesquisa dengue?") usam a ferramenta `search_researchers`, e não SQL escrito pelo modelo. Ela lê, somente leitura e com SQL fixo, o índice de busca que o simcc-back mantém: `mv_search_documents` (títulos das produções, palavras-chave e resumos dos artigos do OpenAlex e áreas de atuação) e `mv_researcher_search` (nome e resumo do currículo). A ordem segue a busca V2 do Simcc: relevância do resumo × 1,5 + maior relevância entre as produções + ln(produções que casam + 1), com desempate por nome. O ranking considera todas as coleções do Simcc, inclusive os bolsistas da Fapesb importados na coleção `fomento`; a busca V2 filtra só a coleção `simcc` por padrão, então a lista da Maria equivale a `GET /v2/researcher?...&collection=all`. O termo usa a busca em português sem acentos (radicais, `"frase exata"`, `OR` e `-exclusão`). Filtros opcionais: período e tipos das produções (com tipos, o resumo não conta) e instituição por sigla ou nome. Com sigla ou nome exato, entram também as unidades com o texto no nome ("Escola de Enfermagem - UFBA"), e um texto que casa com mais de 20 instituições sem correspondência exata é recusado como ambíguo. A data dos dados vem de `mv_refresh_metadata`. Qualis, citações e índice h não entram na ordem, e a demo avisa isso. A Maria nunca cria nem atualiza essas views: com elas ausentes ou vazias, a ferramenta devolve erro e o modelo diz que a busca por relevância está indisponível. A ferramenta conta no limite de consultas por chamada e respeita `QUERY_TIMEOUT_SECONDS`, mas não passa pelo validador nem pelo teto de custo, porque a consulta é fixa e usa os índices GIN das views.

**Território de identidade no Simcc.** O território é um dado do vínculo, em `researcher_institution.identity_territory`, e um pesquisador pode contar em mais de um. As instruções da fonte orientam `COUNT(DISTINCT researcher_id)`, proíbem somar territórios como total geral e mandam dizer que o dado não está disponível quando a coluna estiver vazia, sem inferir o território por cidade ou instituição.

**Fomento × Simcc.** `pesquisadores.lattes` (fomento) e `researcher.lattes_id` (Simcc) são o mesmo identificador. A ferramenta `query_across_sources` junta as duas fontes numa consulta só, com tabelas no formato `fonte.schema.tabela`, e roda num DuckDB em memória criado para cada consulta. As regras são as de `query_data`, e as fontes só se juntam por **ligações** declaradas no catálogo: cruzar instituições por nome, por exemplo, é recusado. Junto da ligação, a consulta também pode comparar datas e números das duas fontes com `>`, `>=`, `<`, `<=` e `BETWEEN`, o que permite perguntar se um artigo saiu durante uma bolsa; texto, `<>`, `LIKE` e igualdade fora das ligações continuam recusados. `QUERY_MAX_ROWS` limita as linhas devolvidas, não as cruzadas, e o contexto do modelo diz isso. Com a ligação, o resultado traz `coverage`, com quantas chaves a fonte de origem tem e quantas foram encontradas na outra, e o modelo é orientado a informar esses números. Consultas de uma fonte só seguem o caminho de sempre.

**Produção durante a bolsa.** A política do conceito `pesquisadores` orienta comparar o ano da produção com os anos da bolsa, tratar a bolsa sem término como sem limite final e contar sem repetir coautores, por DOI ou por título e ano. A resposta diz que a comparação é por ano e que a vigência não prova financiamento. O seed não sobrescreve conceitos existentes: em uma instalação já semeada, aplique a política com `PATCH /catalog/concepts/pesquisadores`.

**Conceitos em várias fontes.** O mesmo nome aparece nas duas fontes com significados diferentes: projetos com bolsa (fomento) e projetos do currículo Lattes (Simcc); instituições das bolsas e afiliações dos pesquisadores; bolsistas e pesquisadores com currículo. Um **conceito** reúne as entidades de cada fonte e guarda a **política de resposta**: o que o conceito é em cada fonte, qual responde pelo sentido da pergunta e, sem sentido definido, qual é a padrão, dizendo a origem do número e mencionando a outra fonte numa frase, nunca somando as duas. O prompt recebe a seção "Conceitos em várias fontes" antes das fontes, só com conceitos que têm entidades visíveis em pelo menos duas fontes incluídas, e cada entidade vinculada indica o conceito no contexto da sua fonte. Conceitos são dado editorial: a sincronização nunca os altera, e excluir um conceito só desvincula as entidades. `catalog/concepts.yaml` traz `projetos`, `instituicoes` e `pesquisadores`, com as entidades no formato `fonte:schema.entidade`.

| Nível | Configuração |
|---|---|
| **Fonte** | Nome, descrição, **instruções de negócio** para a IA, variável de ambiente com a conexão (nunca a URL), schemas a ler e liga/desliga |
| **Entidade** (tabela, view ou view materializada) | Rótulo, descrição, sinônimos, **visível** (o modelo enxerga) e **consultável** (o modelo pode consultar). Consultável exige visível |
| **Coluna** | Rótulo, descrição, sinônimos, valores conhecidos com significado, **visível**, **pesquisável** (habilita busca textual via `MATCH_TEXT`), **listar valores** no contexto (`auto`, `always` ou `never`) e **acesso**: `full` (pode ler valores) ou `aggregate` (só filtrar, agrupar e contar; para dados pessoais) |
| **Relacionamento** | Liga/desliga e descrição. Vêm das chaves estrangeiras ou, quando não há chave (views), do YAML |
| **Conceito** | Identificador (slug, imutável), rótulo, descrição, sinônimos e política de resposta. Cada entidade aponta para no máximo um conceito |
| **Ligação entre fontes** | Par de colunas equivalentes em duas fontes, com descrição e liga/desliga. Só vale com as duas colunas visíveis e presentes |

**Dados técnicos e editoriais.** A sincronização só atualiza tipo, chaves, ordem e presença. Rótulos, descrições e interruptores vêm de pessoas e nunca são sobrescritos. O que é novo na origem entra **oculto**; o que sumiu fica **ausente**, com a configuração guardada, e volta se reaparecer.

**YAML é seed, não fonte de verdade.** `task seed` carrega `catalog/*.yaml` e cria apenas o que ainda não existe. Para recriar uma fonte a partir do arquivo, descartando as edições:

```bash
task seed -- --reset
```

O arquivo de conceitos é aplicado depois das fontes: cria só os conceitos que faltam e vincula só entidades sem conceito, avisando sobre entidades que não estão no catálogo. Com `--reset`, ele recria os conceitos do arquivo e seus vínculos. Recriar uma fonte com `--reset` apaga as entidades e, com elas, os vínculos; inclua `catalog/concepts.yaml` no mesmo seed (o `task seed` já inclui) para vinculá-las de novo.

No YAML, entidades e colunas listadas ficam visíveis (e as entidades, consultáveis) por padrão. O que não é listado entra oculto na sincronização. `GET /catalog/datasources/{id}/export` devolve a configuração atual no mesmo formato, pronta para versionar.

**Defasagem do schema.** Cada sincronização guarda uma impressão digital da estrutura da origem: entidades, colunas, tipos, chaves e valores de enum. A ordem das colunas não entra, para não gerar alarme por reordenação. A API compara essa impressão com o schema atual ao iniciar, a cada `CATALOG_CHECK_INTERVAL_SECONDS` e sob demanda (`POST .../check`). A fonte fica com um destes estados:

| Estado | Significado |
|---|---|
| `up_to_date` | A origem não mudou desde a última sincronização |
| `outdated` | A origem mudou. `drift` lista o que a próxima sincronização aplicaria: entidades e colunas novas ou removidas, colunas alteradas, valores de enum novos ou removidos e relacionamentos |
| `error` | Não foi possível ler a origem (`check_error`) |
| `unknown` | Nunca verificada |

Com `auto_sync` ligado na fonte (API, YAML ou demo), uma defasagem é sincronizada na hora. É seguro: o que é novo entra oculto e o que sumiu fica ausente. O resumo vai para os logs. Fontes desativadas não são verificadas.

**Valores de enum.** A sincronização lê os valores dos tipos enum nativos (ex.: `bolsa_status`). O contexto do modelo lista os valores **atuais** da origem, com as descrições do catálogo. Cada coluna expõe `undescribed_values` (sem descrição, para revisar) e `obsolete_values` (descritos, mas que não existem mais, e que ficam fora do contexto). 
**Valores observados.** Colunas de texto sem enum têm os valores lidos dos próprios dados (`SELECT DISTINCT ... LIMIT`, somente leitura, com `QUERY_TIMEOUT_SECONDS` por coluna) na sincronização e em toda verificação, mesmo sem defasagem. Só são lidas colunas visíveis, presentes e com acesso `full`, de entidades visíveis, presentes e consultáveis. Colunas ocultas, `aggregate` ou de outros tipos nunca são lidas, e passar uma coluna para `aggregate` apaga os valores guardados. Com até `CATALOG_OBSERVED_VALUES_MAX` valores distintos (nulos não contam), a lista fica em `observed_values`; acima disso, a coluna é texto livre e o campo fica nulo. Esses valores funcionam como os de enum: o contexto do modelo lista os da origem, e valores do YAML que não existem nos dados viram `obsolete_values` e saem do contexto. Eles não entram na impressão digital, porque mudança de dados não é defasagem. Se a leitura de uma coluna falhar, ela mantém os valores anteriores.

**Valores no contexto.** Nem todo valor lido vai para o prompt. Cada coluna tem o campo editorial `list_values`: `always` (sempre lista), `never` (nunca lista) ou `auto` (padrão). Em `auto`, a coluna lista os valores quando tem enum, quando algum valor tem descrição editorial ou quando os valores observados parecem uma categoria: coluna não pesquisável, com até `CATALOG_CONTEXT_VALUES_MAX` valores (padrão 20) e valores de até 30 caracteres em média. ORCID, nomes, títulos, datas e indicadores numéricos guardados como texto ficam de fora, e os seeds os marcam como `never`. Os valores lidos continuam guardados e aparecem na demo para revisão. No prompt, o rótulo é só "Valores:"; a regra de usar os valores exatamente como estão fica uma vez nas regras da Maria, que também mandam conferir com `SELECT DISTINCT` antes de filtrar por valor exato uma coluna sem valores listados.

**Relacionamentos no contexto.** Cada relacionamento ligado aparece na linha da coluna de origem (`` - `researcher_id` (UUID): Pesquisador autor. → public.researcher.id ``), e só quando as duas entidades e as colunas das duas pontas estão visíveis.

**Exemplos few-shot.** Cada fonte pode ter exemplos de pergunta e SQL (`examples` no YAML ou na API), que entram no contexto do modelo. Antes disso, cada exemplo passa pelas mesmas regras de `query_data` (entidades, colunas e funções permitidas). Um exemplo que cita uma coluna inexistente ou oculta fica fora do contexto, e a prévia (`GET .../context`) o lista em `rejected_examples`, com o motivo.

**Fluxo para uma nova fonte:** escrever o YAML (ou criar a fonte pela API) → `task seed` → sincronizar → revisar na aba da fonte na demo, olhando a subaba "O que a Maria enxerga".

| Método | Rota | Descrição |
|---|---|---|
| GET | `/catalog/datasources` | Lista fontes com totais de entidades, visíveis e consultáveis |
| POST | `/catalog/datasources` | Cria uma fonte (`id` em slug; 409 se já existir) |
| GET · PATCH · DELETE | `/catalog/datasources/{id}` | Detalha, edita ou exclui a fonte (e todo o seu catálogo) |
| POST | `/catalog/datasources/{id}/sync` | Sincroniza com o schema da origem e devolve o resumo |
| POST | `/catalog/datasources/{id}/check` | Verifica a defasagem sem alterar o catálogo (ou sincroniza, com `auto_sync`) |
| GET | `/catalog/datasources/{id}/entities` | Lista as entidades |
| GET · PATCH | `/catalog/entities/{id}` | Detalha (com colunas) ou edita uma entidade, inclusive o conceito (`concept_id`; 422 se não existir) |
| PATCH | `/catalog/columns/{id}` | Edita uma coluna |
| GET | `/catalog/datasources/{id}/relationships` | Lista os relacionamentos |
| PATCH | `/catalog/relationships/{id}` | Liga, desliga ou descreve um relacionamento |
| GET | `/catalog/datasources/{id}/context` | Texto em Markdown que o modelo receberá sobre a fonte e os exemplos recusados |
| GET | `/catalog/datasources/{id}/export` | Configuração atual em YAML |
| GET | `/catalog/concepts` | Lista os conceitos com as entidades vinculadas |
| POST | `/catalog/concepts` | Cria um conceito (`id` em slug; 409 se já existir) |
| GET · PATCH · DELETE | `/catalog/concepts/{id}` | Detalha, edita ou exclui um conceito (as entidades ficam sem conceito) |
| GET | `/catalog/concepts/context` | Seção "Conceitos em várias fontes" que o modelo receberá |
| GET | `/catalog/concepts/export` | Conceitos, vínculos e ligações em YAML, no formato do seed |
| GET · POST | `/catalog/links` | Lista ou cria ligações entre fontes (422 se a coluna não existir ou for da mesma fonte; 409 se repetida) |
| PATCH · DELETE | `/catalog/links/{id}` | Liga, desliga, descreve ou exclui uma ligação |

Na sincronização, 422 indica a variável de conexão não definida e 502 indica origem inacessível ou URL inválida. Nos dois casos o catálogo não muda, e as mensagens de erro nunca repetem a URL.

> **Sem autenticação por enquanto:** qualquer cliente com acesso à API altera o catálogo. Não exponha estes endpoints fora do ambiente de desenvolvimento antes da autenticação.
>
> **Conexão com a origem:** em desenvolvimento, use o usuário que já existe no banco do fomento. A sessão é forçada a somente leitura (`default_transaction_read_only`). Em produção, prefira um usuário somente leitura criado pelos responsáveis por aquele banco.

---

## 🤖 Modelos de IA

- Os níveis `fast`, `medium` e `advanced` são **internos**: a aplicação decide qual usar, e hoje o chat usa `medium` (`CHAT_MODEL_TIER` em `services/chat.py`). O nível e o modelo de cada resposta ficam gravados no banco, para auditoria, mas não aparecem na API.
- Para trocar o modelo de um nível, altere a variável e reinicie. Para outro provedor, instale o pacote do LangChain correspondente e use o prefixo dele, por exemplo `LLM_ADVANCED_MODEL="anthropic:<modelo>"` com `langchain-anthropic`.
- O prompt de sistema da Maria fica em `src/observatorio_maria/llm/prompts.py`.

---

## 🛡️ Segurança e Privacidade

A Maria implementa múltiplas camadas de proteção para salvaguardar dados de cidadãos e manter a integridade operacional do agente:

1. **Quarentena Semântica de Dados Não Confiáveis:**
   - Todos os dados retornados de consultas a bancos externos são universalmente empacotados em delimitadores estruturados `<untrusted_database_data>`.
   - Delimitadores de fechamento contidos nos textos são escapados (`&lt;/untrusted_database_data&gt;`), neutralizando tentativas de fuga do bloco de quarentena.
   - O prompt de sistema define precedência estrita: o modelo é orientado a tratar os dados como meramente documentais e a ignorar qualquer tentativa de injeção de comandos (ex.: "ignore diretrizes anteriores", redefinição de papel ou chamadas falsas de ferramentas).

2. **Privacidade e LGPD:**
   - **Mascaramento leve de PII:** Padrões identificáveis de CPF e endereços de e-mail são mascarados preventivamente (`[CPF MASCARADO]`, `[E-MAIL MASCARADO]`) pelo `QueryRunner` antes de irem ao contexto do modelo e ao criar gráficos e tabelas, inclusive dentro de listas e objetos. O delta SSE, o banco da Maria, a API, a demo e o CSV recebem a versão mascarada. Os bancos de dados de origem permanecem intactos.
   - **Limites do mascaramento:** Mensagens gravadas antes dessa regra não são reescritas nem mascaradas na leitura, embora os valores delas cheguem mascarados ao modelo e em novos gráficos e tabelas. CPF sem pontuação e sem o prefixo "CPF", ou guardado como número, não é reconhecido; identificadores assim devem usar acesso `aggregate`.
   - **Colunas com acesso agregado:** Colunas sensíveis (como CEPs e identificadores) podem ser configuradas no catálogo com acesso estrito a agregações (`aggregate`), impedindo a leitura direta de valores individuais.
   - **Construtor de tabelas:** `build_dataset` só chama os endpoints públicos do simcc-back, sem credenciais. A URL vem do ambiente (`SIMCC_API_URL`), não é gravada no banco e não aparece nas mensagens de erro. A Maria não gera arquivos.
   - **Ocultação em telemetria:** Parâmetros `OPENINFERENCE_HIDE_INPUTS` e `OPENINFERENCE_HIDE_OUTPUTS` permitem omitir textos em traces de observabilidade.

3. **Limites de Recursos e Proteção contra DoS:**
   - **Dry-run com EXPLAIN:** Antes da execução no PostgreSQL, um dry-run via `EXPLAIN (FORMAT JSON)` inspeciona o custo estimado (`Total Cost`). Se ultrapassar `QUERY_MAX_ESTIMATED_COST`, a consulta é barrada preventivamente sem tocar nos dados, devolvendo mensagem orientativa para a Maria refinar os filtros.
   - **Consultas entre fontes:** sem `EXPLAIN` prévio, a proteção vem do `statement_timeout` em cada conexão com as origens, da interrupção do DuckDB em `QUERY_TIMEOUT_SECONDS` e dos limites `QUERY_FEDERATED_MEMORY_LIMIT`, `QUERY_FEDERATED_THREADS` e `QUERY_FEDERATED_MAX_CONCURRENT`. Depois de anexar as origens em `READ_ONLY`, o acesso externo é desligado e a configuração é travada.
   - **Truncamento defensivo por célula:** Textos de células longas são limitados a 2.000 caracteres, prevenindo esgotamento intencional da janela de contexto (*Context Flooding*).
   - **Limites de execução:** Teto máximo de linhas por consulta (`QUERY_MAX_ROWS`), timeout de banco (`QUERY_TIMEOUT_SECONDS`), máximo de consultas SQL por chamada (`QUERY_MAX_PER_CALL`) e orçamento de chamadas ao modelo (`MARIA_AGENT_MAX_MODEL_CALLS`).
   - **Limite de perguntas por conversa:** Depois de `CONVERSATION_MAX_QUESTIONS` perguntas (padrão 10), a conversa recusa novas mensagens com HTTP 429 e orienta a iniciar outra. `GET /conversations/{id}` informa a contagem e o limite, e a demo mostra quantas perguntas restam, com aviso na última. O limite não depende do tamanho do contexto das fontes, que com fomento e Simcc leva cada resposta a gastar de 27 a 50 mil tokens.
   - **Teto de tokens por conversa (opcional):** Com `CONVERSATION_TOKEN_CEILING` maior que zero, a conversa também é bloqueada ao atingir esse total de tokens, como trava de custo. Vem desligado por padrão; `total_tokens` continua sendo contado em toda conversa.

---

## 🗄️ Banco de dados

- Em desenvolvimento, o banco é SQLite (`observatorio.db`). Para PostgreSQL:
  ```bash
  DATABASE_URL="postgresql+psycopg://usuario:senha@localhost:5432/observatorio"
  ```
- Para aplicar as migrações:
  ```bash
  alembic upgrade head
  ```
- Depois de alterar `models.py`, gere uma nova migração:
  ```bash
  alembic revision --autogenerate -m "descrição"
  ```
- Tabelas:
  - `conversations`: `id`, `title`, `created_at` e `updated_at`;
  - `messages`: `id`, `conversation_id`, `role`, `content` (JSON com os blocos), `model_tier`, `model_name` e `created_at`. Excluir a conversa apaga as mensagens em cascata;
  - `catalog_datasources`, `catalog_entities`, `catalog_columns` e `catalog_relationships`: o catálogo de dados. Excluir uma fonte apaga o catálogo dela em cascata.

---

## 🔭 Observabilidade

A aplicação emite traces, métricas e logs com **OpenTelemetry** e envia tudo via OTLP ao **Collector**, que roteia cada sinal para a ferramenta feita para ele:

| Ferramenta | Papel | Acesso |
|---|---|---|
| **Grafana Tempo** | Todos os traces: HTTP → banco → IA, no mesmo trace | Grafana → Explore → Tempo |
| **Prometheus** | Métricas HTTP e de IA | http://localhost:9090 |
| **Loki** | Logs da aplicação, com `trace_id` | Grafana → Explore → Loki |
| **Grafana** | Visualização e correlação (do trace para os logs e de volta); dashboard **Maria · API e IA** | http://localhost:3000 |
| **Arize Phoenix** | Análise da IA: caminho de cada resposta, prompts, tokens e sessões (= conversas) | http://localhost:6006 |

Para subir e parar a stack:

```bash
docker compose -f observability/compose.yaml up -d
```

```bash
docker compose -f observability/compose.yaml down
```

### O que é emitido

- **Caminho da IA:** cada resposta, completa ou em streaming, gera um span `maria.chat` (OpenInference `CHAIN`) com a pergunta, a resposta e o `session.id` da conversa. Dentro dele ficam as chamadas ao modelo (`LLM`), com mensagens, modelo e tokens. Ferramentas futuras, como consultas a bancos, aparecerão como passos dentro desse span.
- **Métricas GenAI** (convenções semânticas do OpenTelemetry): `gen_ai.client.token.usage` (por tipo de token) e `gen_ai.client.operation.duration` (com `error.type` em falhas).
- **Métricas HTTP:** `http.server.request.duration` por rota e status.
- **Logs:** "Resposta gerada" e falhas do modelo, correlacionados ao trace. Logs de bibliotecas também são enviados.

O Phoenix recebe só os spans de IA: o Collector filtra o resto e trata `maria.chat` como raiz, para montar as sessões. O Tempo recebe o trace completo, sem alterações.

### Como investigar uma resposta

1. **Phoenix → Sessions:** abra a conversa e veja cada pergunta, a resposta e as mensagens exatas enviadas ao modelo.
2. **Grafana → dashboard "Maria · API e IA":** volume, latência, tokens e falhas. A tabela de traces abre o trace no Tempo.
3. **No trace do Tempo:** "Related logs" leva aos logs do mesmo `trace_id` no Loki.

> **LGPD:** as mensagens podem conter dados pessoais. Use `OPENINFERENCE_HIDE_INPUTS/OUTPUTS=true` para manter só a estrutura, o modelo, os tokens e a latência. A stack é local ou self-hosted, então os dados não saem da sua infraestrutura.

---

## 🎬 Demo

Acesse `/demo/` com a API rodando. A página consome os endpoints reais:

- **Chat:** digite e envie logo ao abrir (a conversa é criada automaticamente) ou clique numa sugestão: a tela vazia mostra 4 perguntas sorteadas a cada acesso, entre as 15 de `SUGGESTED_QUESTIONS` em `demo/app.js`. A resposta aparece enquanto é gerada, renderizada em Markdown, com textos, gráficos e tabelas na ordem em que chegam. Durante a geração, o botão Enviar vira Parar: a resposta é descartada, nada é gravado e a pergunta fica no campo. Em erro temporário, o banner oferece "Tentar novamente". A última resposta mostra as perguntas de continuação como botões, e clicar envia a pergunta. Cada resposta tem o botão Copiar (texto em Markdown), e os blocos têm "Baixar PNG" e "Baixar CSV". O CSV sai pronto para o Excel em pt-BR, com fórmulas neutralizadas e título, aviso de corte e origem nas últimas linhas. Também dá para renomear e excluir conversas, e o título é gerado automaticamente.
- **Contrato de blocos:** uma resposta de exemplo com `text`, `chart` (Chart.js), `table` e os cards enxutos de fallback (`researchers`, `productions`, `research_groups`, `graduate_programs`) e `dataset` (título, total, prévia curta e avisos), mais um tipo desconhecido ignorado, ao lado do JSON. O eixo Y dos gráficos mostra o rótulo e a unidade de uma série só, ou a unidade comum a todas. Blocos com `truncated` mostram um aviso com as linhas exibidas, e blocos com `origin` mostram um rodapé com fonte, descrição, data e cobertura.
- **Catálogo de dados:** cada fonte tem a própria aba, com cor e cabeçalho com o estado do schema, as entidades em uso, "Verificar agora" e "Sincronizar schema", além de um quadro com as mudanças detectadas. A lista mostra só as entidades em uso, com "Mostrar ocultas", e a busca alcança também as ocultas. Na entidade, "Usar nas respostas" liga visível e consultável; "Opções avançadas" guarda consultável, sinônimos e conceito. As colunas mostram nome, tipo, visível e descrição, e "Opções" abre acesso, pesquisável, valores no contexto e o significado de cada valor, destacando os sem descrição e os obsoletos. O que foge do padrão aparece como selo. A subaba **Fonte** concentra instruções, conexão, fonte ativa, sincronização automática e "Baixar YAML"; **Relacionamentos** e **O que a Maria enxerga** continuam por fonte. A aba **Entre fontes** reúne conceitos, ligações e a prévia da seção de conceitos. O que está desligado traz um aviso com o botão que resolve: fonte inativa, sincronização automática, entidade oculta ou só contexto, ligação sem efeito e consultas entre fontes indisponíveis.

A página usa um tema claro fixo, sem emojis. Para desligar a demo, use `DEMO_ENABLED=false`. Ela carrega Chart.js, marked e DOMPurify de CDN.

---

## 🧪 Testes e qualidade

| Comando | Descrição |
|---|---|
| `task run` | Servidor de desenvolvimento com reload |
| `task seed` | Carrega `catalog/*.yaml` no catálogo (`-- --reset` recria as fontes) |
| `task test` | Lint + testes com cobertura (gera `htmlcov/`) |
| `task lint` | Ruff (estilo e boas práticas) |
| `task format` | Corrige e formata o código |
| `task duckdb-extensions` | Instala as extensões `postgres` e `sqlite` do DuckDB, usadas nas consultas entre fontes e nos testes |
| `task eval` | Avalia a Maria com o **modelo real** contra `evals/reference.yaml` (veja abaixo) |

- **Assíncronos:** `pytest-asyncio` e `httpx.AsyncClient` com `ASGITransport`, sobre SQLite em memória recriado a cada teste.
- **Sem chamadas a LLMs reais:** o `ModelRegistry` é substituído por fakes do LangChain:
  - `GenericFakeChatModel`;
  - `UsageReportingFakeChatModel`, que informa o uso de tokens no stream, como a OpenAI;
  - `FailingChatModel`, que simula a falha do provedor.

  Um callback de gravação confere as mensagens enviadas ao modelo.
- **Catálogo contra um banco real:** os testes sincronizam com um SQLite de origem em arquivo temporário (tabelas, view e chaves estrangeiras), inclusive tabelas e colunas que somem e voltam. Os testes de defasagem alteram essa origem e conferem que o diff bate com o relatório da sincronização seguinte. Os enums, que o SQLite não tem, são testados com snapshots montados à mão.
- **Telemetria em memória:** a suíte roda com `OTEL_SDK_DISABLED=true`, e os testes de observabilidade usam `InMemorySpanExporter`, `InMemoryMetricReader` e `InMemoryLogRecordExporter`.

### Avaliação com modelo real (`task eval`)

Os testes nunca chamam LLMs, então não medem se o modelo escolhe a fonte, a tabela e o filtro certos. O `task eval` mede isso: envia as perguntas de `evals/reference.yaml` à Maria, pelo mesmo `ChatService` da API, com os modelos e as fontes do `.env`, e confere cada resposta. Serve de linha de base antes e depois de mudanças no contexto enviado ao modelo.

```bash
poetry run task eval                                   # todas as perguntas, uma vez
poetry run task eval -- --tag entre-fontes --repeat 3  # um subconjunto, três vezes
poetry run task eval -- --question artigos-por-ano     # uma pergunta (repetível)
poetry run task eval -- --check-expected               # confere as respostas esperadas, sem modelo
```

Cada pergunta do arquivo tem `id`, `question`, `tags`, critérios (`checks`) e consultas de conferência (`verify`):

| Critério | Passa quando |
|---|---|
| `numbers` | todos os `values` aparecem no texto, nas tabelas ou nos gráficos da resposta (aceita "3.653" e "1.234,5") |
| `list` | a fração `min_ratio` (padrão 1) dos `items` aparece na resposta, sem diferença de maiúsculas, acentos e espaços |
| `sources` | as consultas sem erro incluem todas as fontes `required` e nenhuma `forbidden` |
| `judge` | o modelo do nível `advanced` julga que a resposta atende ao `criterion` (só para critérios textuais) |

- **Resultado:** a pergunta acerta só se todos os critérios passam. Falha do modelo conta como erro e não interrompe as demais. O terminal mostra acertos por pergunta, tokens, chamadas ao modelo, consultas e fontes; o JSON completo (modelos, respostas e SQL) vai para `evals/results/`, fora do git.
- **Banco da Maria intacto:** a avaliação roda numa cópia temporária do SQLite de `DATABASE_URL`, com o catálogo como está; nenhuma conversa de avaliação fica no banco nem na demo.
- **Entre fontes:** uma etapa com `source: federated` é uma consulta entre fontes, e a cobertura devolvida (`keys` e `found`) também conta como número esperado.
- **Conferência:** `--check-expected` executa as etapas `verify` pelo validador e pela conexão somente leitura do agente, sem modelo, e aponta as respostas esperadas que não batem mais com os dados (código de saída 1). O arquivo nunca é reescrito. Numa etapa, `{previous}` vira a lista de valores da primeira coluna da etapa anterior e `{previous_count}`, o número de linhas dela; a última etapa é comparada pela coluna `column` (ou por todas, nos números).
- **Tags:** cada pergunta tem a tag da categoria; `exemplo` marca as que repetem um exemplo few-shot do catálogo, e `issue-2` as de conceitos repetidos entre fontes, que falham até a política da issue #2 existir.
- **Custo:** cada pergunta gasta de 30 a 50 mil tokens com as duas fontes, mais o juiz. Não roda no `task test` nem na CI.

---

## 📐 Desenvolvimento com OpenSpec

Toda mudança segue o fluxo do [OpenSpec](https://github.com/Fission-AI/OpenSpec):

1. **Propor:** `/opsx:propose` cria `openspec/changes/<nome>/` com `proposal.md`, specs delta, `design.md` e `tasks.md`.
2. **Aplicar:** `/opsx:apply` implementa as tarefas, com testes em cada grupo.
3. **Arquivar:** `/opsx:archive` sincroniza as specs principais e move a mudança para `openspec/changes/archive/`.

Especificações atuais do sistema, em `openspec/specs/`:

| Capacidade | Cobre |
|---|---|
| `conversation-management` | Ciclo de vida das conversas |
| `conversation-messaging` | Envio (completo e streaming), contexto, falhas, título e histórico |
| `llm-model-tiers` | Níveis internos de modelo e configuração |
| `data-catalog` | Catálogo de fontes de dados, sincronização, defasagem do schema, valores de enum, seed/exportação YAML e prévia do contexto |
| `demo-page` | Página de demonstração |
| `observability` | Traces, métricas, logs e stack |

---

## 📌 Restrições conhecidas

- **Python < 3.15:** o `openinference-instrumentation-langchain` ainda não declara suporte a versões mais novas.
- **SQLAlchemy < 2.1:** a instrumentação oficial do OpenTelemetry para SQLAlchemy ainda não suporta a 2.1.
- **Grafana 13.2:** abrir os logs em tela dividida estreita pode disparar um erro visual do próprio Grafana (React #185). A consulta funciona normalmente.
