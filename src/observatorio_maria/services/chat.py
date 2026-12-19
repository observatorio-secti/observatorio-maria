import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import suppress
from dataclasses import dataclass
from itertools import count, repeat
from typing import Annotated, Any

from fastapi import Depends
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import LLMResult
from openinference.instrumentation import OITracer, using_session
from openinference.semconv.trace import SpanAttributes
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from observatorio_maria.catalog.context import (
    load_concept_labels,
    load_concepts_context,
    render_context,
)
from observatorio_maria.catalog.links import load_links
from observatorio_maria.catalog.sync import (
    load_entities,
    load_relationships,
)
from observatorio_maria.database import get_session
from observatorio_maria.llm.prompts import (
    EXPLANATION_PROMPT,
    SUGGESTIONS_PROMPT,
    build_system_prompt,
    parse_suggestions,
)
from observatorio_maria.llm.registry import (
    ModelRegistry,
    ModelTier,
    get_model_registry,
)
from observatorio_maria.models import (
    CatalogDataSource,
    Conversation,
    Message,
    MessageRole,
)
from observatorio_maria.observability.genai import (
    AgentMetrics,
    get_agent_metrics,
    get_llm_callbacks,
    get_tracer,
)
from observatorio_maria.query.datasets import DatasetClient
from observatorio_maria.query.execution import (
    ResultStore,
    result_from_block,
    sanitize_purpose,
)
from observatorio_maria.query.federated_validator import cited_sources
from observatorio_maria.query.federation import FederationLimits
from observatorio_maria.query.ranking import DEFAULT_LIMIT
from observatorio_maria.query.sanitization import (
    format_untrusted_data_xml,
    sanitize_untrusted_text,
    truncate_cell_text,
)
from observatorio_maria.query.tool import (
    DATASET_SOURCE,
    RANKING_SOURCE,
    QueryObserver,
    QueryRunner,
)
from observatorio_maria.schemas import SuggestionsBlock, TextBlock
from observatorio_maria.services.assembly import (
    ContentDelta,
    ResponseAssembler,
    plain_text,
)
from observatorio_maria.settings import Settings

logger = logging.getLogger(__name__)

AUTO_TITLE_MAX_LENGTH = 60
DATASET_SOURCE_NAME = 'SimCC (construtor de tabelas)'

QUERY_TOOLS = {
    'query_data',
    'query_across_sources',
    'search_researchers',
    'build_dataset',
}

# Nível usado nas respostas do chat. Decisão interna: não é exposta nem
# configurável por clientes da API.
CHAT_MODEL_TIER = ModelTier.MEDIUM

SUGGESTIONS_TIMEOUT_SECONDS = 10

HISTORY_CELL_MAX_LENGTH = 200


class ModelInvocationError(Exception):
    """O modelo de linguagem falhou ao gerar a resposta."""


class ConversationTokenLimitExceededError(Exception):
    """O teto de tokens da conversa foi atingido."""


class ConversationQuestionLimitExceededError(Exception):
    """O limite de perguntas da conversa foi atingido."""


class _TokenUsageTracker(BaseCallbackHandler):
    run_inline = True

    def __init__(self):
        self.total_tokens = 0

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        try:
            for gens in response.generations:
                for gen in gens:
                    msg = getattr(gen, 'message', None)
                    usage = getattr(msg, 'usage_metadata', None)
                    if usage:
                        tokens = usage.get('total_tokens') or (
                            usage.get('input_tokens', 0)
                            + usage.get('output_tokens', 0)
                        )
                        self.total_tokens += tokens
        except Exception:
            pass


def _history_cell(value: Any) -> Any:
    # Mascara antes de cortar, para o corte não esconder o padrão do CPF.
    clean = sanitize_untrusted_text(value)
    if isinstance(clean, str):
        return truncate_cell_text(clean, HISTORY_CELL_MAX_LENGTH)
    return clean


def _history_values(
    block: dict[str, Any],
    columns: list[str],
    rows: list[dict[str, Any]],
    max_rows: int,
) -> str:
    """Linhas de um bloco anterior, sempre em quarentena e mascaradas."""
    if max_rows <= 0 or not rows:
        return ''
    shown = rows[:max_rows]
    origin = block.get('origin') or {}
    return '\n' + format_untrusted_data_xml(
        ' e '.join(origin.get('sources') or ['conversa']),
        'historico',
        columns,
        [[_history_cell(row.get(c)) for c in columns] for row in shown],
        truncated=len(shown) < len(rows) or bool(block.get('truncated')),
    )


