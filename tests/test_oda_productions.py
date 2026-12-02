"""Produções e evidências temáticas ODA com origem SQLite isolada."""

import asyncio
import sqlite3
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from observatorio_maria.catalog.sync import load_entities
from observatorio_maria.catalog.yaml_io import load_catalog_file, seed_catalog
from observatorio_maria.llm.prompts import TOOL_RULES_PROMPT
from observatorio_maria.models import CatalogDataSource
from observatorio_maria.query.errors import QueryValidationError
from observatorio_maria.query.execution import ResultStore
from observatorio_maria.query.federated_validator import (
    validate_federated_query,
)
from observatorio_maria.query.tool import QueryRunner
from observatorio_maria.query.validator import validate_query
from tests import test_oda_scope as scope_tests
from tests.oda_helpers import federated_oda_schema


@pytest.fixture
def oda_origin():
    origin = scope_tests.OdaScopeTests()
    origin.setUp()
    origin.db.executescript("""
        UPDATE public.grupo_pesquisa SET dgp_id='123456' WHERE id='g1';
        INSERT INTO public.pesquisador(id,nome,lattes_id) VALUES
            ('p3','Pessoa da educação','0000000000000003'),
            ('p4','Pessoa de temas separados','0000000000000004');
        INSERT INTO public.membro_grupo(grupo_id,pesquisador_id) VALUES
            ('g1','p3'), ('g1','p4'), ('g3','p2');
        INSERT INTO public.producao(id,titulo,resumo,ano,doi) VALUES
            ('w1','Robótica educacional',NULL,2025,'10.1234/compartilhado'),
            ('w2','ROBÓTICA NA EDUCAÇÃO',NULL,2024,NULL),
            ('w3','Robótica industrial','Automação industrial',2025,NULL),
            ('w4','Educação básica',NULL,2025,NULL),
            ('w5','Robótica pedagógica externa',NULL,2025,NULL),
            ('w6','Robótica pedagógica sem autor',NULL,2025,NULL),
            ('w7','Objeto de aprendizagem','Robótica pedagógica',2025,NULL);
        INSERT INTO public.producao_pesquisador
            (producao_id,pesquisador_id,ordem_autoria) VALUES
            ('w1','p1',1), ('w1','p2',2), ('w2','p3',1),
            ('w3','p4',1), ('w4','p4',1), ('w5','p2',1), ('w7','p3',1);
        INSERT INTO public.linha_pesquisa(id,grupo_id,titulo,objetivo) VALUES
            ('l3','g1','Robótica na educação',NULL),
            ('l4','g1','Objetos de aprendizagem','Robótica pedagógica'),
            ('l5','g1','Robótica industrial',NULL),
            ('l6','g1','Educação básica',NULL),
            ('l7','g2','Robótica educacional externa',NULL);
        INSERT INTO public.membro_linha_pesquisa
            (linha_pesquisa_id,pesquisador_id) VALUES
            ('l3','p1'), ('l4','p3'), ('l5','p4'), ('l6','p4'), ('l7','p2');
    """)
    try:
        yield origin
    finally:
        origin.doCleanups()


def thematic_example(fragment):
    document = load_catalog_file(Path('catalog/oda.yaml'))
    return next(
        example.sql
        for example in document.datasource.examples
        if fragment in example.question
    )


@pytest.mark.parametrize(
    'alias', ['pr', '_scope', 'scope_author', 'scope_work_ids', 'Trabalho']
)
def test_productions_are_scoped_even_without_author_join(oda_origin, alias):
    rows = oda_origin.query(
        f'SELECT "{alias}".id FROM public.producao AS "{alias}" ORDER BY 1'
    )
    assert rows == [('w1',), ('w2',), ('w3',), ('w4',), ('w7',)]


