"""Testes de hidratação de cards estruturados de pesquisadores e produções."""

import json
import sqlite3
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from observatorio_maria.evaluation.checks import answer_texts
from observatorio_maria.models import CatalogDataSource, Message, MessageRole
from observatorio_maria.query.cards import (
    MAX_CARDS,
    hydrate_graduate_programs,
    hydrate_productions,
    hydrate_research_groups,
    hydrate_researchers,
)
from observatorio_maria.query.execution import (
    QueryResult,
    ResultStore,
    result_from_block,
)
from observatorio_maria.query.tool import QueryRunner
from observatorio_maria.services.chat import (
    ChatService,
    blocks_to_text,
    restore_history_results,
)
from observatorio_maria.settings import Settings


@pytest.fixture
def simcc_full_db(tmp_path):
    db_file = tmp_path / 'simcc_full.db'
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE state (
                id TEXT PRIMARY KEY,
                name TEXT,
                abbreviation TEXT
            );
            INSERT INTO state VALUES ('st-ba', 'Bahia', 'BA');

            CREATE TABLE city (
                id TEXT PRIMARY KEY,
                name TEXT,
                state_id TEXT
            );
            INSERT INTO city VALUES ('ct-ssa', 'Salvador', 'st-ba');

            CREATE TABLE institution (
                id TEXT PRIMARY KEY,
                name TEXT,
                acronym TEXT,
                city_id TEXT
            );
            INSERT INTO institution VALUES
                ('inst-ufba', 'UFBA Salvador', 'UFBA', 'ct-ssa');

            CREATE TABLE researcher (
                id TEXT PRIMARY KEY,
                name TEXT,
                lattes_id TEXT,
                abstract TEXT,
                orcid TEXT,
                graduation TEXT,
                city_id TEXT
            );
            INSERT INTO researcher VALUES (
                'r-001',
                'Dra. Maria Bahia',
                '1111222233334444',
                'Pesquisadora titular com CPF 123.456.789-00 em saúde.',
                '0000-0001-2345-6789',
                'Doutorado',
                'ct-ssa'
            ), (
                'r-002',
                'Dr. João do Sertão',
                '5555666677778888',
                'Bolsista em automação.',
                NULL,
                'Mestrado',
                NULL
            );

            CREATE TABLE researcher_institution (
                researcher_id TEXT,
                institution_id TEXT,
                identity_territory TEXT
            );
            INSERT INTO researcher_institution VALUES
                ('r-001', 'inst-ufba', 'Metropolitano de Salvador'),
                ('r-002', 'inst-ufba', 'Portal do Sertão');

            CREATE TABLE researcher_production (
                researcher_id TEXT PRIMARY KEY,
                articles INTEGER,
                book_chapters INTEGER,
                book INTEGER,
                patent INTEGER,
                software INTEGER,
                brand INTEGER
            );
            INSERT INTO researcher_production VALUES
                ('r-001', 25, 4, 2, 1, 0, 0),
                ('r-002', 10, 1, 0, 2, 3, 0);

            CREATE TABLE openalex_researcher (
                researcher_id TEXT PRIMARY KEY,
                h_index INTEGER,
                i10_index INTEGER,
                cited_by_count INTEGER,
                openalex TEXT
            );
            INSERT INTO openalex_researcher VALUES
                ('r-001', 14, 20, 650, 'https://openalex.org/A123');

            CREATE TABLE bibliographic_production (
                id TEXT PRIMARY KEY,
                researcher_id TEXT,
                type TEXT,
                title TEXT,
                year_ INTEGER,
                doi TEXT,
                nature TEXT,
                authors TEXT
            );
            INSERT INTO bibliographic_production VALUES
                ('bp-1', 'r-001', 'ARTICLE', 'Estudo Dengue', 2024,
                 '10.1000/182', 'COMPLETO', 'BAHIA, M.; SOUZA, J.'),
                ('bp-2', 'r-001', 'BOOK', 'Manual de Saúde Pública',
                 2023, NULL, 'LIVRO', 'BAHIA, M.');

            CREATE TABLE bibliographic_production_article (
                bibliographic_production_id TEXT PRIMARY KEY,
                periodical_magazine_name TEXT,
                issn TEXT,
                qualis TEXT
            );
            INSERT INTO bibliographic_production_article VALUES
                ('bp-1', 'Revista de Saúde Coletiva', '1413-8123', 'A1');

            CREATE TABLE bibliographic_production_book (
                bibliographic_production_id TEXT PRIMARY KEY,
                isbn TEXT,
                publishing_company TEXT
            );
            INSERT INTO bibliographic_production_book VALUES
                ('bp-2', '978-85-12345-67-8', 'Editora UFBA');

            CREATE TABLE patent (
                id TEXT PRIMARY KEY,
                researcher_id TEXT,
                title TEXT,
                category TEXT,
                code TEXT,
                development_year TEXT,
                deposit_date TEXT,
                grant_date TEXT
            );
            INSERT INTO patent VALUES
                ('pat-1', 'r-002', 'Dispositivo Sensor', 'Invenção',
                 'BR102024001', '2024', '2024-01-15', '2024-06-20');

            CREATE TABLE software (
                id TEXT PRIMARY KEY,
                researcher_id TEXT,
                title TEXT,
                year INTEGER,
                platform TEXT,
                environment TEXT,
                availability TEXT
            );
            INSERT INTO software VALUES
                ('soft-1', 'r-002', 'Simulador Epidemiológico', 2023,
                 'Web', 'Linux', 'Aberto');

            CREATE TABLE participation_events (
                id TEXT PRIMARY KEY,
                researcher_id TEXT,
                title TEXT,
                event_name TEXT,
                year INTEGER,
                nature TEXT,
                form_participation TEXT,
                type_participation TEXT
            );
            INSERT INTO participation_events VALUES
                ('ev-1', 'r-001', 'Apresentação Oral Dengue',
                 'Congresso Brasileiro', 2024, 'Nacional', 'Oral',
                 'Participante');
            """
        )
    return str(db_file)


@pytest.mark.asyncio
async def test_hydrate_researchers_empty():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    cards = await hydrate_researchers(engine, 'main', [])
    assert cards == []
    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_researchers_full(simcc_full_db):
    engine = create_async_engine(f'sqlite+aiosqlite:///{simcc_full_db}')
    # Busca r-001 por Lattes e r-002 por UUID
    cards = await hydrate_researchers(
        engine, 'main', ['1111222233334444', 'r-002']
    )
    assert len(cards) == 2  # noqa: PLR2004

    c1 = cards[0]
    assert c1.id == 'r-001'
    assert c1.name == 'Dra. Maria Bahia'
    assert c1.lattes_id == '1111222233334444'
    assert '[CPF MASCARADO]' in c1.abstract
    assert '123.456.789-00' not in c1.abstract
    assert c1.orcid == '0000-0001-2345-6789'
    assert c1.city == 'Salvador'
    assert c1.state == 'BA'
    assert c1.territory == 'Metropolitano de Salvador'
    assert len(c1.affiliations) == 1
    assert c1.affiliations[0].institution_acronym == 'UFBA'
    assert c1.metrics.articles == 25  # noqa: PLR2004
    assert c1.metrics.books == 2  # noqa: PLR2004
    assert c1.metrics.total_productions == 32  # noqa: PLR2004 (25+4+2+1)
    assert c1.metrics.h_index == 14  # noqa: PLR2004
    assert c1.metrics.citations == 650  # noqa: PLR2004
    assert c1.openalex_id == 'https://openalex.org/A123'

    c2 = cards[1]
    assert c2.id == 'r-002'
    assert c2.territory == 'Portal do Sertão'
    assert c2.metrics.software == 3  # noqa: PLR2004
    assert c2.metrics.patents == 2  # noqa: PLR2004

    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_researchers_minimal_fallback(tmp_path):
    db_file = tmp_path / 'simcc_min.db'
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            'CREATE TABLE researcher '
            '(id TEXT PRIMARY KEY, name TEXT, lattes_id TEXT)'
        )
        conn.execute(
            'INSERT INTO researcher VALUES '
            "('r-min', 'Pesquisador Mínimo', '9999')"
        )
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_file}')
    cards = await hydrate_researchers(engine, 'main', ['r-min'])
    assert len(cards) == 1
    assert cards[0].id == 'r-min'
    assert cards[0].name == 'Pesquisador Mínimo'
    assert cards[0].metrics.articles == 0
    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_researchers_max_cards_cap(tmp_path):
    db_file = tmp_path / 'simcc_cap.db'
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            'CREATE TABLE researcher '
            '(id TEXT PRIMARY KEY, name TEXT, lattes_id TEXT)'
        )
        for i in range(30):
            conn.execute(
                f"INSERT INTO researcher VALUES ('r-{i}', 'P {i}', 'l-{i}')"
            )
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_file}')
    requested = [f'r-{i}' for i in range(30)]
    cards = await hydrate_researchers(engine, 'main', requested)
    assert len(cards) == MAX_CARDS
    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_productions_empty():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    cards = await hydrate_productions(engine, 'main', [])
    assert cards == []
    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_productions_full(simcc_full_db):
    engine = create_async_engine(f'sqlite+aiosqlite:///{simcc_full_db}')
    cards = await hydrate_productions(
        engine, 'main', ['bp-1', 'bp-2', 'pat-1', 'soft-1', 'ev-1']
    )
    assert len(cards) == 5  # noqa: PLR2004

    # 1. Artigo
    art = cards[0]
    assert art.id == 'bp-1'
    assert art.type == 'article'
    assert art.type_label == 'Artigo em Periódico'
    assert art.year == 2024  # noqa: PLR2004
    assert art.details.qualis == 'A1'
    assert art.details.doi == '10.1000/182'
    assert art.details.magazine == 'Revista de Saúde Coletiva'
    assert len(art.authors) == 2  # noqa: PLR2004
    assert art.authors[0].name == 'BAHIA, M.'

    # 2. Livro
    bk = cards[1]
    assert bk.id == 'bp-2'
    assert bk.type == 'book'
    assert bk.type_label == 'Livro'
    assert bk.details.isbn == '978-85-12345-67-8'

    # 3. Patente
    pat = cards[2]
    assert pat.id == 'pat-1'
    assert pat.type == 'patent'
    assert pat.type_label == 'Patente'
    assert pat.year == 2024  # noqa: PLR2004
    assert pat.details.grant_date == '2024-06-20'

    # 4. Software
    sft = cards[3]
    assert sft.id == 'soft-1'
    assert sft.type == 'software'
    assert sft.type_label == 'Software'
    assert sft.year == 2023  # noqa: PLR2004

    # 5. Evento
    ev = cards[4]
    assert ev.id == 'ev-1'
    assert ev.type == 'event'
    assert ev.type_label == 'Participação em Evento'
    assert ev.details.event_name == 'Congresso Brasileiro'

    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_productions_canonical_view_fallback(tmp_path):
    db_file = tmp_path / 'simcc_canon.db'
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE mv_canonical_articles (
                canonical_id TEXT PRIMARY KEY,
                title TEXT,
                year INTEGER,
                doi TEXT,
                qualis TEXT,
                magazine_name TEXT,
                issn TEXT
            );
            INSERT INTO mv_canonical_articles VALUES (
                'can-1', 'Artigo Canônico', 2025, '10.123/art', 'A2',
                'Revista Canônica', '1234-5678'
            );
            """
        )
    engine = create_async_engine(f'sqlite+aiosqlite:///{db_file}')
    cards = await hydrate_productions(engine, 'main', ['can-1'])
    assert len(cards) == 1
    assert cards[0].id == 'can-1'
    assert cards[0].title == 'Artigo Canônico'
    assert cards[0].type == 'article'
    assert cards[0].details.qualis == 'A2'
    assert cards[0].details.magazine == 'Revista Canônica'
    await engine.dispose()