def _history_reference(result_id: str, keys: list[str]) -> str:
    return f'Resultado: {result_id} | Chaves: {", ".join(keys)} | '


def summarize_chart(
    block: dict[str, Any], max_rows: int = 0, result_id: str = ''
) -> str:
    """Resume bloco de gráfico para o histórico do modelo."""
    title = block.get('title') or 'Sem título'
    series = block.get('series') or []
    group = block.get('group')
    if group:
        # Rótulos de séries agrupadas vêm do banco: ficam fora do resumo.
        series_str = f'uma por {group.get("label", "")}'
    elif isinstance(series, list):
        labels = [
            s.get('label', s.get('key', '')) if isinstance(s, dict) else str(s)
            for s in series
        ]
        series_str = ', '.join(filter(None, labels))
    else:
        series_str = str(series)
    data = block.get('data') or []
    columns = [
        (block.get('x') or {}).get('key', ''),
        *(s.get('key', '') for s in series if isinstance(s, dict)),
    ]
    reference = _history_reference(result_id, columns) if result_id else ''
    return (
        f'[Gráfico: {title} | {reference}Séries: {series_str} | '
        f'Total de registros: {len(data)}]'
    ) + _history_values(block, columns, data, max_rows)


def summarize_table(
    block: dict[str, Any], max_rows: int = 0, result_id: str = ''
) -> str:
    """Resume bloco de tabela para o histórico do modelo."""
    title = block.get('title') or 'Tabela'
    columns = block.get('columns') or []
    labels = [
        c.get('label', c.get('key', '')) if isinstance(c, dict) else str(c)
        for c in columns
    ]
    col_str = ', '.join(filter(None, labels))
    rows = block.get('rows') or []
    keys = [c.get('key', '') for c in columns if isinstance(c, dict)]
    reference = _history_reference(result_id, keys) if result_id else ''
    return (
        f'[Tabela: {title} | {reference}Colunas: {col_str} | '
        f'Total de linhas: {len(rows)}]'
    ) + _history_values(block, keys, rows, max_rows)


MAX_SUMMARY_RESEARCHER_NAMES = 5
MAX_SUMMARY_PRODUCTION_TITLES = 3
MAX_SUMMARY_CARD_NAMES = 5


def summarize_researchers(
    block: dict[str, Any], max_rows: int = 0, result_id: str = ''
) -> str:
    """Resume bloco de pesquisadores para o histórico do modelo."""
    title = block.get('title') or 'Pesquisadores'
    researchers = block.get('researchers') or []
    names = [r.get('name', '') for r in researchers if isinstance(r, dict)]
    name_str = ', '.join(filter(None, names[:MAX_SUMMARY_RESEARCHER_NAMES]))
    if len(names) > MAX_SUMMARY_RESEARCHER_NAMES:
        name_str += f' e mais {len(names) - MAX_SUMMARY_RESEARCHER_NAMES}'
    keys = ['id', 'name']
    reference = _history_reference(result_id, keys) if result_id else ''
    return (
        f'[Pesquisadores: {title} | {reference}Amostra: {name_str} | '
        f'Total: {len(researchers)}]'
    )


def summarize_productions(
    block: dict[str, Any], max_rows: int = 0, result_id: str = ''
) -> str:
    """Resume bloco de produções para o histórico do modelo."""
    title = block.get('title') or 'Produções'
    productions = block.get('productions') or []
    titles = [p.get('title', '') for p in productions if isinstance(p, dict)]
    title_str = '; '.join(filter(None, titles[:MAX_SUMMARY_PRODUCTION_TITLES]))
    if len(titles) > MAX_SUMMARY_PRODUCTION_TITLES:
        title_str += f' e mais {len(titles) - MAX_SUMMARY_PRODUCTION_TITLES}'
    keys = ['id', 'title', 'type', 'year']
    reference = _history_reference(result_id, keys) if result_id else ''
    return (
        f'[Produções: {title} | {reference}Amostra: {title_str} | '
        f'Total: {len(productions)}]'
    )