def test_shared_production_does_not_expose_external_author(oda_origin):
    rows = oda_origin.query(
        'SELECT pp.producao_id,pp.pesquisador_id '
        'FROM public.producao_pesquisador pp ORDER BY 1,2'
    )
    assert rows == [
        ('w1', 'p1'),
        ('w2', 'p3'),
        ('w3', 'p4'),
        ('w4', 'p4'),
        ('w7', 'p3'),
    ]


def test_cte_union_and_authorship_count_keep_scope(oda_origin):
    rows = oda_origin.query(
        'WITH scope_work_ids AS (SELECT id FROM public.producao) '
        'SELECT id FROM scope_work_ids UNION SELECT producao_id '
        'FROM public.producao_pesquisador ORDER BY 1'
    )
    assert rows == [('w1',), ('w2',), ('w3',), ('w4',), ('w7',)]
    assert oda_origin.query(
        'SELECT COUNT(*) FROM public.producao_pesquisador '
        "WHERE producao_id='w1'"
    ) == [(1,)]


def test_two_simcc_coauthors_do_not_duplicate_work_total(oda_origin):
    oda_origin.db.execute(
        'INSERT INTO public.producao_pesquisador '
        "(producao_id,pesquisador_id) VALUES ('w1','p3')"
    )
    assert oda_origin.query(
        'SELECT COUNT(DISTINCT pr.id),COUNT(pp.pesquisador_id) '
        'FROM public.producao pr JOIN public.producao_pesquisador pp '
        "ON pp.producao_id=pr.id WHERE pr.id='w1'"
    ) == [(1, 2)]


def test_line_theme_accepts_variants_and_requires_same_line(oda_origin):
    rows = oda_origin.query(thematic_example('pelas linhas'))
    assert [(r[0], r[2], r[4]) for r in rows] == [
        ('Pessoa da educação', 'NPAI', 'Objetos de aprendizagem'),
        ('Pessoa do grupo', 'NPAI', 'Robótica na educação'),
    ]


def test_production_theme_accepts_abstract_and_excludes_split_topics(
    oda_origin,
):
    sql = thematic_example('Quais produções').replace(
        "p.lattes_id = '0000000000000001' AND ", ''
    )
    rows = oda_origin.query(sql)
    assert {(r[0], r[4]) for r in rows} == {
        ('Pessoa do grupo', 'Robótica educacional'),
        ('Pessoa da educação', 'ROBÓTICA NA EDUCAÇÃO'),
        ('Pessoa da educação', 'Objeto de aprendizagem'),
    }
    assert all(r[2] == 'NPAI' for r in rows)


def test_group_membership_alone_is_not_individual_line_evidence(oda_origin):
    oda_origin.db.execute(
        "DELETE FROM public.membro_linha_pesquisa WHERE pesquisador_id='p1'"
    )
    rows = oda_origin.query(thematic_example('pelas linhas'))
    assert [r[0] for r in rows] == ['Pessoa da educação']


def test_line_evidence_requires_membership_in_that_same_group(oda_origin):
    oda_origin.db.executescript("""
        INSERT INTO public.membro_grupo(grupo_id,pesquisador_id)
            VALUES ('g6','p2');
        INSERT INTO public.membro_linha_pesquisa
            (linha_pesquisa_id,pesquisador_id) VALUES ('l3','p2');
    """)
    rows = oda_origin.query(thematic_example('pelas linhas'))
    assert 'Pessoa externa' not in [r[0] for r in rows]


def test_all_catalog_examples_validate_and_execute(oda_origin):
    document = load_catalog_file(Path('catalog/oda.yaml'))
    for example in document.datasource.examples:
        oda_origin.query(example.sql)


@pytest.mark.parametrize(
    'sql',
    [
        'DELETE FROM public.producao',
        "UPDATE public.producao SET titulo='Outro'",
        'SELECT criado_em FROM public.producao',
        'SELECT busca_textual FROM public.producao',
        'SELECT id FROM public.producao_grupo_revisao',
    ],
)
def test_release_does_not_expose_writes_or_internal_metadata(oda_origin, sql):
    with pytest.raises(QueryValidationError):
        validate_query(sql, oda_origin.schema)


