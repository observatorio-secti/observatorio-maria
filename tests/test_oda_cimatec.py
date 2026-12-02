"""Recorte CIMATEC em consultas ODA, cards e federação somente leitura."""

import sqlite3

import duckdb
import pytest

from observatorio_maria.catalog.introspection import (
    SourceUnavailableError,
    create_readonly_engine,
)
from observatorio_maria.query.cards import hydrate_research_groups
from observatorio_maria.query.federated_validator import (
    validate_federated_query,
)
from tests import test_oda_scope as scope_tests
from tests.oda_helpers import federated_oda_schema


@pytest.fixture
def cimatec_origin():
    origin = scope_tests.OdaScopeTests()
    origin.setUp()
    try:
        origin.db.executescript("""
            INSERT INTO public.instituicao(id,sigla,nome) VALUES
              ('ic','cimatec','Centro de pesquisa'),
              ('in','OUTRA','SENAI CIMATEC'),
              ('ia','CENTRO','Centro Integrado de Manufatura e Tecnologia'),
              ('ir','SENAI/DR/BA','Mantenedora da Bahia'),
              ('irn','REGIONAL',
               'SENAI - Departamento Regional da Bahia Salvador'),
              ('irx','SENAI/DR/BA','Regional sem unidade CIMATEC'),
              ('isp','SENAI/SP','SENAI - Departamento Regional de São Paulo');
            INSERT INTO public.grupo_pesquisa(id,nome,situacao) VALUES
              ('gc','CIMATEC direto','certificado'),
              ('gn','CIMATEC pelo nome','certificado'),
              ('ga','CIMATEC pelo nome alternativo','certificado'),
              ('gu','CIMATEC pela unidade','certificado'),
              ('gr','CIMATEC pela unidade alternativa','certificado'),
              ('gx','Outra unidade SENAI','certificado'),
              ('gp','Parceria regional','certificado'),
              ('gz','Unidade não informada','certificado'),
              ('go','Regional sem unidade elegível','certificado'),
              ('gs','Regional de outro estado','certificado'),
              ('gpc','CIMATEC apenas parceira','certificado');
            INSERT INTO public.grupo_pesquisa_instituicao
              (grupo_id,instituicao_id,tipo_relacao,unidade) VALUES
              ('gc','ic','sede',NULL), ('gn','in','sede',NULL),
              ('ga','ia','sede',NULL), ('gu','ir','sede','SENAI CIMATEC'),
              ('gr','irn','sede',
               'Centro Integrado de Manufatura e Tecnologia'),
              ('gx','ir','sede','Outra unidade'),
              ('gp','ir','parceira','CIMATEC'),
              ('gz','irn','sede',NULL), ('go','irx','sede','Outra unidade'),
              ('gs','isp','sede','CIMATEC'),
              ('gpc','ic','parceira',NULL), ('gpc','i2','sede',NULL);
            INSERT INTO public.pesquisador(id,nome,lattes_id) VALUES
              ('pc','Pessoa CIMATEC','0000000000000030'),
              ('px','Pessoa outra unidade','0000000000000031');
            INSERT INTO public.membro_grupo(grupo_id,pesquisador_id) VALUES
              ('gu','pc'), ('gx','px');
            INSERT INTO public.linha_pesquisa(id,grupo_id,titulo) VALUES
              ('lc','gu','Linha CIMATEC'), ('lx','gx','Linha outra unidade');
            INSERT INTO public.membro_linha_pesquisa
              (linha_pesquisa_id,pesquisador_id)
              VALUES ('lc','pc'),('lx','px');
            INSERT INTO public.producao(id,titulo) VALUES
              ('wc','Trabalho compartilhado'), ('wx','Trabalho outra unidade');
            INSERT INTO public.producao_pesquisador
              (producao_id,pesquisador_id) VALUES
              ('wc','pc'), ('wc','px'), ('wx','px');
        """)
        yield origin
    finally:
        origin.doCleanups()


def test_cimatec_requires_sede_and_regional_unit(cimatec_origin):
    rows = cimatec_origin.query(
        "SELECT id FROM public.grupo_pesquisa WHERE id LIKE 'g%'"
    )
    expected = {'gc', 'gn', 'ga', 'gu', 'gr', 'g1', 'g6', 'g7'}
    assert {r[0] for r in rows} == expected


def test_institutions_and_links_do_not_release_all_senai(cimatec_origin):
    rows = cimatec_origin.query(
        "SELECT id FROM public.instituicao WHERE id LIKE 'i%'"
    )
    assert {r[0] for r in rows} == {
        'ic',
        'in',
        'ia',
        'ir',
        'irn',
        'i1',
        'i5',
        'i6',
    }
    rows = cimatec_origin.query(
        'SELECT grupo_id FROM public.grupo_pesquisa_instituicao '
        "WHERE grupo_id IN ('gu','gx','gp','gr','gz','go','gs','gpc')"
    )
    assert {r[0] for r in rows} == {'gu', 'gr'}