def summarize_research_groups(
    block: dict[str, Any], max_rows: int = 0, result_id: str = ''
) -> str:
    """Resume bloco de grupos de pesquisa para o histórico do modelo."""
    title = block.get('title') or 'Grupos de pesquisa'
    groups = block.get('research_groups') or []
    names = [g.get('name', '') for g in groups if isinstance(g, dict)]
    name_str = ', '.join(filter(None, names[:MAX_SUMMARY_CARD_NAMES]))
    if len(names) > MAX_SUMMARY_CARD_NAMES:
        name_str += f' e mais {len(names) - MAX_SUMMARY_CARD_NAMES}'
    keys = ['id', 'name', 'institution_label']
    reference = _history_reference(result_id, keys) if result_id else ''
    return (
        f'[Grupos de pesquisa: {title} | {reference}Amostra: {name_str} | '
        f'Total: {len(groups)}]'
    )


def summarize_graduate_programs(
    block: dict[str, Any], max_rows: int = 0, result_id: str = ''
) -> str:
    """Resume bloco de programas de pós-graduação para o histórico."""
    title = block.get('title') or 'Programas de pós-graduação'
    programs = block.get('graduate_programs') or []
    names = [p.get('name', '') for p in programs if isinstance(p, dict)]
    name_str = ', '.join(filter(None, names[:MAX_SUMMARY_CARD_NAMES]))
    if len(names) > MAX_SUMMARY_CARD_NAMES:
        name_str += f' e mais {len(names) - MAX_SUMMARY_CARD_NAMES}'
    keys = ['id', 'name', 'acronym', 'institution_label']
    reference = _history_reference(result_id, keys) if result_id else ''
    return (
        f'[Programas de pós-graduação: {title} | {reference}'
        f'Amostra: {name_str} | Total: {len(programs)}]'
    )


def summarize_dataset(block: dict[str, Any]) -> str:
    """Resume bloco de tabela para exportar, com a spec para edição.

    Não usa identificador h1, h2…: a spec é refeita com build_dataset, não
    reapresentada com show_table.
    """
    title = block.get('title') or 'Tabela para exportar'
    labels = [
        c.get('label', c.get('key', ''))
        for c in block.get('columns') or []
        if isinstance(c, dict)
    ]
    spec = json.dumps(block.get('spec') or {}, ensure_ascii=False)
    notices = ' '.join(str(n) for n in block.get('notices') or [])
    summary = (
        f'[Tabela para exportar (SimCC): {title} | Spec: {spec} | '
        f'Colunas: {", ".join(filter(None, labels))} | '
        f'Total de linhas: {block.get("total_rows", 0)}'
    )
    summary += f' | Avisos: {notices}]' if notices else ']'
    # Spec, rótulos e avisos vêm do simcc-back: sanitizar antes do histórico.
    return sanitize_untrusted_text(summary)


def blocks_to_text(
    blocks: list[dict[str, Any]],
    max_rows: int = 0,
    block_ids: Iterator[str] | None = None,
) -> str:
    """Converte blocos persistidos no texto enviado ao modelo."""
    parts = []
    ids = block_ids or repeat('')
    for block in blocks:
        btype = block.get('type')
        if btype == 'text':
            parts.append(block.get('text', ''))
        elif btype == 'chart':
            parts.append(summarize_chart(block, max_rows, next(ids)))
        elif btype == 'table':
            parts.append(summarize_table(block, max_rows, next(ids)))
        elif btype == 'researchers':
            parts.append(summarize_researchers(block, max_rows, next(ids)))
        elif btype == 'productions':
            parts.append(summarize_productions(block, max_rows, next(ids)))
        elif btype == 'research_groups':
            parts.append(summarize_research_groups(block, max_rows, next(ids)))
        elif btype == 'graduate_programs':
            parts.append(
                summarize_graduate_programs(block, max_rows, next(ids))
            )
        elif btype == 'dataset':
            parts.append(summarize_dataset(block))
        elif btype == 'suggestions':
            continue
        else:
            parts.append(json.dumps(block))
    return '\n\n'.join(p for p in parts if p)


def to_langchain_message(
    message: Message,
    max_rows: int = 0,
    block_ids: Iterator[str] | None = None,
) -> BaseMessage:
    text = blocks_to_text(message.content, max_rows, block_ids)
    if message.role == MessageRole.USER:
        return HumanMessage(text)
    return AIMessage(text)


def history_block_ids() -> Iterator[str]:
    """Identificadores dos blocos anteriores, em ordem cronológica."""
    return (f'h{n}' for n in count(1))


