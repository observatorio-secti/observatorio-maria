import asyncio
import sqlite3
import time
from uuid import uuid4

import duckdb
import pytest

from observatorio_maria.catalog.introspection import SourceUnavailableError
from observatorio_maria.catalog.links import ResolvedLink
from observatorio_maria.models import (
    CatalogColumn,
    CatalogDataSource,
    CatalogEntity,
)
from observatorio_maria.query import federation
from observatorio_maria.query.errors import QueryValidationError
from observatorio_maria.query.execution import QueryTimeoutError
from observatorio_maria.query.federated_validator import (
    CoverageQuery,
    FederatedQuery,
    build_federated_schema,
    validate_federated_query,
)
from observatorio_maria.query.federation import (
    FederationLimits,
    execute_federated_query,
)


def extension_installed():
    connection = duckdb.connect(
        ':memory:',
        config={
            'autoinstall_known_extensions': 'false',
            'autoload_known_extensions': 'false',
        },
    )
    try:
        connection.execute('LOAD sqlite')
        connection.execute('LOAD postgres')
    except duckdb.Error:
        return False
    finally:
        connection.close()
    return True


integration = pytest.mark.skipif(
    not extension_installed(),
    reason=(
        'Extensões sqlite/postgres do DuckDB ausentes: '
        'rode task duckdb-extensions'
    ),
)


@pytest.fixture
def urls(tmp_path):
    fomento = tmp_path / 'fomento.db'
    simcc = tmp_path / 'simcc.db'
    with sqlite3.connect(fomento) as conn:
        conn.executescript(
            """
            CREATE TABLE pesquisadores (
                id INTEGER, lattes TEXT, modalidade TEXT
            );
            CREATE TABLE bolsas (
                pesquisador_id INTEGER, inicio DATE, fim DATE
            );
            INSERT INTO bolsas VALUES
                (1, '2023-03-01', '2024-02-28'), (2, '2023-03-01', NULL);
            INSERT INTO pesquisadores VALUES
                (1, 'L1', 'Doutorado'), (2, 'L2', 'Doutorado'),
                (3, 'L3', 'Mestrado'), (4, NULL, 'Mestrado');
            """
        )
    with sqlite3.connect(simcc) as conn:
        conn.executescript(
            """
            CREATE TABLE researcher (lattes_id TEXT, artigos INTEGER);
            INSERT INTO researcher VALUES ('L1', 5), ('L3', 2), ('L9', 7);
            CREATE TABLE artigos (lattes_id TEXT, ano INTEGER);
            INSERT INTO artigos VALUES
                ('L1', 2022), ('L1', 2023), ('L1', 2024), ('L1', 2025);
            """
        )
    return {
        'fomento': f'sqlite+aiosqlite:///{fomento}',
        'simcc': f'sqlite+aiosqlite:///{simcc}',
    }


JOIN = (
    'SELECT p.modalidade, SUM(r.artigos) AS artigos '
    'FROM fomento.main.pesquisadores p '
    'JOIN simcc.main.researcher r ON r.lattes_id = p.lattes '
    'GROUP BY p.modalidade ORDER BY p.modalidade'
)
COVERAGE = (
    'SELECT COUNT(DISTINCT p.lattes) AS total, '
    'COUNT(DISTINCT CASE WHEN p.lattes IN '
    '(SELECT lattes_id FROM simcc.main.researcher) THEN p.lattes END) '
    'AS found '
    'FROM fomento.main.pesquisadores p'
)


def query(sql=JOIN, coverage=COVERAGE):
    return FederatedQuery(
        sql=sql,
        sources=('fomento', 'simcc'),
        coverage=CoverageQuery(coverage, 'fomento', 'simcc'),
    )


@integration
async def test_join_and_aggregate_between_sources(urls):
    result = await execute_federated_query(query(), urls, FederationLimits())

    assert result.columns == ['modalidade', 'artigos']
    assert result.rows == [['Doutorado', 5], ['Mestrado', 2]]
    assert result.truncated is False
    assert result.coverage == {
        'available': True,
        'source': 'fomento',
        'target': 'simcc',
        'keys': 3,
        'found': 2,
    }


@integration
async def test_period_comparison_between_sources(urls):
    sql = (
        'SELECT COUNT(*) AS artigos FROM fomento.main.bolsas b '
        'JOIN fomento.main.pesquisadores p ON p.id = b.pesquisador_id '
        'JOIN simcc.main.artigos a ON a.lattes_id = p.lattes '
        'WHERE a.ano >= EXTRACT(YEAR FROM b.inicio) '
        'AND (b.fim IS NULL OR a.ano <= EXTRACT(YEAR FROM b.fim))'
    )

    result = await execute_federated_query(
        query(sql), urls, FederationLimits()
    )

    assert result.rows == [[2]]
    assert (result.coverage['keys'], result.coverage['found']) == (3, 2)