def test_cimatec_related_entities_keep_unit_scope(cimatec_origin):
    for table, allowed, denied in [
        ('pesquisador', 'pc', 'px'),
        ('linha_pesquisa', 'lc', 'lx'),
        ('producao', 'wc', 'wx'),
    ]:
        assert cimatec_origin.query(
            f'SELECT id FROM public.{table} '
            f"WHERE id IN ('{allowed}','{denied}')"
        ) == [(allowed,)]
    assert cimatec_origin.query(
        'SELECT pesquisador_id FROM public.producao_pesquisador '
        "WHERE producao_id='wc'"
    ) == [('pc',)]


async def test_group_cards_use_same_cimatec_rule(cimatec_origin, tmp_path):
    path = tmp_path / 'oda.db'
    with sqlite3.connect(path) as conn:
        cimatec_origin.db.backup(conn, name='public')
    engine = create_readonly_engine(f'sqlite+aiosqlite:///{path}')
    try:
        cards = await hydrate_research_groups(
            engine, 'main', ['gc', 'gu', 'gr', 'gx', 'gp', 'gz', 'gs', 'gpc']
        )
        by_id = {card.id: card for card in cards}
        assert set(by_id) == {'gc', 'gu', 'gr'}
        assert by_id['gu'].institution_label == 'SENAI/DR/BA'
        assert by_id['gr'].institution_label == 'REGIONAL'
    finally:
        await engine.dispose()


def test_cimatec_scope_in_real_federation(cimatec_origin, tmp_path):
    oda_path = tmp_path / 'oda.db'
    simcc_path = tmp_path / 'simcc.db'
    with sqlite3.connect(oda_path) as conn:
        cimatec_origin.db.backup(conn, name='public')
    with sqlite3.connect(simcc_path) as conn:
        conn.executescript("""
            CREATE TABLE researcher(id TEXT,lattes_id TEXT,name TEXT);
            INSERT INTO researcher VALUES
              ('r1','0000000000000030','Pessoa CIMATEC'),
              ('r2','0000000000000031','Pessoa outra unidade');
        """)
    query = validate_federated_query(
        'SELECT gp.nome,r.name FROM oda.main.grupo_pesquisa gp '
        'JOIN oda.main.membro_grupo mg ON mg.grupo_id=gp.id '
        'JOIN oda.main.pesquisador p ON p.id=mg.pesquisador_id '
        'JOIN simcc.main.researcher r ON r.lattes_id=p.lattes_id '
        "WHERE gp.id IN ('gu','gx')",
        federated_oda_schema(schema_name='main'),
    )
    with duckdb.connect() as conn:
        for name, path in [('oda', oda_path), ('simcc', simcc_path)]:
            escaped = path.as_posix().replace("'", "''")
            conn.execute(
                f"ATTACH '{escaped}' AS {name} (TYPE SQLITE, READ_ONLY)"
            )
        assert conn.execute(query.sql).fetchall() == [
            ('CIMATEC pela unidade', 'Pessoa CIMATEC')
        ]
        assert conn.execute(query.coverage.sql).fetchone() == (1, 1)


async def test_oda_group_source_error_is_not_an_empty_result(tmp_path):
    path = tmp_path / 'oda-incompativel.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE diagnostico(id TEXT)')
    engine = create_readonly_engine(f'sqlite+aiosqlite:///{path}')
    try:
        with pytest.raises(SourceUnavailableError, match='grupos ODA'):
            await hydrate_research_groups(engine, 'main', ['grupo-teste'])
    finally:
        await engine.dispose()


async def test_oda_card_id_fallback_remains_available(tmp_path):
    path = tmp_path / 'oda-sem-dgp-id.db'
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE grupo_pesquisa(id TEXT,nome TEXT);
            CREATE TABLE instituicao(id TEXT,sigla TEXT,nome TEXT);
            CREATE TABLE grupo_pesquisa_instituicao(
                grupo_id TEXT,instituicao_id TEXT,tipo_relacao TEXT,
                unidade TEXT
            );
            INSERT INTO grupo_pesquisa VALUES ('g1','Grupo legado');
            INSERT INTO instituicao VALUES ('i1','UNEB','UNEB');
            INSERT INTO grupo_pesquisa_instituicao
                VALUES ('g1','i1','sede',NULL);
        """)
    engine = create_readonly_engine(f'sqlite+aiosqlite:///{path}')
    try:
        cards = await hydrate_research_groups(engine, 'main', ['g1'])
        assert [(card.id, card.name) for card in cards] == [
            ('g1', 'Grupo legado')
        ]
    finally:
        await engine.dispose()