def restore_history_results(
    history: list[Message], result_store: ResultStore
) -> None:
    """Disponibiliza gráficos, tabelas e cards anteriores como resultados."""
    ids = history_block_ids()
    for message in history:
        for block in message.content:
            if block.get('type') in {
                'chart',
                'table',
                'researchers',
                'productions',
                'research_groups',
                'graduate_programs',
            }:
                result = result_from_block(block, next(ids))
                if result:
                    result_store.restore(result)


def auto_title(content: str) -> str:
    title = ' '.join(content.split())
    if len(title) <= AUTO_TITLE_MAX_LENGTH:
        return title
    return title[: AUTO_TITLE_MAX_LENGTH - 1].rstrip() + '…'


async def get_history(
    session: AsyncSession, conversation: Conversation
) -> list[Message]:
    """Mensagens da conversa em ordem cronológica (não usa o modelo)."""
    result = await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at)
    )
    return list(result.all())


async def count_questions(
    session: AsyncSession, conversation: Conversation
) -> int:
    """Perguntas gravadas na conversa (não usa o modelo)."""
    count = await session.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.conversation_id == conversation.id,
            Message.role == MessageRole.USER,
        )
    )
    return count or 0


async def get_consultable_sources_and_contexts(
    session: AsyncSession,
) -> tuple[list[CatalogDataSource], list[str]]:
    """Carrega fontes com entidades visíveis, consultáveis e presentes."""
    datasources = list(
        await session.scalars(
            select(CatalogDataSource)
            .where(CatalogDataSource.enabled.is_(True))
            .order_by(CatalogDataSource.id)
        )
    )
    consultable_ds = []
    contexts = []
    concept_labels = await load_concept_labels(session)
    for ds in datasources:
        entities = await load_entities(session, ds.id)
        has_queryable = any(
            e.visible and e.queryable and e.present for e in entities
        )
        if has_queryable:
            consultable_ds.append(ds)
            relationships = await load_relationships(session, ds.id)
            contexts.append(
                render_context(ds, entities, relationships, concept_labels)
            )
    return consultable_ds, contexts


@dataclass(frozen=True)
class UserMessageCreated:
    message: Message


@dataclass(frozen=True)
class Activity:
    kind: str
    source: str
    description: str


@dataclass(frozen=True)
class AssistantMessageCompleted:
    message: Message


ChatEvent = (
    UserMessageCreated | Activity | ContentDelta | AssistantMessageCompleted
)


class _ModelStep:
    """Avança o stream do modelo com o span `maria.chat` ativo.

    O contexto é ativado apenas durante cada passo, e não entre os `yield`s
    do gerador, para não vazar para o código que consome os eventos.
    """

    def __init__(self, span, session_id: str, stream):
        self.span = span
        self.session_id = session_id
        self.stream = stream

    async def next_chunk(self) -> AIMessageChunk | None:
        with (
            trace.use_span(self.span, end_on_exit=False),
            using_session(self.session_id),
        ):
            try:
                return await anext(self.stream)
            except StopAsyncIteration:
                return None
            except Exception as exc:
                logger.exception(
                    'Falha ao gerar resposta do modelo',
                    extra={'conversation.id': self.session_id},
                )
                raise ModelInvocationError(str(exc)) from exc

    async def close(self):
        with suppress(Exception):
            await self.stream.aclose()


