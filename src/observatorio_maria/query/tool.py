"""Ferramentas LangChain para consulta e apresentação de dados."""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from numbers import Number
from typing import Any
from unicodedata import normalize

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from observatorio_maria.catalog.introspection import (
    ConnectionNotConfiguredError,
    SourceUnavailableError,
    create_readonly_engine,
    resolve_connection_url,
)
from observatorio_maria.catalog.links import load_links
from observatorio_maria.catalog.sync import load_entities
from observatorio_maria.models import CatalogDataSource
from observatorio_maria.query.cards import (
    GRADUATE_PROGRAM_ID_COLUMNS,
    PRODUCTION_ID_COLUMNS,
    RESEARCH_GROUP_ID_COLUMNS,
    RESEARCHER_ID_COLUMNS,
    hydrate_graduate_programs,
    hydrate_productions,
    hydrate_research_groups,
    hydrate_researchers,
)
from observatorio_maria.query.datasets import (
    DatasetClient,
    DatasetServiceError,
    DatasetSpecRejectedError,
    check_spec,
    rejection_text,
)
from observatorio_maria.query.errors import QueryValidationError
from observatorio_maria.query.execution import (
    QueryResult,
    ResultStore,
    execute_readonly_query,
    sanitize_purpose,
)
from observatorio_maria.query.federated_validator import (
    FederatedSchema,
    build_federated_schema,
    cited_sources,
    validate_federated_query,
)
from observatorio_maria.query.federation import (
    FederationLimits,
    execute_federated_query,
)
from observatorio_maria.query.ranking import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    RANKING_CRITERION,
    RANKING_FIELDS,
    SOURCE_TYPES,
    RankingFilters,
    RankingOutcome,
    rank_researchers,
    ranking_statement,
)
from observatorio_maria.query.sanitization import (
    format_untrusted_data_xml,
    mask_pii,
    mask_value,
    sanitize_untrusted_text,
)
from observatorio_maria.query.validator import (
    QuerySchema,
    build_query_schema,
    source_dialect,
    validate_query,
)
from observatorio_maria.schemas import (
    EvidenceItem,
    ResearcherEvidence,
    is_year_column,
)


@dataclass(frozen=True)
class QueryObservation:
    """Consulta feita pelo agente, para quem observa a resposta de fora."""

    source: str
    sql: str
    row_count: int
    error: str | None = None
    # Fontes consultadas; só numa consulta entre fontes há mais de uma.
    sources: tuple[str, ...] = ()


QueryObserver = Callable[[QueryObservation], None]

MAX_CHART_GROUPS = 5
MAX_CHART_SLICES = 5
CHART_TYPES = {'bar', 'line', 'area', 'pie', 'donut', 'scatter'}
GROUPABLE_CHART_TYPES = {'bar', 'line', 'area'}
SLICE_CHART_TYPES = {'pie', 'donut'}
SERIES_KEY_MAX_LENGTH = 40
NO_GROUP_LABEL = 'Não informado'

EMPTY_RESULT_HINT = (
    'A consulta não trouxe dados (nenhuma linha ou só valores nulos). Se ela '
    'filtra colunas de texto, confira os valores existentes (por exemplo, '
    'SELECT DISTINCT coluna FROM entidade) antes de concluir que não há '
    'dados, e refaça a consulta com os valores exatos.'
)


def is_empty_result(rows: list) -> bool:
    """Zero linhas ou uma única linha só com nulos (ex.: SUM sem linhas)."""
    if not rows:
        return True
    return len(rows) == 1 and all(value is None for value in rows[0])


class QueryDataInput(BaseModel):
    source: str = Field(
        description='Identificador da fonte no catálogo (ex.: "fomento").'
    )
    sql: str = Field(
        description='Instrução SELECT SQL a ser executada na fonte.'
    )
    purpose: str = Field(
        default='',
        description='Descrição curta do que está sendo consultado, para '
        'quem lê, sem nomes de tabelas ou colunas '
        '(ex.: "Buscando projetos sobre dengue").',
    )


class QueryAcrossSourcesInput(BaseModel):
    sql: str = Field(
        description=(
            'SELECT com tabelas no formato fonte.schema.tabela, juntando as '
            'fontes pelas ligações do catálogo.'
        )
    )
    purpose: str = Field(
        description=(
            'Descrição curta, em português, do que está sendo buscado, para '
            'quem lê, sem nomes de tabelas ou colunas.'
        )
    )