@pytest.mark.asyncio
async def test_query_runner_show_researchers_and_productions(
    simcc_full_db, session, monkeypatch
):
    monkeypatch.setenv('TEST_SIMCC_URL', f'sqlite+aiosqlite:///{simcc_full_db}')
    ds = CatalogDataSource(
        id='simcc',
        name='Simcc',
        connection_env='TEST_SIMCC_URL',
        schemas=['main'],
        enabled=True,
    )
    session.add(ds)
    await session.commit()

    store = ResultStore()
    res1 = store.add(
        'simcc',
        'SELECT id, name FROM researcher',
        ['id', 'name'],
        [['r-001', 'Dra. Maria Bahia']],
        truncated=False,
    )
    res2 = store.add(
        'simcc',
        'SELECT id, title FROM bibliographic_production',
        ['id', 'title'],
        [['bp-1', 'Estudo Dengue']],
        truncated=False,
    )

    test_engine = create_async_engine(f'sqlite+aiosqlite:///{simcc_full_db}')
    runner = QueryRunner(
        session,
        store,
        engine_factory=lambda _: test_engine,
    )

    # 1. show_researchers
    res_r = await runner.show_researchers(res1.result_id)
    assert res_r['status'] == 'ok'
    assert len(runner.pending_blocks) == 1
    block_r = runner.pending_blocks[0]
    assert block_r['type'] == 'researchers'
    assert len(block_r['researchers']) == 1
    assert block_r['researchers'][0]['name'] == 'Dra. Maria Bahia'

    # 2. show_productions
    res_p = await runner.show_productions(res2.result_id)
    assert res_p['status'] == 'ok'
    assert len(runner.pending_blocks) == 2  # noqa: PLR2004
    block_p = runner.pending_blocks[1]
    assert block_p['type'] == 'productions'
    assert len(block_p['productions']) == 1
    assert block_p['productions'][0]['id'] == 'bp-1'

    # 3. Erro quando coluna não existe
    err_col = await runner.show_researchers(
        res1.result_id, id_column='nao_existe'
    )
    assert 'error' in err_col

    # 4. Erro quando resultado não existe
    err_res = await runner.show_researchers('r999')
    assert 'error' in err_res

    await runner.close()
    await test_engine.dispose()