def test_other_sources_do_not_receive_production_scope(oda_origin):
    compiled = validate_query(
        'SELECT id FROM public.producao',
        replace(oda_origin.schema, datasource_id='other'),
    )
    assert 'scope_author' not in compiled


def test_oda_productions_present_query_results_without_simcc():
    runner = object.__new__(QueryRunner)
    runner.result_store = ResultStore()
    runner.pending_blocks = []
    runner.session = AsyncMock()
    result = runner.result_store.add(
        'oda',
        '',
        ['id', 'titulo', 'doi', 'dgp_id'],
        [['uuid-oda', 'Robótica na educação', None, '123456']],
        truncated=False,
    )
    response = asyncio.run(runner.show_productions(result.result_id))
    assert response['status'] == 'ok'
    runner.session.get.assert_not_called()
    block = runner.pending_blocks[0]
    assert block['type'] == 'table'
    assert block['rows'] == [
        {'titulo': 'Robótica na educação', 'doi': None, 'dgp_id': '123456'}
    ]


def test_prompt_distinguishes_oda_relationships_from_simcc_ranking():
    assert 'para explicar relações entre pesquisadores, grupos' in (
        TOOL_RULES_PROMPT
    )
    assert 'pesquisa apenas o Simcc e não comprova vínculos DGP' in (
        TOOL_RULES_PROMPT
    )
    instructions = load_catalog_file(
        Path('catalog/oda.yaml')
    ).datasource.instructions
    assert 'produção confirmada' in TOOL_RULES_PROMPT
    assert 'exceções ODA à preferência geral por cards' in TOOL_RULES_PROMPT
    assert 'mesma evidência' in instructions
    assert 'não é automaticamente produção do grupo' in instructions


async def test_seed_adds_productions_without_overwriting_editorial(session):
    document = load_catalog_file(Path('catalog/oda.yaml'))
    previous = document.model_copy(deep=True)
    previous.entities = [
        e
        for e in previous.entities
        if e.name not in {'producao', 'producao_pesquisador'}
    ]
    previous.relationships = [
        r
        for r in previous.relationships
        if not r.from_.startswith('producao_pesquisador.')
    ]
    await seed_catalog(session, previous)
    datasource = await session.get(CatalogDataSource, 'oda')
    datasource.instructions = 'Instruções personalizadas da equipe'
    entities = await load_entities(session, 'oda')
    group = next(e for e in entities if e.name == 'grupo_pesquisa')
    group.queryable = False
    await session.commit()

    report = await seed_catalog(session, document)
    assert (report.entities, report.relationships) == (2, 2)
    entities = await load_entities(session, 'oda')
    works = next(e for e in entities if e.name == 'producao')
    assert works.visible
    assert works.queryable
    assert not works.present
    assert not group.queryable
    assert datasource.instructions == 'Instruções personalizadas da equipe'
    report = await seed_catalog(session, document)
    assert (report.entities, report.columns, report.relationships) == (0, 0, 0)


@pytest.mark.parametrize(
    ('columns', 'values', 'id_column', 'expected'),
    [
        (
            ['ID', 'titulo'],
            ['uuid-oda', 'Trabalho'],
            None,
            {'titulo': 'Trabalho'},
        ),
        (
            ['chave', 'titulo'],
            ['uuid-oda', 'Trabalho'],
            'chave',
            {'titulo': 'Trabalho'},
        ),
        (
            ['PESQUISADOR_ID', 'LATTES_ID', 'nome'],
            ['uuid-oda', '0000000000000001', 'Pessoa'],
            None,
            {'LATTES_ID': '0000000000000001', 'nome': 'Pessoa'},
        ),
    ],
)
@pytest.mark.parametrize('method', ['show_productions', 'show_researchers'])
async def test_oda_table_hides_identifier_aliases(
    columns,
    values,
    id_column,
    expected,
    method,
):
    runner = object.__new__(QueryRunner)
    runner.result_store = ResultStore()
    runner.pending_blocks = []
    runner.session = AsyncMock()
    result = runner.result_store.add(
        'oda',
        '',
        columns,
        [values],
        truncated=False,
    )
    response = await getattr(runner, method)(
        result.result_id, id_column=id_column
    )
    assert response['status'] == 'ok'
    assert runner.pending_blocks[0]['rows'] == [expected]
    runner.session.get.assert_not_called()