def build_origin(
    sources: list[str],
    purpose: str,
    coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Origem gravada nos blocos, sem SQL nem identificadores internos."""
    description = sanitize_purpose(purpose, ' e '.join(sources))
    return {
        'sources': sources,
        'description': sanitize_untrusted_text(description),
        'queried_at': datetime.now(UTC).isoformat(),
        'coverage': (
            {'keys': coverage['keys'], 'found': coverage['found']}
            if coverage and coverage.get('available')
            else None
        ),
    }


def axis_type(column_type: str | None) -> str:
    """Tipo aceito no eixo de um gráfico: texto é categoria."""
    return column_type if column_type in {'number', 'date'} else 'category'


def table_column_type(column_type: str | None) -> str:
    """Tipo aceito numa coluna de tabela: categoria é texto."""
    return column_type if column_type in {'number', 'date'} else 'string'


def column_label(key: str, labels: dict[str, str] | None) -> str:
    """Rótulo informado pelo modelo ou, sem ele, a chave legível."""
    if labels and labels.get(key):
        return labels[key]
    text = key.replace('_', ' ').strip()
    return text[:1].upper() + text[1:]


def series_key(value: str, taken: set[str]) -> str:
    """Chave ASCII de uma série, sem repetir as já usadas."""
    plain = normalize('NFKD', value).encode('ascii', 'ignore').decode()
    slug = re.sub(r'[^a-z0-9]+', '_', plain.lower()).strip('_')
    base = slug[:SERIES_KEY_MAX_LENGTH].rstrip('_') or 'serie'
    key = base
    suffix = 1
    while key in taken:
        suffix += 1
        key = f'{base}_{suffix}'
    taken.add(key)
    return key


def plain_chart_rows(
    result: QueryResult, chart_type: str, x: str, series: list[str]
) -> list[dict[str, Any]]:
    """Registros de um gráfico sem grupo; `x` só repete em dispersão."""
    x_index = result.columns.index(x)
    axis_values = [repr(row[x_index]) for row in result.rows]
    if chart_type != 'scatter' and len(set(axis_values)) < len(axis_values):
        raise ValueError(
            f"A coluna '{x}' repete valores no resultado. Informe em group_by "
            'a coluna que separa as séries ou agregue a consulta para ter '
            'uma linha por valor de x.'
        )
    return [
        {
            col_name: val
            for col_name, val in zip(result.columns, row, strict=False)
            if col_name == x or col_name in series
        }
        for row in result.rows
    ]


def check_group_request(
    result: QueryResult,
    chart_type: str,
    x: str,
    series: list[str],
    group_by: str,
) -> None:
    """Recusa pedidos com `group_by` que não formam séries por categoria."""
    if group_by not in result.columns:
        raise ValueError(f"Coluna '{group_by}' não encontrada no resultado.")
    if chart_type not in GROUPABLE_CHART_TYPES:
        raise ValueError(f"group_by não se aplica a gráficos '{chart_type}'.")
    if group_by == x or group_by in series:
        raise ValueError(
            'group_by precisa ser uma coluna diferente de x e das séries.'
        )
    if len(series) != 1:
        raise ValueError('Com group_by, informe uma só coluna em series.')


def group_chart_rows(
    result: QueryResult, x: str, value: str, group_by: str
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Passa de uma linha por `x` e grupo a uma linha por `x`.

    Devolve as séries (chave → rótulo) e os registros. Combinação sem linha
    fica nula: zero só seria correto em contagens.
    """
    x_index = result.columns.index(x)
    value_index = result.columns.index(value)
    group_index = result.columns.index(group_by)

    keys: dict[str, str] = {}
    taken = {x}
    labels: dict[str, str] = {}
    records: dict[str, dict[str, Any]] = {}
    for row in result.rows:
        group = row[group_index]
        label = NO_GROUP_LABEL if group is None else mask_pii(str(group))
        key = keys.get(repr(group))
        if key is None:
            key = series_key(label, taken)
            keys[repr(group)] = key
            labels[key] = label
        record = records.setdefault(repr(row[x_index]), {x: row[x_index]})
        if key in record:
            raise ValueError(
                f"A coluna '{x}' repete um valor no mesmo grupo: agregue a "
                'consulta antes de pedir o gráfico.'
            )
        record[key] = row[value_index]

    if len(labels) > MAX_CHART_GROUPS:
        raise ValueError(
            f"A coluna '{group_by}' tem {len(labels)} valores e o limite é "
            f'{MAX_CHART_GROUPS}. Refaça a consulta mantendo os maiores e, se '
            'a medida puder ser somada, reúna os demais em "Outros".'
        )
    data = [
        {x: record[x], **{key: record.get(key) for key in labels}}
        for record in records.values()
    ]
    if axis_type(result.column_types.get(x)) != 'category':
        data.sort(key=lambda record: (record[x] is None, record[x]))
    return labels, data


def check_stacking(
    chart_type: str,
    series: list[str],
    data: list[dict[str, Any]],
    stacking: str,
) -> None:
    """Recusa empilhamentos que não formam partes de uma barra."""
    if stacking not in {'absolute', 'percent'}:
        raise ValueError(f"Empilhamento '{stacking}' não existe.")
    if chart_type != 'bar':
        raise ValueError('stacking só se aplica a gráficos bar.')
    if len(series) < 2:  # noqa: PLR2004
        raise ValueError('stacking exige ao menos duas séries.')
    if stacking == 'percent' and any(
        isinstance(row[key], Number) and row[key] < 0
        for row in data
        for key in series
    ):
        raise ValueError(
            'stacking percent não aceita valores negativos: use barras '
            'sem empilhamento.'
        )


def check_chart_format(
    chart_type: str,
    series: list[str],
    data: list[dict[str, Any]],
    orientation: str,
    stacking: str | None,
) -> None:
    """Recusa combinações de tipo, orientação e empilhamento inválidas."""
    if chart_type not in CHART_TYPES:
        raise ValueError(f"Tipo de gráfico '{chart_type}' não existe.")
    if orientation not in {'vertical', 'horizontal'}:
        raise ValueError(f"Orientação '{orientation}' não existe.")
    if orientation == 'horizontal' and chart_type != 'bar':
        raise ValueError('A orientação horizontal só se aplica a bar.')
    if stacking:
        check_stacking(chart_type, series, data, stacking)
    if chart_type == 'donut' and len(series) != 1:
        raise ValueError('Um gráfico donut aceita uma só série.')
    if chart_type in SLICE_CHART_TYPES and len(data) > MAX_CHART_SLICES:
        raise ValueError(
            f"Um gráfico '{chart_type}' aceita até {MAX_CHART_SLICES} fatias, "
            f'e o resultado tem {len(data)}. Use barras ou refaça a consulta '
            'mantendo as maiores e, se a medida puder ser somada, reúna as '
            'demais em "Outros".'
        )


class ShowChartInput(BaseModel):
    result_id: str = Field(
        description='Identificador do resultado da consulta (ex.: "r1").'
    )
    chart_type: str = Field(
        description=(
            'Tipo: "bar", "line", "area", "pie", "donut" ou "scatter". '
            f'"pie" e "donut" aceitam até {MAX_CHART_SLICES} fatias.'
        )
    )
    title: str = Field(description='Título do gráfico.')
    x: str = Field(description='Nome da coluna para o eixo X.')
    series: list[str] = Field(
        description='Lista de nomes de colunas numéricas para as séries.'
    )
    group_by: str | None = Field(
        default=None,
        description=(
            'Coluna de categoria que separa as séries, quando o resultado '
            'tem várias linhas por valor de x (ex.: "modalidade" em ano, '
            'modalidade, total). Exige uma só coluna em series. Até '
            f'{MAX_CHART_GROUPS} valores; não vale para pie, donut e scatter.'
        ),
    )
    orientation: str = Field(
        default='vertical',
        description=(
            '"horizontal" põe as categorias no eixo vertical, para rankings '
            'com muitas categorias ou rótulos longos. Só vale para bar.'
        ),
    )
    stacking: str | None = Field(
        default=None,
        description=(
            '"absolute" empilha as séries, e "percent" mostra cada barra '
            'como 100%. Só vale para bar com ao menos duas séries, informadas '
            'em series ou geradas por group_by, e quando as partes não se '
            'sobrepõem.'
        ),
    )
    labels: dict[str, str] | None = Field(
        default=None,
        description=(
            'Rótulos legíveis em português, de coluna para rótulo '
            '(ex.: {"ano_inicio": "Ano de início"}).'
        ),
    )
    units: dict[str, str] | None = Field(
        default=None,
        description=(
            'Unidade de cada série, de coluna para unidade '
            '(ex.: {"orcamento": "R$"}).'
        ),
    )


class ShowTableInput(BaseModel):
    result_id: str = Field(
        description='Identificador do resultado da consulta (ex.: "r1").'
    )
    title: str | None = Field(
        default=None, description='Título opcional da tabela.'
    )
    columns: list[str] = Field(
        description='Lista de nomes de colunas a exibir na tabela.'
    )
    labels: dict[str, str] | None = Field(
        default=None,
        description=(
            'Rótulos legíveis em português, de coluna para rótulo '
            '(ex.: {"nome": "Instituição"}).'
        ),
    )


class ShowResearchersInput(BaseModel):
    result_id: str = Field(
        description='Identificador do resultado da consulta (ex.: "r1").'
    )
    title: str | None = Field(
        default=None, description='Título opcional do bloco de pesquisadores.'
    )
    id_column: str | None = Field(
        default=None,
        description=(
            'Nome da coluna com o id ou lattes_id do pesquisador. Se omitido, '
            'deduz automaticamente do resultado.'
        ),
    )


class BuildDatasetInput(BaseModel):
    title: str = Field(
        description='Título curto da tabela, em português '
        '(ex.: "Pesquisadores por programa").'
    )
    spec: dict[str, Any] = Field(
        description=(
            'Especificação da tabela: grain (o que é cada linha), kind '
            '(só em production), columns (chaves do catálogo), filters, '
            'window ({year_start, year_end}) e sort ({key, order}). Use só '
            'chaves e valores do catálogo de tabelas.'
        )
    )


class SearchResearchersInput(BaseModel):
    term: str = Field(
        description=(
            'Tema buscado, em português, como o usuário escreveu (ex.: '
            '"dengue", "inteligência artificial"). Aceita "frase exata", '
            'OR entre alternativas (ex.: "dengue OR arbovirose") e -termo '
            'para excluir.'
        )
    )
    purpose: str = Field(
        default='',
        description=(
            'Descrição curta do que está sendo buscado, para quem lê '
            '(ex.: "Buscando especialistas em dengue").'
        ),
    )
    title: str | None = Field(
        default=None, description='Título opcional do bloco de pesquisadores.'
    )
    year_start: int | None = Field(
        default=None,
        description='Ano inicial das produções que contam, quando pedido.',
    )
    year_end: int | None = Field(
        default=None,
        description='Ano final das produções que contam, quando pedido.',
    )
    source_types: list[str] | None = Field(
        default=None,
        description=(
            'Tipos de produção que contam, só quando o usuário restringir: '
            + ', '.join(
                f'{key} ({label})' for key, label in SOURCE_TYPES.items()
            )
            + '. Com tipos informados, o resumo do currículo não conta.'
        ),
    )
    institution: str | None = Field(
        default=None,
        description=(
            'Sigla ou nome da instituição, quando pedida (ex.: "UFBA").'
        ),
    )
    limit: int = Field(
        default=DEFAULT_LIMIT,
        description=f'Quantos pesquisadores mostrar (até {MAX_LIMIT}).',
    )


class ShowProductionsInput(BaseModel):
    result_id: str = Field(
        description='Identificador do resultado da consulta (ex.: "r1").'
    )
    title: str | None = Field(
        default=None, description='Título opcional do bloco de produções.'
    )
    id_column: str | None = Field(
        default=None,
        description=(
            'Nome da coluna com o id ou canonical_id da produção. Se '
            'omitido, deduz automaticamente do resultado.'
        ),
    )


class ShowResearchGroupsInput(BaseModel):
    result_id: str = Field(
        description='Identificador do resultado da consulta (ex.: "r1").'
    )
    title: str | None = Field(
        default=None,
        description='Título opcional do bloco de grupos de pesquisa.',
    )
    id_column: str | None = Field(
        default=None,
        description=(
            'Nome da coluna com o id ou dgp_id do grupo de pesquisa. Se '
            'omitido, deduz automaticamente do resultado.'
        ),
    )


class ShowGraduateProgramsInput(BaseModel):
    result_id: str = Field(
        description='Identificador do resultado da consulta (ex.: "r1").'
    )
    title: str | None = Field(
        default=None,
        description='Título opcional do bloco de programas de pós-graduação.',
    )
    id_column: str | None = Field(
        default=None,
        description=(
            'Nome da coluna com o graduate_program_id, id ou code do '
            'programa. Se omitido, deduz automaticamente do resultado.'
        ),
    )


ActivityCallback = Callable[[str, str, str], Awaitable[None]]
Ranker = Callable[..., Awaitable[RankingOutcome]]

RANKING_SOURCE = 'simcc'
RANKING_COLUMNS = ['id', 'nome', 'producoes_sobre_o_tema', 'evidencias']
NO_RANKING_HINT = (
    'Nenhum pesquisador casa com o termo. Tente sinônimos com OR, um termo '
    'mais geral ou sem os filtros, antes de dizer que não há pesquisadores.'
)


def ranking_filters(  # noqa: PLR0913, PLR0917
    term: str,
    year_start: int | None,
    year_end: int | None,
    source_types: list[str] | None,
    institution: str | None,
) -> RankingFilters:
    """Valida termo e filtros da busca de pesquisadores."""
    clean = (term or '').strip()
    if not clean:
        raise QueryValidationError(
            'Informe o termo da busca de pesquisadores (ex.: "dengue").'
        )
    types = tuple(dict.fromkeys(t.strip().upper() for t in source_types or []))
    unknown = [t for t in types if t not in SOURCE_TYPES]
    if unknown:
        raise QueryValidationError(
            f'Tipos de produção desconhecidos: {", ".join(unknown)}. '
            f'Use: {", ".join(SOURCE_TYPES)}.'
        )
    if (
        year_start is not None
        and year_end is not None
        and year_start > year_end
    ):
        raise QueryValidationError(
            'O ano inicial não pode ser maior que o ano final.'
        )
    return RankingFilters(
        term=clean,
        year_start=year_start,
        year_end=year_end,
        source_types=types,
        institution=(institution or '').strip() or None,
    )


def researcher_evidence(evidence) -> ResearcherEvidence:
    """Evidências de um pesquisador, com títulos como dados não confiáveis."""
    return ResearcherEvidence(
        total=evidence.total,
        by_type=dict(evidence.by_type),
        items=[
            EvidenceItem(
                type=item['type'],
                title=(
                    sanitize_untrusted_text(item['title'])
                    if item.get('title')
                    else None
                ),
                year=item.get('year'),
            )
            for item in evidence.items
        ],
    )


def _resolve_target_column(
    columns: list[str],
    requested: str | None,
    candidates: tuple[str, ...],
    entity_name: str,
) -> tuple[str | None, str | None]:
    if requested:
        if requested not in columns:
            return None, f"Coluna '{requested}' não encontrada no resultado."
        return requested, None
    for c in columns:
        if c.lower() in candidates:
            return c, None
    return (
        None,
        f'Nenhuma coluna de identificador de {entity_name} '
        f'encontrada em {columns}.',
    )


def _extract_column_ids(
    result: QueryResult, col_name: str
) -> tuple[list[str], str | None]:
    col_idx = result.columns.index(col_name)
    raw_ids = [
        str(row[col_idx]) for row in result.rows if row[col_idx] is not None
    ]
    if not raw_ids:
        return [], 'A consulta não retornou identificadores.'
    return raw_ids, None


def _prepare_card_hydration(
    result_store: ResultStore,
    result_id: str,
    id_column: str | None,
    candidates: tuple[str, ...],
    entity_name: str,
) -> tuple[QueryResult | None, list[str] | None, str | None]:
    result = result_store.get(result_id)
    if not result:
        return None, None, f"Resultado '{result_id}' não encontrado."
    target_col, err = _resolve_target_column(
        result.columns, id_column, candidates, entity_name
    )
    if err or not target_col:
        return None, None, err or 'Coluna não encontrada.'
    raw_ids, err_ids = _extract_column_ids(result, target_col)
    if err_ids or not raw_ids:
        return (
            None,
            None,
            err_ids or 'A consulta não retornou identificadores.',
        )
    return result, raw_ids, None


DATASET_SOURCE = 'simcc_datasets'
DATASET_BLOCK_ROWS = 10


def dataset_block(
    title: str, spec: dict[str, Any], preview: dict[str, Any]
) -> dict[str, Any]:
    """Bloco `dataset` a partir da prévia do simcc-back."""
    columns = [
        {
            'key': column.get('key', ''),
            'label': column.get('label') or column.get('key', ''),
            'type': column.get('type') or 'string',
        }
        for column in preview.get('columns') or []
    ]
    rows = [
        {column['key']: row.get(column['key']) for column in columns}
        for row in (preview.get('rows') or [])[:DATASET_BLOCK_ROWS]
    ]
    return {
        'type': 'dataset',
        'title': (title or '').strip()[:120] or 'Tabela',
        'source': 'simcc',
        'spec': preview.get('spec') or spec,
        'columns': columns,
        'rows': rows,
        'total_rows': int(preview.get('total_rows') or 0),
        'notices': [str(n) for n in preview.get('notices') or []],
    }


class QueryRunner:
    """Orquestrador das ferramentas durante a geração de uma resposta."""

    def __init__(  # noqa: PLR0913
        self,
        session: AsyncSession,
        result_store: ResultStore,
        *,
        max_rows: int = 100,
        timeout_seconds: float = 15.0,
        max_cost: float = 0.0,
        max_per_call: int = 4,
        on_activity: ActivityCallback | None = None,
        calls_left: int = 0,
        engine_factory: Callable[[str], AsyncEngine] | None = None,
        query_observer: QueryObserver | None = None,
        federation_limits: FederationLimits | None = None,
        ranker: Ranker | None = None,
        datasets: DatasetClient | None = None,
    ):
        self.session = session
        self.result_store = result_store
        self.max_rows = max_rows
        self.timeout_seconds = timeout_seconds
        self.max_cost = max_cost
        self.max_per_call = max_per_call
        self.on_activity = on_activity
        self.calls_left = calls_left
        self.engine_factory = engine_factory or create_readonly_engine
        self.query_observer = query_observer
        self.federation_limits = federation_limits or FederationLimits(
            max_rows=max_rows, timeout_seconds=timeout_seconds
        )
        self.ranker = ranker or rank_researchers
        self.datasets = datasets

        self.queries_in_current_call: int = 0
        self.total_queries: int = 0
        self._schemas: dict[str, QuerySchema] = {}
        self._datasources: dict[str, CatalogDataSource] = {}
        self._engines: dict[str, AsyncEngine] = {}
        self.pending_blocks: list[dict[str, Any]] = []

    def reset_call_budget(self, calls_left: int) -> None:
        """Reinicia o contador de consultas da chamada atual."""
        self.queries_in_current_call = 0
        self.calls_left = calls_left

    async def _get_datasource(
        self, source_id: str
    ) -> CatalogDataSource | None:
        if source_id not in self._datasources:
            ds = await self.session.get(CatalogDataSource, source_id)
            if ds:
                self._datasources[source_id] = ds
        return self._datasources.get(source_id)

    async def _get_query_schema(
        self, datasource: CatalogDataSource
    ) -> QuerySchema:
        if datasource.id not in self._schemas:
            entities = await load_entities(self.session, datasource.id)
            schema = build_query_schema(
                datasource, entities, dialect=source_dialect(datasource)
            )
            self._schemas[datasource.id] = schema
        return self._schemas[datasource.id]

    async def _get_engine(self, datasource: CatalogDataSource) -> AsyncEngine:
        if datasource.id not in self._engines:
            url = resolve_connection_url(datasource.connection_env)
            self._engines[datasource.id] = self.engine_factory(url)
        return self._engines[datasource.id]

    async def _emit_activity(
        self, datasource: CatalogDataSource, purpose: str
    ) -> None:
        if self.on_activity:
            clean = sanitize_purpose(purpose, datasource.name)
            await self.on_activity(datasource.id, datasource.name, clean)

    async def query_data(
        self, source: str, sql: str, purpose: str = ''
    ) -> dict[str, Any]:
        """Executa a ferramenta query_data e avisa o observador, se houver."""
        response = await self._run_query_data(source, sql, purpose)
        if self.query_observer:
            result = self.result_store.get(response.get('result_id', ''))
            self.query_observer(
                QueryObservation(
                    source=source,
                    sql=result.sql if result else sql,
                    row_count=len(response.get('rows', [])),
                    error=response.get('error'),
                )
            )
        return response

    async def _run_query_data(  # noqa: PLR0911
        self, source: str, sql: str, purpose: str
    ) -> dict[str, Any]:
        self.queries_in_current_call += 1
        self.total_queries += 1

        if self.queries_in_current_call > self.max_per_call:
            return {
                'error': (
                    'Limite de consultas por chamada excedido '
                    f'(máximo {self.max_per_call}).'
                ),
                'calls_left': self.calls_left,
            }

        datasource = await self._get_datasource(source)
        if not datasource or not datasource.enabled:
            return {
                'error': f"Fonte '{source}' não encontrada ou desativada.",
                'calls_left': self.calls_left,
            }

        await self._emit_activity(datasource, purpose)

        try:
            schema = await self._get_query_schema(datasource)
            validated_sql = validate_query(sql, schema, max_rows=self.max_rows)
            engine = await self._get_engine(datasource)
            cols, rows, trunc, col_types = await execute_readonly_query(
                engine,
                validated_sql,
                max_rows=self.max_rows,
                timeout_seconds=self.timeout_seconds,
                max_cost=self.max_cost,
            )
            result = self.result_store.add(
                datasource.id,
                validated_sql,
                cols,
                rows,
                truncated=trunc,
                column_types=col_types,
                origin=build_origin(
                    [datasource.name or datasource.id], purpose
                ),
            )
            sanitized_rows = [
                [sanitize_untrusted_text(val) for val in row] for row in rows
            ]
            untrusted_xml = format_untrusted_data_xml(
                datasource.name or datasource.id,
                result.result_id,
                result.columns,
                sanitized_rows,
                truncated=result.truncated,
            )
            response = {
                'result_id': result.result_id,
                'columns': result.columns,
                'rows': sanitized_rows,
                'untrusted_data': untrusted_xml,
                'truncated': result.truncated,
                'calls_left': self.calls_left,
            }
            if is_empty_result(rows):
                response['hint'] = EMPTY_RESULT_HINT
            return response
        except QueryValidationError as exc:
            return {
                'error': exc.message,
                'calls_left': self.calls_left,
            }
        except ConnectionNotConfiguredError:
            return {
                'error': f"A fonte '{source}' não possui conexão configurada.",
                'calls_left': self.calls_left,
            }
        except SourceUnavailableError:
            return {
                'error': f"A fonte '{source}' está indisponível.",
                'calls_left': self.calls_left,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                'error': f'Erro ao consultar os dados: {exc}',
                'calls_left': self.calls_left,
            }

    async def _federated_schema(self) -> FederatedSchema:
        datasources = await self.session.scalars(
            select(CatalogDataSource).where(
                CatalogDataSource.enabled.is_(True)
            )
        )
        sources = [
            (datasource, await load_entities(self.session, datasource.id))
            for datasource in datasources
        ]
        return build_federated_schema(sources, await load_links(self.session))

    async def query_across_sources(
        self, sql: str, purpose: str = ''
    ) -> dict[str, Any]:
        """Executa a ferramenta query_across_sources."""
        response, sources, final_sql = await self._run_across_sources(
            sql, purpose
        )
        if self.query_observer:
            self.query_observer(
                QueryObservation(
                    source='+'.join(sources),
                    sql=final_sql,
                    row_count=len(response.get('rows', [])),
                    error=response.get('error'),
                    sources=sources,
                )
            )
        return response

    async def _run_across_sources(  # noqa: PLR0911
        self, sql: str, purpose: str
    ) -> tuple[dict[str, Any], tuple[str, ...], str]:
        self.queries_in_current_call += 1
        self.total_queries += 1
        cited = tuple(cited_sources(sql))

        def refused(message: str):
            return (
                {'error': message, 'calls_left': self.calls_left},
                cited,
                sql,
            )

        if self.queries_in_current_call > self.max_per_call:
            return refused(
                'Limite de consultas por chamada excedido '
                f'(máximo {self.max_per_call}).'
            )
        try:
            schema = await self._federated_schema()
            query = validate_federated_query(
                sql, schema, max_rows=self.max_rows
            )
            datasources = {
                source: await self._get_datasource(source)
                for source in query.sources
            }
            names = ' e '.join(ds.name for ds in datasources.values())
            if self.on_activity:
                await self.on_activity(
                    '+'.join(query.sources),
                    names,
                    sanitize_purpose(purpose, names),
                )
            urls = {
                source: resolve_connection_url(ds.connection_env)
                for source, ds in datasources.items()
            }
            executed = await execute_federated_query(
                query, urls, self.federation_limits
            )
        except QueryValidationError as exc:
            return refused(exc.message)
        except ConnectionNotConfiguredError:
            return refused('Uma das fontes não possui conexão configurada.')
        except SourceUnavailableError as exc:
            return refused(f"A fonte '{exc}' está indisponível.")

        result = self.result_store.add(
            '+'.join(query.sources),
            query.sql,
            executed.columns,
            executed.rows,
            truncated=executed.truncated,
            column_types=executed.column_types,
            origin=build_origin(
                [ds.name for ds in datasources.values()],
                purpose,
                executed.coverage,
            ),
        )
        rows = [
            [sanitize_untrusted_text(val) for val in row]
            for row in executed.rows
        ]
        response = {
            'result_id': result.result_id,
            'columns': result.columns,
            'rows': rows,
            'untrusted_data': format_untrusted_data_xml(
                names,
                result.result_id,
                result.columns,
                rows,
                truncated=result.truncated,
            ),
            'truncated': result.truncated,
            'coverage': executed.coverage,
            'calls_left': self.calls_left,
        }
        if is_empty_result(executed.rows):
            response['hint'] = EMPTY_RESULT_HINT
        return response, query.sources, query.sql

    def show_chart(  # noqa: PLR0913, PLR0917
        self,
        result_id: str,
        chart_type: str,
        title: str,
        x: str,
        series: list[str],
        labels: dict[str, str] | None = None,
        units: dict[str, str] | None = None,
        group_by: str | None = None,
        orientation: str | None = None,
        stacking: str | None = None,
    ) -> dict[str, Any]:
        """Registra pedido de gráfico a ser montado pelo servidor."""
        result = self.result_store.get(result_id)
        if not result:
            return {'error': f"Resultado '{result_id}' não encontrado."}

        cols_set = set(result.columns)
        if x not in cols_set:
            return {'error': f"Coluna '{x}' não encontrada no resultado."}

        for s in series:
            if s not in cols_set:
                return {'error': f"Coluna '{s}' não encontrada no resultado."}

        try:
            if group_by:
                check_group_request(result, chart_type, x, series, group_by)
                groups, data = group_chart_rows(result, x, series[0], group_by)
                group = {
                    'key': group_by,
                    'label': column_label(group_by, labels),
                }
                chart_series = [
                    {
                        'key': key,
                        'label': (labels or {}).get(key) or label,
                        'unit': (units or {}).get(series[0]) or None,
                    }
                    for key, label in groups.items()
                ]
            else:
                data = plain_chart_rows(result, chart_type, x, series)
                group = None
                chart_series = [
                    {
                        'key': s,
                        'label': column_label(s, labels),
                        'unit': (units or {}).get(s) or None,
                    }
                    for s in series
                ]
            orientation = orientation or 'vertical'
            check_chart_format(
                chart_type,
                [item['key'] for item in chart_series],
                data,
                orientation,
                stacking,
            )
        except ValueError as exc:
            return {'error': str(exc)}

        chart_block = {
            'type': 'chart',
            'chart_type': chart_type,
            'title': title,
            'x': {
                'key': x,
                'label': column_label(x, labels),
                'type': axis_type(result.column_types.get(x)),
            },
            'series': chart_series,
            'data': data,
            'group': group,
            'orientation': orientation,
            'stacking': stacking or None,
            'truncated': result.truncated,
            'origin': result.origin,
        }
        self.pending_blocks.append(mask_value(chart_block))
        return {'status': 'ok', 'block_index': len(self.pending_blocks)}

    def show_table(
        self,
        result_id: str,
        columns: list[str],
        title: str | None = None,
        labels: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Registra pedido de tabela a ser montada pelo servidor."""
        result = self.result_store.get(result_id)
        if not result:
            return {'error': f"Resultado '{result_id}' não encontrado."}

        cols_set = set(result.columns)
        for c in columns:
            if c not in cols_set:
                return {'error': f"Coluna '{c}' não encontrada no resultado."}

        rows = [
            {
                col_name: val
                for col_name, val in zip(result.columns, row, strict=False)
                if col_name in columns
            }
            for row in result.rows
        ]
        table_block = {
            'type': 'table',
            'title': title,
            'columns': [
                {
                    'key': c,
                    'label': column_label(c, labels),
                    'type': (
                        'string'
                        if is_year_column(c, (row.get(c) for row in rows))
                        else table_column_type(result.column_types.get(c))
                    ),
                }
                for c in columns
            ],
            'rows': rows,
            'truncated': result.truncated,
            'origin': result.origin,
        }
        self.pending_blocks.append(mask_value(table_block))
        return {'status': 'ok', 'block_index': len(self.pending_blocks)}

    def _show_oda_table(self, result: QueryResult, title, id_column=None):
        public_ids = {'lattes_id', 'dgp_id'}
        columns = [
            c
            for c in result.columns
            if c.lower() in public_ids
            or (
                c.lower() != 'id'
                and not c.lower().endswith('_id')
                and (id_column is None or c.lower() != id_column.lower())
            )
        ]
        if not columns:
            return {'error': 'Inclua campos descritivos na consulta ODA.'}
        # Os UUIDs ODA não identificam registros da fonte Simcc.
        return self.show_table(result.result_id, columns, title)

    async def show_researchers(
        self,
        result_id: str,
        title: str | None = None,
        id_column: str | None = None,
    ) -> dict[str, Any]:
        """Gera cards de pesquisadores a partir de um resultado prévio."""
        previous = self.result_store.get(result_id)
        if previous is not None and previous.source == 'oda':
            return self._show_oda_table(previous, title, id_column)
        result, raw_ids, err = _prepare_card_hydration(
            self.result_store,
            result_id,
            id_column,
            RESEARCHER_ID_COLUMNS,
            'pesquisador',
        )
        if err or not result or not raw_ids:
            return {'error': err or 'Erro na extração de identificadores.'}

        datasource = await self.session.get(CatalogDataSource, 'simcc')
        if not datasource or not datasource.enabled:
            return {
                'error': (
                    "Fonte de dados 'simcc' não está disponível para "
                    'hidratação de pesquisadores.'
                )
            }

        try:
            engine = await self._get_engine(datasource)
            schema = datasource.schemas[0] if datasource.schemas else 'public'
            cards = await hydrate_researchers(engine, schema, raw_ids)
        except Exception as exc:  # noqa: BLE001
            return {
                'error': f'Erro ao hidratar dados dos pesquisadores: {exc}'
            }

        if not cards:
            return {
                'error': (
                    'Nenhum pesquisador encontrado no Simcc a partir dos '
                    'identificadores informados.'
                )
            }

        block = {
            'type': 'researchers',
            'title': title,
            'researchers': [c.model_dump(exclude_none=True) for c in cards],
            'total': len(cards),
            'truncated': result.truncated or len(cards) < len(raw_ids),
            'origin': result.origin,
        }
        self.pending_blocks.append(mask_value(block))
        return {'status': 'ok', 'block_index': len(self.pending_blocks)}

    async def search_researchers(  # noqa: PLR0913, PLR0917
        self,
        term: str,
        purpose: str = '',
        title: str | None = None,
        year_start: int | None = None,
        year_end: int | None = None,
        source_types: list[str] | None = None,
        institution: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Ranqueia pesquisadores por relevância e cria o bloco de cards."""
        response, sql = await self._run_search_researchers(
            term,
            purpose,
            title,
            year_start,
            year_end,
            source_types,
            institution,
            limit,
        )
        if self.query_observer:
            self.query_observer(
                QueryObservation(
                    source=RANKING_SOURCE,
                    sql=sql,
                    row_count=len(response.get('rows', [])),
                    error=response.get('error'),
                )
            )
        return response

    async def _run_search_researchers(  # noqa: PLR0911, PLR0913, PLR0917
        self,
        term: str,
        purpose: str,
        title: str | None,
        year_start: int | None,
        year_end: int | None,
        source_types: list[str] | None,
        institution: str | None,
        limit: int,
    ) -> tuple[dict[str, Any], str]:
        self.queries_in_current_call += 1
        self.total_queries += 1

        def refused(message: str, sql: str = '') -> tuple[dict, str]:
            return {'error': message, 'calls_left': self.calls_left}, sql

        if self.queries_in_current_call > self.max_per_call:
            return refused(
                'Limite de consultas por chamada excedido '
                f'(máximo {self.max_per_call}).'
            )
        try:
            filters = ranking_filters(
                term, year_start, year_end, source_types, institution
            )
        except QueryValidationError as exc:
            return refused(exc.message)

        datasource = await self._get_datasource(RANKING_SOURCE)
        if not datasource or not datasource.enabled:
            return refused(
                'A busca de pesquisadores por relevância está indisponível: '
                "a fonte 'simcc' não está ativa."
            )
        if source_dialect(datasource) != 'postgres':
            return refused(
                'A busca de pesquisadores por relevância exige o banco '
                'PostgreSQL do Simcc.'
            )

        schema = datasource.schemas[0] if datasource.schemas else 'public'
        sql = str(
            ranking_statement(
                filters,
                schema=schema,
                with_institutions=bool(filters.institution),
            )
        )
        await self._emit_activity(datasource, purpose)
        size = min(max(int(limit or DEFAULT_LIMIT), 1), MAX_LIMIT)
        try:
            engine = await self._get_engine(datasource)
            outcome = await self.ranker(
                engine,
                schema,
                filters,
                limit=size,
                timeout_seconds=self.timeout_seconds,
            )
            if not outcome.researchers:
                return {
                    'rows': [],
                    'total': 0,
                    'hint': NO_RANKING_HINT,
                    'calls_left': self.calls_left,
                }, sql
            cards = await hydrate_researchers(
                engine, schema, [r.researcher_id for r in outcome.researchers]
            )
        except QueryValidationError as exc:
            return refused(exc.message, sql)
        except ConnectionNotConfiguredError:
            return refused(
                "A fonte 'simcc' não possui conexão configurada.", sql
            )
        except SourceUnavailableError:
            return refused("A fonte 'simcc' está indisponível.", sql)
        except Exception as exc:  # noqa: BLE001
            return refused(f'Erro ao ordenar pesquisadores: {exc}', sql)

        return self._ranking_block(
            datasource, filters, outcome, cards, title, purpose, sql
        ), sql

    def _ranking_block(  # noqa: PLR0913, PLR0917
        self,
        datasource: CatalogDataSource,
        filters: RankingFilters,
        outcome: RankingOutcome,
        cards: list,
        title: str | None,
        purpose: str,
        sql: str,
    ) -> dict[str, Any]:
        for card in cards:
            evidence = outcome.evidence.get(card.id)
            if evidence is not None:
                card.evidence = researcher_evidence(evidence)

        rows = [
            [
                card.id,
                card.name,
                card.evidence.total if card.evidence else 0,
                '; '.join(
                    item.title or 'resumo do currículo'
                    for item in (card.evidence.items if card.evidence else [])
                ),
            ]
            for card in cards
        ]
        origin = build_origin([datasource.name or datasource.id], purpose)
        result = self.result_store.add(
            datasource.id,
            sql,
            list(RANKING_COLUMNS),
            rows,
            truncated=False,
            column_types={
                'id': 'string',
                'nome': 'string',
                'producoes_sobre_o_tema': 'number',
                'evidencias': 'string',
            },
            origin=origin,
        )
        data_as_of = (
            outcome.data_as_of.isoformat() if outcome.data_as_of else None
        )
        block = {
            'type': 'researchers',
            'title': title,
            'researchers': [
                card.model_dump(exclude_none=True) for card in cards
            ],
            'total': outcome.total,
            'truncated': False,
            'origin': result.origin,
            'ranking': {
                'term': sanitize_untrusted_text(filters.term),
                'criterion': RANKING_CRITERION,
                'fields': list(RANKING_FIELDS),
                'data_as_of': data_as_of,
            },
        }
        self.pending_blocks.append(mask_value(block))

        sanitized_rows = [
            [sanitize_untrusted_text(val) for val in row] for row in rows
        ]
        return {
            'result_id': result.result_id,
            'columns': result.columns,
            'rows': sanitized_rows,
            'untrusted_data': format_untrusted_data_xml(
                datasource.name or datasource.id,
                result.result_id,
                result.columns,
                sanitized_rows,
                truncated=False,
            ),
            'total': outcome.total,
            'shown': len(cards),
            'data_as_of': data_as_of,
            'criterion': RANKING_CRITERION,
            'block_index': len(self.pending_blocks),
            'calls_left': self.calls_left,
        }

    async def show_productions(
        self,
        result_id: str,
        title: str | None = None,
        id_column: str | None = None,
    ) -> dict[str, Any]:
        """Gera cards Simcc ou tabela ODA a partir de um resultado prévio."""
        previous = self.result_store.get(result_id)
        if previous is not None and previous.source == 'oda':
            return self._show_oda_table(previous, title, id_column)
        result, raw_ids, err = _prepare_card_hydration(
            self.result_store,
            result_id,
            id_column,
            PRODUCTION_ID_COLUMNS,
            'produção',
        )
        if err or not result or not raw_ids:
            return {'error': err or 'Erro na extração de identificadores.'}

        datasource = await self.session.get(CatalogDataSource, 'simcc')
        if not datasource or not datasource.enabled:
            return {
                'error': (
                    "Fonte de dados 'simcc' não está disponível para "
                    'hidratação de produções.'
                )
            }

        try:
            engine = await self._get_engine(datasource)
            schema = datasource.schemas[0] if datasource.schemas else 'public'
            cards = await hydrate_productions(engine, schema, raw_ids)
        except Exception as exc:  # noqa: BLE001
            return {'error': f'Erro ao hidratar dados das produções: {exc}'}

        if not cards:
            return {
                'error': (
                    'Nenhuma produção encontrada no Simcc a partir dos '
                    'identificadores informados.'
                )
            }

        block = {
            'type': 'productions',
            'title': title,
            'productions': [c.model_dump(exclude_none=True) for c in cards],
            'total': len(cards),
            'truncated': result.truncated or len(cards) < len(raw_ids),
            'origin': result.origin,
        }
        self.pending_blocks.append(mask_value(block))
        return {'status': 'ok', 'block_index': len(self.pending_blocks)}

    async def _show_hydrated_cards(  # noqa: PLR0913
        self,
        *,
        result_id: str,
        title: str | None,
        id_column: str | None,
        id_candidates: tuple[str, ...],
        entity_label: str,
        datasource_id: str,
        block_type: str,
        hydrator: Callable[..., Awaitable[list[Any]]],
        empty_message: str,
    ) -> dict[str, Any]:
        result, raw_ids, err = _prepare_card_hydration(
            self.result_store,
            result_id,
            id_column,
            id_candidates,
            entity_label,
        )
        if err or not result or not raw_ids:
            return {'error': err or 'Erro na extração de identificadores.'}

        datasource = await self.session.get(CatalogDataSource, datasource_id)
        if not datasource or not datasource.enabled:
            return {
                'error': (
                    f"Fonte de dados '{datasource_id}' não está disponível "
                    f'para hidratação de {entity_label}.'
                )
            }

        try:
            engine = await self._get_engine(datasource)
            schema = datasource.schemas[0] if datasource.schemas else 'public'
            cards = await hydrator(engine, schema, raw_ids)
        except Exception as exc:  # noqa: BLE001
            if datasource_id == 'oda':
                logging.getLogger(__name__).warning(
                    'Falha nos cards ODA (%s).', type(exc).__name__
                )
                return {
                    'error': (
                        'Não foi possível carregar os grupos de pesquisa '
                        'do ODA. Verifique a disponibilidade da fonte.'
                    )
                }
            return {'error': f'Erro ao hidratar {entity_label}: {exc}'}

        if not cards:
            return {'error': empty_message}

        block = {
            'type': block_type,
            'title': title,
            block_type: [c.model_dump(exclude_none=True) for c in cards],
            'total': len(cards),
            'truncated': result.truncated or len(cards) < len(raw_ids),
            'origin': result.origin,
        }
        self.pending_blocks.append(mask_value(block))
        return {'status': 'ok', 'block_index': len(self.pending_blocks)}

    async def show_research_groups(
        self,
        result_id: str,
        title: str | None = None,
        id_column: str | None = None,
    ) -> dict[str, Any]:
        """Gera cards de grupos de pesquisa do ODA a partir de um resultado."""
        return await self._show_hydrated_cards(
            result_id=result_id,
            title=title,
            id_column=id_column,
            id_candidates=RESEARCH_GROUP_ID_COLUMNS,
            entity_label='grupo de pesquisa',
            datasource_id='oda',
            block_type='research_groups',
            hydrator=hydrate_research_groups,
            empty_message=(
                'Nenhum grupo de pesquisa do recorte SIMCC encontrado no ODA '
                'a partir dos identificadores informados.'
            ),
        )

    async def show_graduate_programs(
        self,
        result_id: str,
        title: str | None = None,
        id_column: str | None = None,
    ) -> dict[str, Any]:
        """Gera cards de programas de pós-graduação do Simcc."""
        return await self._show_hydrated_cards(
            result_id=result_id,
            title=title,
            id_column=id_column,
            id_candidates=GRADUATE_PROGRAM_ID_COLUMNS,
            entity_label='programa de pós-graduação',
            datasource_id='simcc',
            block_type='graduate_programs',
            hydrator=hydrate_graduate_programs,
            empty_message=(
                'Nenhum programa de pós-graduação encontrado no Simcc a '
                'partir dos identificadores informados.'
            ),
        )

    async def build_dataset(
        self, title: str, spec: dict[str, Any]
    ) -> dict[str, Any]:
        """Monta a prévia de uma tabela para exportar e cria o bloco."""
        response = await self._run_build_dataset(title, spec)
        if self.query_observer:
            self.query_observer(
                QueryObservation(
                    source=DATASET_SOURCE,
                    sql=json.dumps(spec, ensure_ascii=False, default=str),
                    row_count=len(response.get('rows', [])),
                    error=response.get('error'),
                )
            )
        return response

    async def _run_build_dataset(  # noqa: PLR0911
        self, title: str, spec: dict[str, Any]
    ) -> dict[str, Any]:
        self.queries_in_current_call += 1
        self.total_queries += 1

        def refused(message: str) -> dict[str, Any]:
            return {'error': message, 'calls_left': self.calls_left}

        if self.queries_in_current_call > self.max_per_call:
            return refused(
                'Limite de consultas por chamada excedido '
                f'(máximo {self.max_per_call}).'
            )
        if self.datasets is None:
            return refused('O construtor de tabelas não está configurado.')
        if not isinstance(spec, dict):
            return refused('spec deve ser um objeto.')

        try:
            catalog = await self.datasets.get_catalog()
            error = check_spec(spec, catalog)
            if error:
                # O catálogo em cache pode ser anterior a uma coluna nova.
                catalog = await self.datasets.get_catalog(refresh=True)
                error = check_spec(spec, catalog)
            if error:
                return refused(error)
            preview = await self.datasets.preview(spec)
        except DatasetSpecRejectedError as exc:
            return refused(rejection_text(exc))
        except DatasetServiceError as exc:
            return refused(exc.message)

        block = dataset_block(title, spec, preview)
        self.pending_blocks.append(mask_value(block))
        shown = self.pending_blocks[-1]
        sanitized_rows = [
            [
                sanitize_untrusted_text(
                    '; '.join(map(str, row.get(column['key'])))
                    if isinstance(row.get(column['key']), list)
                    else row.get(column['key'])
                )
                for column in shown['columns']
            ]
            for row in shown['rows']
        ]
        keys = [column['key'] for column in shown['columns']]
        return {
            'status': 'ok',
            'block_index': len(self.pending_blocks),
            'columns': keys,
            'rows': sanitized_rows,
            'untrusted_data': format_untrusted_data_xml(
                'SimCC (construtor de tabelas)',
                'dataset',
                keys,
                sanitized_rows,
                truncated=shown['total_rows'] > len(shown['rows']),
            ),
            'total_rows': shown['total_rows'],
            'notices': sanitize_untrusted_text(shown['notices']),
            'calls_left': self.calls_left,
        }

    def build_query_tools(
        self, *, across_sources: bool = False
    ) -> list[StructuredTool]:
        """Ferramentas completas (consulta + apresentação)."""
        federated = [
            StructuredTool.from_function(
                coroutine=self.query_across_sources,
                name='query_across_sources',
                description=(
                    'Consulta duas fontes numa só consulta, juntando-as por '
                    'uma ligação do catálogo. Devolve linhas, colunas, '
                    'result_id e a cobertura da ligação.'
                ),
                args_schema=QueryAcrossSourcesInput,
            )
        ]
        dataset_tools = [
            StructuredTool.from_function(
                coroutine=self.build_dataset,
                name='build_dataset',
                description=(
                    'Monta uma tabela para exportar no construtor de tabelas '
                    'do SimCC, com chaves do catálogo de tabelas. Já cria o '
                    'bloco com a prévia: não chame show_table depois. '
                    'Devolve o total de linhas, os avisos e o block_index.'
                ),
                args_schema=BuildDatasetInput,
            )
        ]
        return [
            *(dataset_tools if self.datasets else []),
            StructuredTool.from_function(
                coroutine=self.query_data,
                name='query_data',
                description=(
                    'Consulta uma fonte de dados ativa do catálogo usando SQL '
                    'somente leitura. Devolve linhas, colunas e result_id.'
                ),
                args_schema=QueryDataInput,
            ),
            *(federated if across_sources else []),
            StructuredTool.from_function(
                func=self.show_chart,
                name='show_chart',
                description=(
                    'Gera um gráfico a partir de um resultado prévio. '
                    'O servidor preenche os dados automaticamente. Para '
                    'comparar categorias ao longo de x, use group_by; para '
                    'barras deitadas ou empilhadas, use orientation e '
                    'stacking.'
                ),
                args_schema=ShowChartInput,
            ),
            StructuredTool.from_function(
                func=self.show_table,
                name='show_table',
                description=(
                    'Gera uma tabela a partir de um resultado prévio. '
                    'O servidor preenche os dados automaticamente.'
                ),
                args_schema=ShowTableInput,
            ),
            StructuredTool.from_function(
                coroutine=self.show_researchers,
                name='show_researchers',
                description=(
                    'Gera cards de pesquisadores a partir de um resultado '
                    'prévio com id ou lattes_id. O servidor prepara o bloco '
                    'com o identificador oficial e fallback mínimo.'
                ),
                args_schema=ShowResearchersInput,
            ),
            StructuredTool.from_function(
                coroutine=self.search_researchers,
                name='search_researchers',
                description=(
                    'Encontra pesquisadores do Simcc que trabalham com um '
                    'tema e os ordena por relevância (resumo do currículo e '
                    'produções), com evidências. Já cria os cards: não '
                    'chame show_researchers depois. Devolve o total '
                    'encontrado, a data dos dados e o block_index.'
                ),
                args_schema=SearchResearchersInput,
            ),
            StructuredTool.from_function(
                coroutine=self.show_productions,
                name='show_productions',
                description=(
                    'Gera cards de produções a partir de um resultado prévio '
                    'com id ou canonical_id. O servidor prepara o bloco com o '
                    'identificador oficial e fallback mínimo.'
                ),
                args_schema=ShowProductionsInput,
            ),
            StructuredTool.from_function(
                coroutine=self.show_research_groups,
                name='show_research_groups',
                description=(
                    'Gera cards de grupos de pesquisa do ODA (recorte SIMCC) '
                    'a partir de um resultado prévio com id, grupo_id ou '
                    'dgp_id. O servidor prepara o bloco com o identificador '
                    'oficial e fallback mínimo.'
                ),
                args_schema=ShowResearchGroupsInput,
            ),
            StructuredTool.from_function(
                coroutine=self.show_graduate_programs,
                name='show_graduate_programs',
                description=(
                    'Gera cards de programas de pós-graduação do Simcc a '
                    'partir de um resultado prévio com graduate_program_id, '
                    'id ou code. O servidor prepara o bloco com o '
                    'identificador oficial e fallback mínimo.'
                ),
                args_schema=ShowGraduateProgramsInput,
            ),
        ]

    async def close(self) -> None:
        """Descarta engines abertos."""
        for engine in self._engines.values():
            await engine.dispose()
        self._engines.clear()