@pytest.mark.asyncio
async def test_chat_service_executes_card_tool_calls(
    simcc_full_db, session, monkeypatch
):
    monkeypatch.setenv('TEST_SIMCC_URL', f'sqlite+aiosqlite:///{simcc_full_db}')
    ds = CatalogDataSource(
        id='simcc',
        name='Simcc',
        connection_env='TEST_SIMCC_URL',
        schemas=['main'],
        enabled=True,
    )
    session.add(ds)
    await session.commit()

    store = ResultStore()
    res1 = store.add(
        'simcc',
        'SELECT id FROM researcher',
        ['id'],
        [['r-001']],
        truncated=False,
    )
    res2 = store.add(
        'simcc',
        'SELECT id FROM bibliographic_production',
        ['id'],
        [['bp-1']],
        truncated=False,
    )

    test_engine = create_async_engine(f'sqlite+aiosqlite:///{simcc_full_db}')
    runner = QueryRunner(
        session,
        store,
        engine_factory=lambda _: test_engine,
    )

    chat_service = ChatService(
        session=session,
        registry=MagicMock(),
        tracer=MagicMock(),
        callbacks=[],
        settings=Settings(),
    )

    msg_r, _ = await chat_service._execute_tool_call(
        {
            'name': 'show_researchers',
            'args': {'result_id': res1.result_id},
            'id': 'c1',
        },
        runner,
        MagicMock(),
        'sess-1',
    )
    assert json.loads(msg_r.content)['status'] == 'ok'

    msg_p, _ = await chat_service._execute_tool_call(
        {
            'name': 'show_productions',
            'args': {'result_id': res2.result_id},
            'id': 'c2',
        },
        runner,
        MagicMock(),
        'sess-2',
    )
    assert json.loads(msg_p.content)['status'] == 'ok'

    assert len(runner.pending_blocks) == 2  # noqa: PLR2004
    assert runner.pending_blocks[0]['type'] == 'researchers'
    assert runner.pending_blocks[1]['type'] == 'productions'

    await runner.close()
    await test_engine.dispose()