@integration
async def test_rows_are_truncated(urls):
    sql = 'SELECT id FROM fomento.main.pesquisadores ORDER BY id'

    result = await execute_federated_query(
        query(sql), urls, FederationLimits(max_rows=2)
    )

    assert result.rows == [[1], [2]]
    assert result.truncated is True


@integration
@pytest.mark.parametrize(
    'sql',
    [
        "SET memory_limit='4GB'",
        "SELECT * FROM read_csv('/etc/passwd')",
        "INSERT INTO fomento.main.pesquisadores VALUES (9, 'x', 'y')",
        'CREATE TABLE simcc.main.nova (a INTEGER)',
    ],
)
async def test_session_is_locked_and_sources_read_only(urls, sql):
    # O validador já recusa estas instruções; aqui o executor é a última
    # barreira. As origens são arquivos temporários.
    execution = federation._Execution(query(), urls, FederationLimits())
    connection = execution._connect()
    try:
        with pytest.raises(duckdb.Error):
            connection.execute(sql)
    finally:
        connection.close()


@integration
async def test_timeout_interrupts_query(urls):
    sql = 'SELECT COUNT(*) AS n FROM range(10000000000000) a, range(100000) b'

    started = time.monotonic()
    with pytest.raises(QueryTimeoutError):
        await execute_federated_query(
            query(sql), urls, FederationLimits(timeout_seconds=0.3)
        )

    assert time.monotonic() - started < 4  # noqa: PLR2004


@integration
async def test_memory_limit_gives_guidance(urls):
    sql = (
        'SELECT COUNT(*) AS n FROM (SELECT DISTINCT i, '
        'repeat(CAST(i AS TEXT), 50) FROM range(20000000) t(i))'
    )

    with pytest.raises(QueryValidationError, match='limite de memória'):
        await execute_federated_query(
            query(sql),
            urls,
            FederationLimits(memory_limit='32MB', timeout_seconds=30),
        )


@integration
async def test_third_query_waits_for_a_slot(urls, monkeypatch):
    running = 0
    peak = 0
    original = federation._Execution._execute

    def tracked(self):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        time.sleep(0.1)
        try:
            return original(self)
        finally:
            running -= 1

    monkeypatch.setattr(federation._Execution, '_execute', tracked)
    limits = FederationLimits(max_concurrent=2)

    await asyncio.gather(
        *(execute_federated_query(query(), urls, limits) for _ in range(3))
    )

    assert peak == 2  # noqa: PLR2004


@integration
async def test_unavailable_source_does_not_leak_url():
    secret = 'postgresql+psycopg://usuario:segredo@127.0.0.1:1/banco'

    with pytest.raises(SourceUnavailableError) as exc:
        await execute_federated_query(
            query(), {'fomento': secret}, FederationLimits()
        )

    assert 'segredo' not in str(exc.value)


@integration
async def test_coverage_failure_keeps_result(urls):
    result = await execute_federated_query(
        query(coverage='SELECT nao_existe FROM fomento.main.pesquisadores'),
        urls,
        FederationLimits(),
    )

    assert result.rows
    assert result.coverage['available'] is False


@integration
async def test_coverage_reason_when_not_flat(urls):
    plain = FederatedQuery(
        sql=JOIN, sources=('fomento', 'simcc'), coverage_reason='CTE'
    )

    result = await execute_federated_query(plain, urls, FederationLimits())

    assert result.coverage == {'available': False, 'reason': 'CTE'}


def test_attach_limits_postgres_connection():
    sql = federation._attach_statement(
        'simcc',
        "postgresql+psycopg://u:p'w@read_db:5432/simcc",
        15000,
    )

    assert 'statement_timeout=15000' in sql
    assert 'default_transaction_read_only=on' in sql
    assert "password=''p\\''w''" in sql
    assert '(TYPE postgres, READ_ONLY)' in sql


