"""Hidratação somente leitura de cards estruturados (fallback mínimo)."""

import re
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.exc import DBAPIError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from observatorio_maria.catalog.introspection import SourceUnavailableError
from observatorio_maria.query.row_scope import (
    oda_eligible_group_sql,
    oda_eligible_institution_link_sql,
)
from observatorio_maria.query.sanitization import sanitize_untrusted_text
from observatorio_maria.schemas import (
    GraduateProgramCard,
    ProductionCard,
    ResearcherAffiliation,
    ResearcherCard,
    ResearchGroupCard,
)

MAX_CARDS = 20

RESEARCHER_ID_COLUMNS = ('id', 'researcher_id', 'lattes_id', 'lattes')
PRODUCTION_ID_COLUMNS = (
    'id',
    'canonical_id',
    'production_id',
    'bibliographic_production_id',
)
RESEARCH_GROUP_ID_COLUMNS = ('id', 'grupo_id', 'group_id', 'dgp_id')
GRADUATE_PROGRAM_ID_COLUMNS = ('graduate_program_id', 'id', 'code')

_BIBLIOGRAPHIC_TYPE_MAP: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (('CHAPTER', 'CAPITULO'), 'book_chapter', 'Capítulo de Livro'),
    (('BOOK', 'LIVRO'), 'book', 'Livro'),
    (('EVENT', 'TRABALHO'), 'event_work', 'Trabalho em Evento'),
    (
        ('MAGAZINE', 'NEWSPAPER', 'JORNAL', 'REVISTA'),
        'magazine_text',
        'Texto em Jornal ou Revista',
    ),
    (('REPORT', 'RELATORIO'), 'report', 'Relatório de Pesquisa'),
    (('GUIDANCE', 'ORIENTACAO'), 'guidance', 'Orientação'),
)

_CANONICAL_PRODUCTION_VIEWS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        'mv_canonical_articles',
        'title',
        'year',
        'article',
        'Artigo em Periódico',
    ),
    ('mv_canonical_books', 'title', 'year', 'book', 'Livro'),
    (
        'mv_canonical_book_chapters',
        'title',
        'year',
        'book_chapter',
        'Capítulo de Livro',
    ),
    ('mv_canonical_patents', 'title', 'development_year', 'patent', 'Patente'),
    ('mv_canonical_software', 'title', 'year', 'software', 'Software'),
    (
        'mv_canonical_events',
        'title',
        'year',
        'event',
        'Participação em Evento',
    ),
    (
        'mv_canonical_research_projects',
        'title',
        'start_year',
        'research_project',
        'Projeto de Pesquisa',
    ),
)


def _clean_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def _clean_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        if isinstance(val, (int, float)):
            return int(val)
        s = str(val).strip()
        if re.match(r'^\d{4}$', s):
            return int(s)
        m = re.match(r'^(\d{4})', s)
        if m:
            return int(m.group(1))
        return int(float(s))
    except (ValueError, TypeError):
        return None


def _dedup_clean_ids(identifiers: list[str]) -> list[str]:
    clean_ids: list[str] = []
    for item in identifiers:
        s = _clean_str(item)
        if s and s not in clean_ids:
            clean_ids.append(s)
        if len(clean_ids) >= MAX_CARDS:
            break
    return clean_ids


def _sanitize_optional(val: Any) -> str | None:
    cleaned = _clean_str(val)
    return sanitize_untrusted_text(cleaned) if cleaned else None


def _classify_bibliographic_type(raw_type: str | None) -> tuple[str, str]:
    raw_upper = (raw_type or '').upper()
    for tokens, prod_type, label in _BIBLIOGRAPHIC_TYPE_MAP:
        if any(token in raw_upper for token in tokens):
            return prod_type, label
    return 'article', 'Artigo em Periódico'


# --- Pesquisadores (Simcc) ---------------------------------------------------


async def _fetch_researcher_records(
    conn: Any, prefix: str, ids: list[str]
) -> list[dict[str, Any]]:
    try:
        sql = text(
            f'''
            SELECT
                CAST(r.id AS TEXT) AS id,
                r.name,
                CAST(r.lattes_id AS TEXT) AS lattes_id
            FROM {prefix}researcher r
            WHERE CAST(r.id AS TEXT) IN :ids
               OR CAST(r.lattes_id AS TEXT) IN :ids
            '''
        ).bindparams(bindparam('ids', expanding=True))
        cursor = await conn.execute(sql, {'ids': ids})
        return [dict(row) for row in cursor.mappings().all()]
    except (OperationalError, DBAPIError, SQLAlchemyError):
        return []