def test_result_from_block_for_cards():
    r_block = {
        'type': 'researchers',
        'researchers': [
            {'id': 'r-1', 'name': 'Pesquisador Um', 'lattes_id': '123'},
            {'id': 'r-2', 'name': 'Pesquisador Dois', 'lattes_id': '456'},
        ],
        'origin': {'sources': ['Simcc']},
    }
    q_r = result_from_block(r_block, 'h1')
    assert isinstance(q_r, QueryResult)
    assert q_r.result_id == 'h1'
    assert q_r.columns == ['id', 'name', 'lattes_id']
    assert len(q_r.rows) == 2  # noqa: PLR2004
    assert q_r.rows[0] == ['r-1', 'Pesquisador Um', '123']

    p_block = {
        'type': 'productions',
        'productions': [
            {
                'id': 'p-1',
                'title': 'Artigo Um',
                'type': 'article',
                'year': 2024,
            }
        ],
        'origin': {'sources': ['Simcc']},
    }
    q_p = result_from_block(p_block, 'h2')
    assert isinstance(q_p, QueryResult)
    assert q_p.result_id == 'h2'
    assert q_p.columns == ['id', 'title', 'type', 'year']
    assert q_p.rows[0] == ['p-1', 'Artigo Um', 'article', 2024]

    rg_block = {
        'type': 'research_groups',
        'research_groups': [
            {
                'id': 'gp-1',
                'dgp_id': '123456',
                'name': 'Grupo A',
                'status': 'certificado',
                'formation_year': 2018,
                'area': 'Saúde Coletiva',
            }
        ],
        'origin': {'sources': ['ODA']},
    }
    q_rg = result_from_block(rg_block, 'h3')
    assert isinstance(q_rg, QueryResult)
    assert q_rg.result_id == 'h3'
    assert q_rg.columns == [
        'id',
        'dgp_id',
        'name',
        'status',
        'formation_year',
        'area',
    ]
    assert q_rg.rows[0] == [
        'gp-1',
        '123456',
        'Grupo A',
        'certificado',
        2018,
        'Saúde Coletiva',
    ]

    gp_block = {
        'type': 'graduate_programs',
        'graduate_programs': [
            {
                'id': 'ppg-1',
                'code': '28001010001P0',
                'name': 'PPG Saúde',
                'acronym': 'PPGSC',
                'level': 'Doutorado',
                'rating': '6',
                'area': 'Saúde Coletiva',
            }
        ],
        'origin': {'sources': ['Simcc']},
    }
    q_gp = result_from_block(gp_block, 'h4')
    assert isinstance(q_gp, QueryResult)
    assert q_gp.result_id == 'h4'
    assert q_gp.columns == [
        'id',
        'code',
        'name',
        'acronym',
        'level',
        'rating',
        'area',
    ]
    assert q_gp.rows[0] == [
        'ppg-1',
        '28001010001P0',
        'PPG Saúde',
        'PPGSC',
        'Doutorado',
        '6',
        'Saúde Coletiva',
    ]