class ChatService:
    def __init__(  # noqa: PLR0913, PLR0917
        self,
        session: AsyncSession,
        registry: ModelRegistry,
        tracer: OITracer,
        callbacks: list[BaseCallbackHandler],
        settings: Settings | None = None,
        agent_metrics: AgentMetrics | None = None,
        query_observer: QueryObserver | None = None,
    ):
        self.session = session
        self.registry = registry
        self.tracer = tracer
        self.callbacks = callbacks
        self.settings = settings or Settings()
        self.agent_metrics = agent_metrics or get_agent_metrics()
        # Usado pela avaliação com perguntas de referência; a API não o usa.
        self.query_observer = query_observer

    async def check_conversation_limits(
        self, conversation: Conversation
    ) -> None:
        """Recusa a pergunta se a conversa atingiu o limite de perguntas ou
        o teto de tokens (quando ligado)."""
        max_questions = self.settings.CONVERSATION_MAX_QUESTIONS
        if max_questions > 0:
            questions = await count_questions(self.session, conversation)
            if questions >= max_questions:
                noun = 'pergunta' if max_questions == 1 else 'perguntas'
                raise ConversationQuestionLimitExceededError(
                    f'Limite de {max_questions} {noun} da conversa '
                    'atingido. Inicie uma nova conversa para continuar.'
                )
        if (
            self.settings.CONVERSATION_TOKEN_CEILING > 0
            and (conversation.total_tokens or 0)
            >= self.settings.CONVERSATION_TOKEN_CEILING
        ):
            raise ConversationTokenLimitExceededError(
                'Limite de tokens da conversa atingido. '
                'Inicie uma nova conversa para continuar.'
            )

    async def stream_message(  # noqa: C901, PLR0912, PLR0914, PLR0915, PLR1702
        self, conversation: Conversation, content: str
    ) -> AsyncIterator[ChatEvent]:
        """Gera a resposta em partes; é o único fluxo de geração da Maria.

        Pergunta e resposta só são gravadas ao final. Falha do modelo
        (ModelInvocationError) ou interrupção pelo consumidor não deixam
        registros parciais.
        """
        await self.check_conversation_limits(conversation)
        registered = self.registry.get(CHAT_MODEL_TIER)
        (
            consultable_sources,
            contexts,
        ) = await get_consultable_sources_and_contexts(self.session)
        has_sources = len(consultable_sources) > 0
        max_calls = (
            self.settings.MARIA_AGENT_MAX_MODEL_CALLS if has_sources else 1
        )

        concepts_context = (
            await load_concepts_context(self.session, consultable_sources)
            if has_sources
            else None
        )
        system_prompt = build_system_prompt(
            source_contexts=contexts if has_sources else None,
            concepts_context=concepts_context,
        )
        history = await get_history(self.session, conversation)

        user_message = Message(
            conversation_id=conversation.id,
            role=MessageRole.USER,
            content=[TextBlock(text=content).model_dump()],
        )
        yield UserMessageCreated(user_message)

        result_store = ResultStore()
        restore_history_results(history, result_store)
        query_runner = QueryRunner(
            self.session,
            result_store,
            max_rows=self.settings.QUERY_MAX_ROWS,
            timeout_seconds=self.settings.QUERY_TIMEOUT_SECONDS,
            max_cost=self.settings.QUERY_MAX_ESTIMATED_COST,
            max_per_call=self.settings.QUERY_MAX_PER_CALL,
            query_observer=self.query_observer,
            datasets=(
                DatasetClient(
                    self.settings.SIMCC_API_URL,
                    timeout_seconds=self.settings.QUERY_TIMEOUT_SECONDS,
                )
                if self.settings.SIMCC_API_URL
                else None
            ),
            federation_limits=FederationLimits(
                max_rows=self.settings.QUERY_MAX_ROWS,
                timeout_seconds=self.settings.QUERY_TIMEOUT_SECONDS,
                memory_limit=self.settings.QUERY_FEDERATED_MEMORY_LIMIT,
                threads=self.settings.QUERY_FEDERATED_THREADS,
                max_concurrent=self.settings.QUERY_FEDERATED_MAX_CONCURRENT,
            ),
        )
        ids = {ds.id for ds in consultable_sources}
        across_sources = any(
            link.active
            and {link.from_datasource_id, link.to_datasource_id} <= ids
            for link in await load_links(self.session)
        )
        query_tools = (
            query_runner.build_query_tools(across_sources=across_sources)
            if has_sources
            else []
        )

        block_ids = history_block_ids()
        messages: list[BaseMessage] = [
            SystemMessage(system_prompt),
            *(
                to_langchain_message(
                    m, self.settings.HISTORY_MAX_ROWS, block_ids
                )
                for m in history
            ),
            HumanMessage(content),
        ]

        session_id = str(conversation.id)
        with using_session(session_id):
            span = self.tracer.start_span(
                'maria.chat', openinference_span_kind='chain'
            )
        span.set_input(content)

        accumulated_text = ''
        assembler = ResponseAssembler()
        call_count = 0
        text_only = False
        token_tracker = _TokenUsageTracker()

        try:
            while call_count < max_calls:
                call_count += 1
                is_last_call = call_count == max_calls
                calls_left = max_calls - call_count
                query_runner.reset_call_budget(calls_left=calls_left)

                turn_messages = list(messages)
                if text_only:
                    turn_messages.append(SystemMessage(EXPLANATION_PROMPT))
                if is_last_call and has_sources and call_count > 1:
                    turn_messages.append(
                        SystemMessage(
                            'Esta é a última chamada do orçamento. Apresente '
                            'a resposta final com base nos dados obtidos.'
                        )
                    )

                if (
                    has_sources
                    and not is_last_call
                    and not text_only
                    and hasattr(registered.model, 'bind_tools')
                ):
                    active_model = registered.model.bind_tools(query_tools)
                else:
                    active_model = registered.model

                step = _ModelStep(
                    span,
                    session_id,
                    active_model.astream(
                        turn_messages,
                        config={
                            'callbacks': [*self.callbacks, token_tracker],
                            'metadata': {'model_tier': str(registered.tier)},
                        },
                    ),
                )

                turn_chunk: AIMessageChunk | None = None
                separator = '\n\n' if accumulated_text else ''
                try:
                    while (chunk := await step.next_chunk()) is not None:
                        turn_chunk = (
                            chunk if turn_chunk is None else turn_chunk + chunk
                        )
                        if not chunk.text:
                            continue
                        text = separator + chunk.text
                        separator = ''
                        accumulated_text += text
                        for delta in assembler.add_text(
                            text, query_runner.pending_blocks
                        ):
                            yield delta
                except ModelInvocationError:
                    span.end()
                    raise
                except BaseException:
                    span.set_status(
                        Status(
                            StatusCode.ERROR,
                            'Resposta interrompida pelo cliente',
                        )
                    )
                    span.end()
                    await step.close()
                    raise

                ai_message = turn_chunk or AIMessage('')
                messages.append(ai_message)

                tool_calls = getattr(ai_message, 'tool_calls', None) or []
                if not tool_calls:
                    break

                has_query = any(
                    tc.get('name') in QUERY_TOOLS for tc in tool_calls
                )
                blocks_before = len(query_runner.pending_blocks)
                for tc in tool_calls:
                    tool_msg, activity = await self._execute_tool_call(
                        tc, query_runner, span, session_id
                    )
                    if activity:
                        yield activity
                    messages.append(tool_msg)

                # Com a apresentação aceita, falta só a explicação. Recusas
                # seguem com as ferramentas, para o modelo corrigir o pedido.
                blocks_added = len(query_runner.pending_blocks) - blocks_before
                text_only = not has_query and blocks_added == len(tool_calls)
        finally:
            await query_runner.close()

        # Solta o texto retido e os blocos que o texto não posicionou
        for delta in assembler.finish(query_runner.pending_blocks):
            yield delta
        answer_text = plain_text(accumulated_text)

        suggestions = None
        if query_runner.total_queries and not self._is_last_question(history):
            try:
                suggestions = await self._suggest_followups(
                    content,
                    answer_text,
                    consultable_sources,
                    token_tracker,
                )
            except BaseException:
                span.end()
                raise
        if suggestions:
            yield ContentDelta(
                index=len(assembler.blocks),
                type=suggestions['type'],
                block=suggestions,
            )

        content_blocks = list(assembler.blocks)
        if suggestions:
            content_blocks.append(suggestions)
        if not content_blocks:
            content_blocks = [TextBlock(text='').model_dump()]

        self.agent_metrics.record_model_calls(call_count)

        span.set_output(answer_text or json.dumps(content_blocks))
        with trace.use_span(span, end_on_exit=True):
            logger.info(
                'Resposta gerada',
                extra={
                    'conversation.id': str(conversation.id),
                    'model.tier': str(registered.tier),
                    'agent.model_calls': call_count,
                },
            )

        assistant_message = Message(
            conversation_id=conversation.id,
            role=MessageRole.ASSISTANT,
            content=content_blocks,
            model_tier=registered.tier,
            model_name=registered.name,
        )
        tokens_used = token_tracker.total_tokens
        if (
            tokens_used == 0
            and turn_chunk
            and getattr(turn_chunk, 'usage_metadata', None)
        ):
            um = turn_chunk.usage_metadata
            tokens_used = um.get('total_tokens') or (
                um.get('input_tokens', 0) + um.get('output_tokens', 0)
            )

        conversation.total_tokens = (
            conversation.total_tokens or 0
        ) + tokens_used

        if conversation.title is None:
            conversation.title = auto_title(content)
        conversation.updated_at = assistant_message.created_at

        self.session.add_all([user_message, assistant_message, conversation])
        await self.session.commit()
        yield AssistantMessageCompleted(assistant_message)

    def _is_last_question(self, history: list[Message]) -> bool:
        max_questions = self.settings.CONVERSATION_MAX_QUESTIONS
        asked = sum(m.role == MessageRole.USER for m in history) + 1
        return 0 < max_questions <= asked

    async def _suggest_followups(
        self,
        question: str,
        answer: str,
        sources: list[CatalogDataSource],
        token_tracker: _TokenUsageTracker,
    ) -> dict[str, Any] | None:
        """Perguntas de continuação; uma falha aqui não afeta a resposta."""
        names = ', '.join(ds.name or ds.id for ds in sources)
        try:
            response = await asyncio.wait_for(
                self.registry.get(ModelTier.FAST).model.ainvoke(
                    [
                        SystemMessage(SUGGESTIONS_PROMPT),
                        HumanMessage(
                            f'Fontes: {names}\n\nPergunta: {question}\n\n'
                            f'Resposta: {answer}'
                        ),
                    ],
                    config={'callbacks': [*self.callbacks, token_tracker]},
                ),
                SUGGESTIONS_TIMEOUT_SECONDS,
            )
        except Exception:  # noqa: BLE001
            logger.warning('Sugestões não geradas', exc_info=True)
            return None
        questions = parse_suggestions(response.text, question)
        if not questions:
            return None
        return SuggestionsBlock(questions=questions).model_dump()

    async def _execute_tool_call(  # noqa: PLR0912, PLR0914, PLR0915
        self,
        tc: dict[str, Any],
        query_runner: QueryRunner,
        span: Any,
        session_id: str,
    ) -> tuple[ToolMessage, Activity | None]:
        tc_name = tc.get('name')
        tc_args = tc.get('args') or {}
        tc_id = tc.get('id', 'call_id')

        if tc_name == 'show_chart':
            res = query_runner.show_chart(
                result_id=tc_args.get('result_id', ''),
                chart_type=tc_args.get('chart_type', ''),
                title=tc_args.get('title', ''),
                x=tc_args.get('x', ''),
                series=tc_args.get('series', []),
                labels=tc_args.get('labels'),
                units=tc_args.get('units'),
                group_by=tc_args.get('group_by'),
                orientation=tc_args.get('orientation'),
                stacking=tc_args.get('stacking'),
            )
            return (
                ToolMessage(content=json.dumps(res), tool_call_id=tc_id),
                None,
            )

        if tc_name == 'show_table':
            res = query_runner.show_table(
                result_id=tc_args.get('result_id', ''),
                columns=tc_args.get('columns', []),
                title=tc_args.get('title'),
                labels=tc_args.get('labels'),
            )
            return (
                ToolMessage(content=json.dumps(res), tool_call_id=tc_id),
                None,
            )

        if tc_name == 'build_dataset':
            return await self._execute_build_dataset(
                tc_args, tc_id, query_runner, span, session_id
            )

        card_tools = {
            'show_researchers': query_runner.show_researchers,
            'show_productions': query_runner.show_productions,
            'show_research_groups': query_runner.show_research_groups,
            'show_graduate_programs': query_runner.show_graduate_programs,
        }
        if tc_name in card_tools:
            res = await card_tools[tc_name](
                result_id=tc_args.get('result_id', ''),
                title=tc_args.get('title'),
                id_column=tc_args.get('id_column'),
            )
            return (
                ToolMessage(content=json.dumps(res), tool_call_id=tc_id),
                None,
            )

        across = tc_name == 'query_across_sources'
        ranking = tc_name == 'search_researchers'
        if across:
            cited = cited_sources(tc_args.get('sql', ''))
            found = [await query_runner._get_datasource(s) for s in cited]
            source_id = '+'.join(cited)
            source_name = ' e '.join(
                ds.name if ds else s
                for s, ds in zip(cited, found, strict=True)
            )
        else:
            source_id = (
                RANKING_SOURCE if ranking else tc_args.get('source', '')
            )
            ds = await query_runner._get_datasource(source_id)
            source_name = ds.name if ds else source_id
        purpose = sanitize_purpose(tc_args.get('purpose'), source_name)
        activity = Activity(
            kind='query', source=source_name, description=purpose
        )

        with (
            trace.use_span(span, end_on_exit=False),
            using_session(session_id),
        ):
            tool_span = self.tracer.start_span(
                tc_name, openinference_span_kind='tool'
            )
        tool_span.set_attribute(SpanAttributes.TOOL_NAME, tc_name)
        tool_span.set_input(
            json.dumps(tc_args, ensure_ascii=False)
            if ranking
            else tc_args.get('sql', '')
        )
        tool_span.set_attribute('datasource.id', source_id)

        outcome = 'executed'
        try:
            if ranking:
                res = await query_runner.search_researchers(
                    term=tc_args.get('term', ''),
                    purpose=tc_args.get('purpose', ''),
                    title=tc_args.get('title'),
                    year_start=tc_args.get('year_start'),
                    year_end=tc_args.get('year_end'),
                    source_types=tc_args.get('source_types'),
                    institution=tc_args.get('institution'),
                    limit=tc_args.get('limit') or DEFAULT_LIMIT,
                )
            elif across:
                res = await query_runner.query_across_sources(
                    tc_args.get('sql', ''),
                    purpose=tc_args.get('purpose', ''),
                )
            else:
                res = await query_runner.query_data(
                    source_id,
                    tc_args.get('sql', ''),
                    purpose=tc_args.get('purpose', ''),
                )
            if 'error' in res:
                err = res['error']
                if 'Tempo limite' in err:
                    outcome = 'timeout'
                elif 'indisponível' in err or 'conexão' in err:
                    outcome = 'failed'
                else:
                    outcome = 'rejected'
                tool_span.set_status(Status(StatusCode.ERROR, err))
                tool_span.set_attribute('query.error', err)
            else:
                tool_span.set_attribute(
                    'query.row_count', len(res.get('rows', []))
                )
                tool_span.set_attribute(
                    'query.truncated', res.get('truncated', False)
                )
            tool_span.set_output(json.dumps(res))
            tool_msg = ToolMessage(content=json.dumps(res), tool_call_id=tc_id)
        except Exception as exc:  # noqa: BLE001
            outcome = 'failed'
            tool_span.set_status(Status(StatusCode.ERROR, str(exc)))
            tool_span.set_output(str(exc))
            tool_msg = ToolMessage(
                content=json.dumps({'error': str(exc)}), tool_call_id=tc_id
            )
        finally:
            tool_span.end()
            self.agent_metrics.record_query(outcome=outcome, source=source_id)

        return tool_msg, activity

    async def _execute_build_dataset(
        self,
        tc_args: dict[str, Any],
        tc_id: str,
        query_runner: QueryRunner,
        span: Any,
        session_id: str,
    ) -> tuple[ToolMessage, Activity]:
        activity = Activity(
            kind='query',
            source=DATASET_SOURCE_NAME,
            description='Montando a tabela para exportar',
        )
        with (
            trace.use_span(span, end_on_exit=False),
            using_session(session_id),
        ):
            tool_span = self.tracer.start_span(
                'build_dataset', openinference_span_kind='tool'
            )
        tool_span.set_attribute(SpanAttributes.TOOL_NAME, 'build_dataset')
        tool_span.set_input(json.dumps(tc_args, ensure_ascii=False))

        outcome = 'executed'
        try:
            res = await query_runner.build_dataset(
                title=tc_args.get('title') or '',
                spec=tc_args.get('spec') or {},
            )
            if 'error' in res:
                outcome = 'rejected'
                tool_span.set_status(Status(StatusCode.ERROR, res['error']))
            else:
                tool_span.set_attribute('query.row_count', res['total_rows'])
            tool_span.set_output(json.dumps(res))
            content = json.dumps(res)
        except Exception as exc:  # noqa: BLE001
            outcome = 'failed'
            tool_span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            content = json.dumps({
                'error': 'Erro inesperado ao montar a tabela.'
            })
        finally:
            tool_span.end()
            self.agent_metrics.record_query(
                outcome=outcome, source=DATASET_SOURCE
            )
        return ToolMessage(content=content, tool_call_id=tc_id), activity

    async def send_message(
        self, conversation: Conversation, content: str
    ) -> tuple[Message, Message]:
        """Resposta completa, consumindo o mesmo fluxo do streaming."""
        user_message = assistant_message = None
        async for event in self.stream_message(conversation, content):
            match event:
                case UserMessageCreated(message=message):
                    user_message = message
                case AssistantMessageCompleted(message=message):
                    assistant_message = message
        return user_message, assistant_message


def get_chat_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    registry: Annotated[ModelRegistry, Depends(get_model_registry)],
    tracer: Annotated[OITracer, Depends(get_tracer)],
    callbacks: Annotated[
        list[BaseCallbackHandler], Depends(get_llm_callbacks)
    ],
    agent_metrics: Annotated[AgentMetrics, Depends(get_agent_metrics)],
) -> ChatService:
    return ChatService(
        session, registry, tracer, callbacks, agent_metrics=agent_metrics
    )