async def _fetch_affiliations(
    conn: Any, prefix: str, rids: list[str], target: dict[str, dict[str, Any]]
) -> None:
    queries = [
        f'''
        SELECT
            CAST(ri.researcher_id AS TEXT) AS researcher_id,
            CAST(i.id AS TEXT) AS institution_id,
            i.name AS institution_name,
            i.acronym AS institution_acronym,
            c.name AS city_name
        FROM {prefix}researcher_institution ri
        LEFT JOIN {prefix}institution i ON i.id = ri.institution_id
        LEFT JOIN {prefix}city c ON c.id = i.city_id
        WHERE CAST(ri.researcher_id AS TEXT) IN :rids
        ''',
        f'''
        SELECT
            CAST(ri.researcher_id AS TEXT) AS researcher_id,
            CAST(i.id AS TEXT) AS institution_id,
            i.name AS institution_name,
            i.acronym AS institution_acronym
        FROM {prefix}researcher_institution ri
        LEFT JOIN {prefix}institution i ON i.id = ri.institution_id
        WHERE CAST(ri.researcher_id AS TEXT) IN :rids
        ''',
    ]
    for q_sql in queries:
        try:
            stmt = text(q_sql).bindparams(bindparam('rids', expanding=True))
            cursor = await conn.execute(stmt, {'rids': rids})
            for row in cursor.mappings().all():
                rid = str(row['researcher_id'])
                if rid not in target:
                    continue
                name = _sanitize_optional(row.get('institution_name'))
                acronym = _sanitize_optional(row.get('institution_acronym'))
                if name or acronym:
                    target[rid]['affiliations'].append(
                        ResearcherAffiliation(
                            institution_id=_clean_str(
                                row.get('institution_id')
                            ),
                            institution_name=name,
                            institution_acronym=acronym,
                            city_name=_sanitize_optional(row.get('city_name')),
                        )
                    )
            return
        except (OperationalError, DBAPIError, SQLAlchemyError):
            continue


async def hydrate_researchers(
    engine: AsyncEngine,
    schema: str,
    identifiers: list[str],
) -> list[ResearcherCard]:
    """Hidrata até MAX_CARDS pesquisadores com contrato mínimo de fallback."""
    clean_ids = _dedup_clean_ids(identifiers)
    if not clean_ids:
        return []

    backend = engine.url.get_backend_name()
    prefix = f'"{schema}".' if backend == 'postgresql' and schema else ''

    target: dict[str, dict[str, Any]] = {}
    lattes_map: dict[str, str] = {}

    async with engine.connect() as conn:
        rows = await _fetch_researcher_records(conn, prefix, clean_ids)
        for row in rows:
            rid = str(row['id'])
            name = _sanitize_optional(row.get('name'))
            if not name:
                continue
            target[rid] = {'id': rid, 'name': name, 'affiliations': []}
            lid = _clean_str(row.get('lattes_id'))
            if lid:
                lattes_map[lid] = rid

        rids = list(target.keys())
        if not rids:
            return []

        await _fetch_affiliations(conn, prefix, rids, target)

    ordered: list[ResearcherCard] = []
    seen: set[str] = set()
    for ident in clean_ids:
        rid = ident if ident in target else lattes_map.get(ident)
        if not rid or rid in seen:
            continue
        seen.add(rid)
        entry = target[rid]
        ordered.append(
            ResearcherCard(
                id=entry['id'],
                name=entry['name'],
                affiliations=entry['affiliations'],
            )
        )

    return ordered


# --- Produções (Simcc) -------------------------------------------------------