@pytest.fixture
def oda_full_db(tmp_path):
    db_file = tmp_path / 'oda_full.db'
    with sqlite3.connect(db_file) as conn:
        conn.executescript(
            """
            CREATE TABLE instituicao (
                id TEXT PRIMARY KEY,
                nome TEXT,
                sigla TEXT
            );
            INSERT INTO instituicao VALUES
                ('i-ufba', 'Universidade Federal da Bahia', 'UFBA'),
                ('i-ifba', 'Campus Vitória da Conquista', 'IFBA - Conquista'),
                ('i-fiocruz-ba', 'Instituto Gonçalo Moniz', 'FIOCRUZ'),
                ('i-fiocruz-rj', 'Fiocruz Rio de Janeiro', 'FIOCRUZ'),
                ('i-fora', 'Outra Instituição', 'OUTRA');

            CREATE TABLE grupo_pesquisa (
                id TEXT PRIMARY KEY,
                dgp_id TEXT,
                nome TEXT,
                ano_formacao INTEGER,
                area_predominante TEXT,
                repercussao TEXT,
                situacao TEXT,
                cidade TEXT,
                uf TEXT
            );
            INSERT INTO grupo_pesquisa VALUES
                ('g-1', '111001', 'Núcleo Saúde Bahia', 2015, 'Saúde Coletiva',
                 'Grupo com CPF 123.456.789-00 na repercussão.',
                 'certificado', 'Salvador', 'BA'),
                ('g-2', '111002', 'Grupo IFBA Campus', 2019, 'Computação',
                 'Automação regional.', 'certificado',
                 'Vitória da Conquista', 'BA'),
                ('g-3', '111003', 'Grupo Moniz', 2012, 'Imunologia',
                 'Arboviroses.', 'certificado', 'Salvador', 'BA'),
                ('g-parceira', '111004', 'Grupo Só Parceira', 2020, 'Física',
                 'Não é sede SIMCC.', 'certificado', 'Recife', 'PE'),
                ('g-fio-rj', '111005', 'Grupo Fiocruz RJ', 2010, 'Biologia',
                 'Fora da Bahia.', 'certificado', 'Rio de Janeiro', 'RJ');

            CREATE TABLE grupo_pesquisa_instituicao (
                grupo_id TEXT,
                instituicao_id TEXT,
                tipo_relacao TEXT,
                unidade TEXT,
                unidade_uf TEXT
            );
            INSERT INTO grupo_pesquisa_instituicao VALUES
                ('g-1', 'i-ufba', 'sede', 'Instituto de Saúde Coletiva', 'BA'),
                ('g-2', 'i-ifba', 'sede', 'Campus Conquista', 'BA'),
                ('g-3', 'i-fiocruz-ba', 'sede', 'IGM', 'BA'),
                ('g-parceira', 'i-fora', 'sede', NULL, 'PE'),
                ('g-parceira', 'i-ufba', 'parceira', NULL, 'BA'),
                ('g-fio-rj', 'i-fiocruz-rj', 'sede', NULL, 'RJ');

            CREATE TABLE pesquisador (
                id TEXT PRIMARY KEY,
                lattes_id TEXT,
                nome TEXT
            );
            INSERT INTO pesquisador VALUES
                ('p-1', '1000100010001000', 'Profa. Ana Líder'),
                ('p-2', '2000200020002000', 'Dr. Carlos Membro'),
                ('p-3', NULL, 'Profa. Bia IFBA');

            CREATE TABLE membro_grupo (
                grupo_id TEXT,
                pesquisador_id TEXT,
                e_lider INTEGER
            );
            INSERT INTO membro_grupo VALUES
                ('g-1', 'p-1', 1),
                ('g-1', 'p-1', 1),
                ('g-1', 'p-2', 0),
                ('g-2', 'p-3', 1);

            CREATE TABLE linha_pesquisa (
                id TEXT PRIMARY KEY,
                grupo_id TEXT,
                titulo TEXT
            );
            INSERT INTO linha_pesquisa VALUES
                ('lp-1', 'g-1', 'Epidemiologia'),
                ('lp-2', 'g-1', 'Vigilância Genômica');

            CREATE TABLE setor_aplicacao (
                id TEXT PRIMARY KEY,
                nome TEXT
            );
            INSERT INTO setor_aplicacao VALUES ('sa-1', 'Saúde humana');

            CREATE TABLE linha_pesquisa_setor_aplicacao (
                linha_pesquisa_id TEXT,
                setor_aplicacao_id TEXT
            );
            INSERT INTO linha_pesquisa_setor_aplicacao VALUES
                ('lp-1', 'sa-1'),
                ('lp-2', 'sa-1');
            """
        )
    return str(db_file)