@integration
async def test_oda_federated_query_enforces_simcc_scope_and_coverage(
    tmp_path,
):
    oda_db = tmp_path / 'oda.db'
    simcc_db = tmp_path / 'simcc.db'
    with sqlite3.connect(oda_db) as conn:
        conn.executescript(
            """
            CREATE TABLE instituicao (id TEXT, sigla TEXT, nome TEXT);
            CREATE TABLE grupo_pesquisa (id TEXT, nome TEXT, situacao TEXT);
            CREATE TABLE grupo_pesquisa_instituicao (
                grupo_id TEXT, instituicao_id TEXT, tipo_relacao TEXT,
                unidade TEXT
            );
            CREATE TABLE pesquisador (id TEXT, nome TEXT, lattes_id TEXT);
            CREATE TABLE membro_grupo (grupo_id TEXT, pesquisador_id TEXT);
            INSERT INTO instituicao VALUES
                ('i1', 'UNEB', 'Universidade do Estado da Bahia'),
                ('i2', 'OUTRA', 'Outra Universidade');
            INSERT INTO grupo_pesquisa VALUES
                ('g1', 'NPAI', 'certificado'),
                ('g2', 'Externo', 'certificado'),
                ('g3', 'Parceiro', 'certificado');
            INSERT INTO grupo_pesquisa_instituicao
                (grupo_id,instituicao_id,tipo_relacao) VALUES
                ('g1', 'i1', 'sede'),
                ('g2', 'i2', 'sede'),
                ('g3', 'i2', 'sede'),
                ('g3', 'i1', 'parceira');
            INSERT INTO pesquisador VALUES
                ('p1', 'Ana SIMCC', 'L1'),
                ('p2', 'Beto Externo', 'L2'),
                ('p3', 'Cris Parceira', 'L3');
            INSERT INTO membro_grupo VALUES
                ('g1', 'p1'), ('g2', 'p2'), ('g3', 'p3');
            """
        )
    with sqlite3.connect(simcc_db) as conn:
        conn.executescript(
            """
            CREATE TABLE researcher (lattes_id TEXT, artigos INTEGER);
            INSERT INTO researcher VALUES ('L1', 8), ('L2', 9), ('L3', 10);
            """
        )

    def make_entity(source, name, *cols):
        ent = CatalogEntity(
            datasource_id=source,
            schema_name='main',
            name=name,
            visible=True,
            queryable=True,
            present=True,
        )
        ent.columns = [
            CatalogColumn(
                entity_id=ent.id, name=c, visible=True, present=True
            )
            for c in cols
        ]
        return ent

    schema = build_federated_schema(
        [
            (
                CatalogDataSource(
                    id='oda',
                    name='ODA',
                    connection_env='ODA_DATABASE_URL',
                    schemas=['main'],
                ),
                [
                    make_entity('oda', 'instituicao', 'id', 'sigla', 'nome'),
                    make_entity(
                        'oda', 'grupo_pesquisa', 'id', 'nome', 'situacao'
                    ),
                    make_entity(
                        'oda',
                        'grupo_pesquisa_instituicao',
                        'grupo_id',
                        'instituicao_id',
                        'tipo_relacao',
                        'unidade',
                    ),
                    make_entity(
                        'oda', 'pesquisador', 'id', 'nome', 'lattes_id'
                    ),
                    make_entity(
                        'oda', 'membro_grupo', 'grupo_id', 'pesquisador_id'
                    ),
                ],
            ),
            (
                CatalogDataSource(
                    id='simcc',
                    name='Simcc',
                    connection_env='SIMCC_DATABASE_URL',
                    schemas=['main'],
                ),
                [make_entity('simcc', 'researcher', 'lattes_id', 'artigos')],
            ),
        ],
        [
            ResolvedLink(
                id=uuid4(),
                from_datasource_id='oda',
                from_entity='main.pesquisador',
                from_column='lattes_id',
                to_datasource_id='simcc',
                to_entity='main.researcher',
                to_column='lattes_id',
                description=None,
                enabled=True,
                active=True,
            )
        ],
    )

    validated = validate_federated_query(
        'SELECT gp.nome, p.nome AS pesquisador, r.artigos '
        'FROM oda.main.grupo_pesquisa gp '
        'JOIN oda.main.membro_grupo mg ON mg.grupo_id = gp.id '
        'JOIN oda.main.pesquisador p ON p.id = mg.pesquisador_id '
        'JOIN simcc.main.researcher r ON r.lattes_id = p.lattes_id '
        'ORDER BY gp.nome',
        schema,
    )
    result = await execute_federated_query(
        validated,
        {
            'oda': f'sqlite+aiosqlite:///{oda_db}',
            'simcc': f'sqlite+aiosqlite:///{simcc_db}',
        },
        FederationLimits(),
    )

    assert result.rows == [['NPAI', 'Ana SIMCC', 8]]
    assert result.coverage == {
        'available': True,
        'source': 'oda',
        'target': 'simcc',
        'keys': 1,
        'found': 1,
    }