async def _fetch_bibliographic(
    conn: Any,
    prefix: str,
    ids: list[str],
    prods_map: dict[str, ProductionCard],
) -> None:
    try:
        sql = text(
            f'''
            SELECT
                CAST(bp.id AS TEXT) AS id,
                bp.title,
                bp.type,
                bp.year_
            FROM {prefix}bibliographic_production bp
            WHERE CAST(bp.id AS TEXT) IN :ids
            '''
        ).bindparams(bindparam('ids', expanding=True))
        cursor = await conn.execute(sql, {'ids': ids})
        for row in cursor.mappings().all():
            pid = str(row['id'])
            if pid in prods_map:
                continue
            title = _sanitize_optional(row.get('title'))
            if not title:
                continue
            p_type, lbl = _classify_bibliographic_type(
                _clean_str(row.get('type'))
            )
            prods_map[pid] = ProductionCard(
                id=pid,
                title=title,
                type=p_type,  # type: ignore[arg-type]
                type_label=lbl,
                year=_clean_int(row.get('year_')),
            )
    except (OperationalError, DBAPIError, SQLAlchemyError):
        pass


async def _fetch_simple_production_table(  # noqa: PLR0913
    conn: Any,
    prefix: str,
    ids: list[str],
    prods_map: dict[str, ProductionCard],
    *,
    table: str,
    id_col: str,
    title_col: str,
    year_sql: str,
    prod_type: str,
    type_label: str,
) -> None:
    """Consulta uma tabela de produções e adiciona apenas o fallback mínimo."""
    try:
        sql = text(
            f'''
            SELECT
                CAST(t.{id_col} AS TEXT) AS id,
                t.{title_col} AS title,
                {year_sql} AS prod_year
            FROM {prefix}{table} t
            WHERE CAST(t.{id_col} AS TEXT) IN :ids
            '''
        ).bindparams(bindparam('ids', expanding=True))
        cursor = await conn.execute(sql, {'ids': ids})
        for row in cursor.mappings().all():
            pid = str(row['id'])
            if pid in prods_map:
                continue
            title = _sanitize_optional(row.get('title'))
            if not title:
                continue
            prods_map[pid] = ProductionCard(
                id=pid,
                title=title,
                type=prod_type,  # type: ignore[arg-type]
                type_label=type_label,
                year=_clean_int(row.get('prod_year')),
            )
    except (OperationalError, DBAPIError, SQLAlchemyError):
        pass


async def _fetch_canonical_views(
    conn: Any,
    prefix: str,
    ids: list[str],
    prods_map: dict[str, ProductionCard],
) -> None:
    for view, title_col, year_col, prod_type, label in (
        _CANONICAL_PRODUCTION_VIEWS
    ):
        missing = [i for i in ids if i not in prods_map]
        if not missing:
            break
        await _fetch_simple_production_table(
            conn,
            prefix,
            missing,
            prods_map,
            table=view,
            id_col='canonical_id',
            title_col=title_col,
            year_sql=f't.{year_col}',
            prod_type=prod_type,
            type_label=label,
        )


async def hydrate_productions(
    engine: AsyncEngine,
    schema: str,
    identifiers: list[str],
) -> list[ProductionCard]:
    """Hidrata até MAX_CARDS produções com contrato mínimo de fallback."""
    clean_ids = _dedup_clean_ids(identifiers)
    if not clean_ids:
        return []

    backend = engine.url.get_backend_name()
    prefix = f'"{schema}".' if backend == 'postgresql' and schema else ''

    prods_map: dict[str, ProductionCard] = {}

    async with engine.connect() as conn:
        await _fetch_bibliographic(conn, prefix, clean_ids, prods_map)
        await _fetch_simple_production_table(
            conn,
            prefix,
            clean_ids,
            prods_map,
            table='patent',
            id_col='id',
            title_col='title',
            year_sql='COALESCE(t.development_year, t.deposit_date)',
            prod_type='patent',
            type_label='Patente',
        )
        await _fetch_simple_production_table(
            conn,
            prefix,
            clean_ids,
            prods_map,
            table='software',
            id_col='id',
            title_col='title',
            year_sql='t.year',
            prod_type='software',
            type_label='Software',
        )
        await _fetch_simple_production_table(
            conn,
            prefix,
            clean_ids,
            prods_map,
            table='participation_events',
            id_col='id',
            title_col='title',
            year_sql='t.year',
            prod_type='event',
            type_label='Participação em Evento',
        )
        await _fetch_simple_production_table(
            conn,
            prefix,
            clean_ids,
            prods_map,
            table='research_project',
            id_col='id',
            title_col='project_name',
            year_sql='t.start_year',
            prod_type='research_project',
            type_label='Projeto de Pesquisa',
        )
        await _fetch_simple_production_table(
            conn,
            prefix,
            clean_ids,
            prods_map,
            table='brand',
            id_col='id',
            title_col='title',
            year_sql='t.year',
            prod_type='brand',
            type_label='Marca',
        )

        missing = [i for i in clean_ids if i not in prods_map]
        if missing:
            await _fetch_canonical_views(conn, prefix, missing, prods_map)

    ordered: list[ProductionCard] = []
    seen: set[str] = set()
    for ident in clean_ids:
        if ident in prods_map and ident not in seen:
            seen.add(ident)
            ordered.append(prods_map[ident])

    return ordered