@pytest.mark.asyncio
async def test_hydrate_research_groups_empty():
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    cards = await hydrate_research_groups(engine, 'main', [])
    assert cards == []
    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_research_groups_respects_simcc_scope(oda_full_db):
    engine = create_async_engine(f'sqlite+aiosqlite:///{oda_full_db}')
    cards = await hydrate_research_groups(
        engine,
        'main',
        ['111001', 'g-2', 'g-3', 'g-parceira', 'g-fio-rj'],
    )
    assert [c.id for c in cards] == ['g-1', 'g-2', 'g-3']

    g1 = cards[0]
    assert g1.dgp_id == '111001'
    assert g1.name == 'Núcleo Saúde Bahia'
    assert g1.status == 'certificado'
    assert g1.formation_year == 2015  # noqa: PLR2004
    assert '[CPF MASCARADO]' in g1.repercussion
    assert g1.institution is not None
    assert g1.institution.institution_acronym == 'UFBA'
    assert g1.institution.unit == 'Instituto de Saúde Coletiva'
    assert len(g1.leaders) == 1
    assert g1.leaders[0].name == 'Profa. Ana Líder'
    assert g1.leaders[0].lattes_id == '1000100010001000'
    assert g1.research_lines == ['Epidemiologia', 'Vigilância Genômica']
    assert g1.sectors == ['Saúde humana']
    assert g1.metrics.members_count == 2  # noqa: PLR2004
    assert g1.metrics.leaders_count == 1
    assert g1.metrics.lines_count == 2  # noqa: PLR2004

    await engine.dispose()