async def test_oda_card_error_hides_details_in_response_and_logs(
    monkeypatch,
    caplog,
):
    runner = object.__new__(QueryRunner)
    runner.result_store = ResultStore()
    runner.pending_blocks = []
    runner.session = AsyncMock()
    runner.session.get.return_value = CatalogDataSource(
        id='oda',
        name='ODA',
        enabled=True,
        connection_env='SOURCE_TEST_URL',
        schemas=['public'],
    )
    runner._get_engine = AsyncMock(return_value=object())
    monkeypatch.setattr(
        'observatorio_maria.query.tool.hydrate_research_groups',
        AsyncMock(side_effect=RuntimeError('detalhe_sensivel_simulado')),
    )
    result = runner.result_store.add(
        'oda',
        '',
        ['id'],
        [['identificador-teste']],
        truncated=False,
    )
    response = await runner.show_research_groups(result.result_id)
    assert 'error' in response
    assert 'detalhe_sensivel_simulado' not in response['error']
    assert 'detalhe_sensivel_simulado' not in caplog.text
    assert 'RuntimeError' in caplog.text
    assert runner.pending_blocks == []


def test_productions_and_authorship_scope_in_real_federation(
    oda_origin,
    tmp_path,
):
    import duckdb  # noqa: PLC0415

    oda_file = tmp_path / 'oda.db'
    simcc_file = tmp_path / 'simcc.db'
    with sqlite3.connect(oda_file) as conn:
        oda_origin.db.backup(conn, name='public')
    with sqlite3.connect(simcc_file) as conn:
        conn.executescript("""
            CREATE TABLE researcher(id TEXT,lattes_id TEXT,name TEXT);
            INSERT INTO researcher VALUES
                ('r1','0000000000000001','Pessoa do grupo'),
                ('r2','0000000000000002','Pessoa externa'),
                ('r3','0000000000000003','Pessoa da educação'),
                ('r4','0000000000000004','Pessoa de temas separados');
        """)
    schema = federated_oda_schema(schema_name='main')
    query = validate_federated_query(
        'SELECT pr.titulo, r.name FROM oda.main.producao pr '
        'JOIN oda.main.producao_pesquisador pp ON pp.producao_id=pr.id '
        'JOIN oda.main.pesquisador p ON p.id=pp.pesquisador_id '
        'JOIN simcc.main.researcher r ON r.lattes_id=p.lattes_id',
        schema,
    )
    assert query.coverage is not None
    assert 'FROM public.' not in query.sql
    with duckdb.connect() as conn:
        for name, path in [('oda', oda_file), ('simcc', simcc_file)]:
            escaped = path.as_posix().replace("'", "''")
            conn.execute(
                f"ATTACH '{escaped}' AS {name} (TYPE SQLITE, READ_ONLY)"
            )
        rows = conn.execute(query.sql).fetchall()
        assert set(rows) == {
            ('Robótica educacional', 'Pessoa do grupo'),
            ('ROBÓTICA NA EDUCAÇÃO', 'Pessoa da educação'),
            ('Objeto de aprendizagem', 'Pessoa da educação'),
            ('Robótica industrial', 'Pessoa de temas separados'),
            ('Educação básica', 'Pessoa de temas separados'),
        }
        assert conn.execute(query.coverage.sql).fetchone() == (3, 3)