# --- Grupos de pesquisa (ODA · SIMCC) ----------------------------------------


async def _fetch_group_records(
    conn: Any, prefix: str, ids: list[str]
) -> list[dict[str, Any]]:
    scope_sql = oda_eligible_group_sql('gp', prefix, portable=True)
    queries = [
        f'''
        SELECT
            CAST(gp.id AS TEXT) AS id,
            CAST(gp.dgp_id AS TEXT) AS dgp_id,
            gp.nome
        FROM {prefix}grupo_pesquisa gp
        WHERE (
            CAST(gp.id AS TEXT) IN :ids OR CAST(gp.dgp_id AS TEXT) IN :ids
        )
        AND {scope_sql}
        ''',
        f'''
        SELECT
            CAST(gp.id AS TEXT) AS id,
            gp.nome
        FROM {prefix}grupo_pesquisa gp
        WHERE CAST(gp.id AS TEXT) IN :ids
        AND {scope_sql}
        ''',
    ]
    last_error = None
    for q_sql in queries:
        try:
            stmt = text(q_sql).bindparams(bindparam('ids', expanding=True))
            cursor = await conn.execute(stmt, {'ids': ids})
            return [dict(row) for row in cursor.mappings().all()]
        except (OperationalError, DBAPIError, SQLAlchemyError) as exc:
            last_error = exc
            # Encerra a transação de leitura abortada antes do fallback.
            await conn.rollback()
    raise SourceUnavailableError(
        'Não foi possível consultar os grupos ODA.'
    ) from last_error


async def _fetch_group_institutions(
    conn: Any, prefix: str, gids: list[str], target: dict[str, dict[str, Any]]
) -> None:
    link_filter = oda_eligible_institution_link_sql(
        'gpi', 'i', portable=True
    )
    try:
        sql = text(
            f'''
            SELECT
                CAST(gpi.grupo_id AS TEXT) AS grupo_id,
                i.sigla AS institution_acronym,
                i.nome AS institution_name
            FROM {prefix}grupo_pesquisa_instituicao gpi
            JOIN {prefix}instituicao i ON i.id = gpi.instituicao_id
            WHERE CAST(gpi.grupo_id AS TEXT) IN :gids
            AND ({link_filter})
            '''
        ).bindparams(bindparam('gids', expanding=True))
        cursor = await conn.execute(sql, {'gids': gids})
        for row in cursor.mappings().all():
            gid = str(row['grupo_id'])
            if (
                gid not in target
                or target[gid]['institution_label'] is not None
            ):
                continue
            target[gid]['institution_label'] = _sanitize_optional(
                row.get('institution_acronym')
            ) or _sanitize_optional(row.get('institution_name'))
    except (OperationalError, DBAPIError, SQLAlchemyError):
        pass


async def hydrate_research_groups(
    engine: AsyncEngine,
    schema: str,
    identifiers: list[str],
) -> list[ResearchGroupCard]:
    """Hidrata até MAX_CARDS grupos de pesquisa do ODA no recorte SIMCC."""
    clean_ids = _dedup_clean_ids(identifiers)
    if not clean_ids:
        return []

    backend = engine.url.get_backend_name()
    prefix = f'"{schema}".' if backend == 'postgresql' and schema else ''

    target: dict[str, dict[str, Any]] = {}
    dgp_map: dict[str, str] = {}

    async with engine.connect() as conn:
        rows = await _fetch_group_records(conn, prefix, clean_ids)
        for row in rows:
            gid = str(row['id'])
            dgp_id = _clean_str(row.get('dgp_id'))
            name = _sanitize_optional(row.get('nome'))
            if not name:
                continue
            target[gid] = {'id': gid, 'name': name, 'institution_label': None}
            if dgp_id:
                dgp_map[dgp_id] = gid

        gids = list(target.keys())
        if not gids:
            return []

        await _fetch_group_institutions(conn, prefix, gids, target)

    ordered: list[ResearchGroupCard] = []
    seen: set[str] = set()
    for ident in clean_ids:
        gid = ident if ident in target else dgp_map.get(ident)
        if not gid or gid in seen:
            continue
        seen.add(gid)
        data = target[gid]
        ordered.append(
            ResearchGroupCard(
                id=data['id'],
                name=data['name'],
                institution_label=data['institution_label'],
            )
        )

    return ordered