@pytest.mark.asyncio
async def test_hydrate_graduate_programs_full_and_dedup(simcc_full_db):
    with sqlite3.connect(simcc_full_db) as conn:
        conn.executescript(
            """
            CREATE TABLE graduate_program (
                graduate_program_id TEXT PRIMARY KEY,
                code TEXT,
                name TEXT,
                acronym TEXT,
                area TEXT,
                basic_area TEXT,
                modality TEXT,
                type TEXT,
                rating TEXT,
                institution_id TEXT,
                city TEXT,
                state TEXT
            );
            INSERT INTO graduate_program VALUES
                ('ppg-1', '28001010001P0',
                 'Programa de Pós-Graduação em Saúde Coletiva',
                 'PPGSC', 'Saúde Coletiva', 'Saúde Coletiva',
                 'Acadêmico', 'Mestrado/Doutorado', '7',
                 'inst-ufba', 'Salvador', 'BA'),
                ('ppg-2', '28001010002P6',
                 'Programa de Pós-Graduação em Ciência da Computação',
                 'PGCOMP', 'Ciência da Computação', 'Ciência da Computação',
                 'Acadêmico', 'Doutorado', '5',
                 'inst-ufba', 'Salvador', 'BA');

            CREATE TABLE graduate_program_researcher (
                graduate_program_id TEXT,
                researcher_id TEXT,
                type_ TEXT,
                tag TEXT
            );
            INSERT INTO graduate_program_researcher VALUES
                ('ppg-1', 'r-001', 'PERMANENTE', NULL),
                ('ppg-1', 'r-001', 'PERMANENTE', 'legado'),
                ('ppg-1', 'r-002', 'COLABORADOR', NULL);
            """
        )

    engine = create_async_engine(f'sqlite+aiosqlite:///{simcc_full_db}')
    cards = await hydrate_graduate_programs(
        engine, 'main', ['28001010001P0', 'ppg-2']
    )
    assert len(cards) == 2  # noqa: PLR2004

    p1 = cards[0]
    assert p1.id == 'ppg-1'
    assert p1.code == '28001010001P0'
    assert p1.acronym == 'PPGSC'
    assert p1.level == 'Mestrado/Doutorado'
    assert p1.rating == '7'
    assert p1.institution is not None
    assert p1.institution.institution_acronym == 'UFBA'
    assert p1.metrics.researchers_count == 2  # noqa: PLR2004

    p2 = cards[1]
    assert p2.id == 'ppg-2'
    assert p2.metrics.researchers_count == 0

    await engine.dispose()


@pytest.mark.asyncio
async def test_query_runner_and_chat_for_groups_and_programs(
    oda_full_db, simcc_full_db, session, monkeypatch
):
    with sqlite3.connect(simcc_full_db) as conn:
        conn.executescript(
            """
            CREATE TABLE graduate_program (
                graduate_program_id TEXT PRIMARY KEY,
                code TEXT,
                name TEXT,
                acronym TEXT,
                area TEXT,
                basic_area TEXT,
                modality TEXT,
                type TEXT,
                rating TEXT,
                institution_id TEXT,
                city TEXT,
                state TEXT
            );
            INSERT INTO graduate_program VALUES
                ('ppg-1', '28001010001P0', 'PPG Saúde', 'PPGSC',
                 'Saúde Coletiva', 'Saúde Coletiva', 'Acadêmico',
                 'Doutorado', '7', 'inst-ufba', 'Salvador', 'BA');
            CREATE TABLE graduate_program_researcher (
                graduate_program_id TEXT,
                researcher_id TEXT
            );
            INSERT INTO graduate_program_researcher VALUES ('ppg-1', 'r-001');
            """
        )

    monkeypatch.setenv('TEST_ODA_URL', f'sqlite+aiosqlite:///{oda_full_db}')
    monkeypatch.setenv('TEST_SIMCC_URL', f'sqlite+aiosqlite:///{simcc_full_db}')
    session.add_all([
        CatalogDataSource(
            id='oda',
            name='ODA',
            connection_env='TEST_ODA_URL',
            schemas=['main'],
            enabled=True,
        ),
        CatalogDataSource(
            id='simcc',
            name='Simcc',
            connection_env='TEST_SIMCC_URL',
            schemas=['main'],
            enabled=True,
        ),
    ])
    await session.commit()

    store = ResultStore()
    res_g = store.add(
        'oda',
        'SELECT id, nome FROM grupo_pesquisa',
        ['id', 'nome'],
        [['g-1', 'Núcleo Saúde Bahia']],
        truncated=False,
    )
    res_p = store.add(
        'simcc',
        'SELECT graduate_program_id, name FROM graduate_program',
        ['graduate_program_id', 'name'],
        [['ppg-1', 'PPG Saúde']],
        truncated=False,
    )

    engines = {
        f'sqlite+aiosqlite:///{oda_full_db}': create_async_engine(
            f'sqlite+aiosqlite:///{oda_full_db}'
        ),
        f'sqlite+aiosqlite:///{simcc_full_db}': create_async_engine(
            f'sqlite+aiosqlite:///{simcc_full_db}'
        ),
    }
    runner = QueryRunner(
        session, store, engine_factory=lambda url: engines[url]
    )

    chat_service = ChatService(
        session=session,
        registry=MagicMock(),
        tracer=MagicMock(),
        callbacks=[],
        settings=Settings(),
    )

    msg_g, _ = await chat_service._execute_tool_call(
        {
            'name': 'show_research_groups',
            'args': {'result_id': res_g.result_id},
            'id': 'cg',
        },
        runner,
        MagicMock(),
        'sess-g',
    )
    assert json.loads(msg_g.content)['status'] == 'ok'

    msg_p, _ = await chat_service._execute_tool_call(
        {
            'name': 'show_graduate_programs',
            'args': {'result_id': res_p.result_id},
            'id': 'cp',
        },
        runner,
        MagicMock(),
        'sess-p',
    )
    assert json.loads(msg_p.content)['status'] == 'ok'

    assert [b['type'] for b in runner.pending_blocks] == [
        'research_groups',
        'graduate_programs',
    ]

    summary = blocks_to_text(
        runner.pending_blocks, block_ids=iter(['h1', 'h2'])
    )
    assert 'Grupos de pesquisa' in summary
    assert 'Programas de pós-graduação' in summary
    assert 'Núcleo Saúde Bahia' in summary
    assert 'PPG Saúde' in summary

    texts = answer_texts(runner.pending_blocks)
    assert any('Núcleo Saúde Bahia' in t for t in texts)
    assert any('PPG Saúde' in t for t in texts)

    hist_store = ResultStore()
    restore_history_results(
        [
            Message(
                conversation_id=uuid4(),
                role=MessageRole.ASSISTANT,
                content=runner.pending_blocks,
            )
        ],
        hist_store,
    )
    assert hist_store.get('h1') is not None
    assert hist_store.get('h2') is not None

    await runner.close()
    for eng in engines.values():
        await eng.dispose()