# --- Programas de pós-graduação (Simcc) --------------------------------------


async def _fetch_program_records(
    conn: Any, prefix: str, ids: list[str]
) -> list[dict[str, Any]]:
    queries = [
        f'''
        SELECT
            CAST(gp.graduate_program_id AS TEXT) AS id,
            CAST(gp.code AS TEXT) AS code,
            gp.name,
            gp.acronym,
            i.acronym AS institution_acronym,
            i.name AS institution_name
        FROM {prefix}graduate_program gp
        LEFT JOIN {prefix}institution i ON i.id = gp.institution_id
        WHERE CAST(gp.graduate_program_id AS TEXT) IN :ids
           OR CAST(gp.code AS TEXT) IN :ids
        ''',
        f'''
        SELECT
            CAST(gp.graduate_program_id AS TEXT) AS id,
            CAST(gp.code AS TEXT) AS code,
            gp.name,
            gp.acronym
        FROM {prefix}graduate_program gp
        WHERE CAST(gp.graduate_program_id AS TEXT) IN :ids
           OR CAST(gp.code AS TEXT) IN :ids
        ''',
        f'''
        SELECT
            CAST(gp.graduate_program_id AS TEXT) AS id,
            gp.name,
            gp.acronym
        FROM {prefix}graduate_program gp
        WHERE CAST(gp.graduate_program_id AS TEXT) IN :ids
        ''',
    ]
    for q_sql in queries:
        try:
            stmt = text(q_sql).bindparams(bindparam('ids', expanding=True))
            cursor = await conn.execute(stmt, {'ids': ids})
            return [dict(row) for row in cursor.mappings().all()]
        except (OperationalError, DBAPIError, SQLAlchemyError):
            continue
    return []


def _program_record_entry(row: dict[str, Any]) -> dict[str, Any] | None:
    name = _sanitize_optional(row.get('name'))
    if not name:
        return None
    inst_label = _sanitize_optional(
        row.get('institution_acronym')
    ) or _sanitize_optional(row.get('institution_name'))
    return {
        'id': str(row['id']),
        'code': _clean_str(row.get('code')),
        'name': name,
        'acronym': _sanitize_optional(row.get('acronym')),
        'institution_label': inst_label,
    }


async def hydrate_graduate_programs(
    engine: AsyncEngine,
    schema: str,
    identifiers: list[str],
) -> list[GraduateProgramCard]:
    """Hidrata até MAX_CARDS programas de pós-graduação do Simcc."""
    clean_ids = _dedup_clean_ids(identifiers)
    if not clean_ids:
        return []

    backend = engine.url.get_backend_name()
    prefix = f'"{schema}".' if backend == 'postgresql' and schema else ''

    target: dict[str, dict[str, Any]] = {}
    code_map: dict[str, str] = {}

    async with engine.connect() as conn:
        for row in await _fetch_program_records(conn, prefix, clean_ids):
            entry = _program_record_entry(row)
            if not entry:
                continue
            target[entry['id']] = entry
            if entry['code']:
                code_map[entry['code']] = entry['id']

    ordered: list[GraduateProgramCard] = []
    seen: set[str] = set()
    for ident in clean_ids:
        pid = ident if ident in target else code_map.get(ident)
        if not pid or pid in seen:
            continue
        seen.add(pid)
        data = target[pid]
        ordered.append(
            GraduateProgramCard(
                id=data['id'],
                name=data['name'],
                acronym=data['acronym'],
                institution_label=data['institution_label'],
            )
        )

    return ordered
