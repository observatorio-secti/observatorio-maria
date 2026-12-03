"""Setores no contexto da linha, com origem SQLite isolada e sem LLM."""

from pathlib import Path

import pytest

from observatorio_maria.catalog.yaml_io import load_catalog_file
from observatorio_maria.llm.prompts import TOOL_RULES_PROMPT
from tests import test_oda_scope as scope_tests


@pytest.fixture
def sector_origin():
    origin = scope_tests.OdaScopeTests()
    origin.setUp()
    origin.db.executescript("""
        INSERT INTO public.setor_aplicacao(id,nome) VALUES
            ('s3','Indústria'), ('s4','Educação externa exclusiva');
        INSERT INTO public.linha_pesquisa(id,grupo_id,titulo) VALUES
            ('l3','g1','Robótica educativa'),
            ('l4','g1','Robótica pedagógica'),
            ('l5','g1','Educação básica'),
            ('l6','g1','Robótica industrial'),
            ('l7','g2','Robótica externa'),
            ('l8','g3','Robótica de grupo com mera parceria SIMCC');
        INSERT INTO public.membro_grupo(grupo_id,pesquisador_id)
            VALUES ('g3','p2');
        INSERT INTO public.membro_linha_pesquisa
            (linha_pesquisa_id,pesquisador_id) VALUES
            ('l3','p1'), ('l4','p1'), ('l5','p1'), ('l6','p1'),
            ('l7','p2'), ('l8','p2');
        INSERT INTO public.linha_pesquisa_setor_aplicacao
            (linha_pesquisa_id,setor_aplicacao_id) VALUES
            ('l3','s1'), ('l5','s1'), ('l6','s3'),
            ('l7','s1'), ('l7','s4'), ('l8','s1');
    """)
    try:
        yield origin
    finally:
        origin.doCleanups()


def example_sql(fragment):
    doc = load_catalog_file(Path('catalog/oda.yaml'))
    return next(
        e.sql for e in doc.datasource.examples if fragment in e.question
    )


def test_sector_is_present_in_same_line_context(sector_origin):
    rows = sector_origin.query(example_sql('pelas linhas'))
    assert {(r[4], r[6]) for r in rows} == {
        ('Robótica educativa', 'Educação'), ('Robótica pedagógica', None)
    }
    assert all(r[2] == 'NPAI' for r in rows)


def test_broad_sector_or_sector_of_other_line_is_not_enough(sector_origin):
    rows = sector_origin.query(example_sql('pelas linhas'))
    titles = {r[4] for r in rows}
    assert 'Educação básica' not in titles
    assert 'Robótica industrial' not in titles
    assert 'Computação' not in titles


def test_filter_by_sector_returns_only_simcc_groups(sector_origin):
    rows = sector_origin.query(example_sql('possuem linhas no setor'))
    assert {(r[0], r[2], r[3]) for r in rows} == {
        ('NPAI', 'Computação', 'Educação'),
        ('NPAI', 'Robótica educativa', 'Educação'),
        ('NPAI', 'Educação básica', 'Educação'),
    }


def test_direct_sector_and_mapping_queries_preserve_scope(sector_origin):
    assert sector_origin.query(
        'SELECT nome FROM public.setor_aplicacao ORDER BY nome'
    ) == [('Educação',), ('Indústria',)]
    assert sector_origin.query(
        'SELECT DISTINCT linha_pesquisa_id '
        'FROM public.linha_pesquisa_setor_aplicacao ORDER BY 1'
    ) == [('l1',), ('l3',), ('l5',), ('l6',)]


def test_duplicate_sector_links_do_not_duplicate_evidence(sector_origin):
    sector_origin.db.executescript("""
        INSERT INTO public.setor_aplicacao(id,nome)
            VALUES ('s5','Educação profissional');
        INSERT INTO public.linha_pesquisa_setor_aplicacao
            (linha_pesquisa_id,setor_aplicacao_id) VALUES
            ('l3','s1'), ('l3','s5');
    """)
    rows = sector_origin.query(example_sql('pelas linhas'))
    assert [(r[4], r[6]) for r in rows if r[4] == 'Robótica educativa'] == [
        ('Robótica educativa', 'Educação'),
        ('Robótica educativa', 'Educação profissional'),
    ]


def test_direct_sector_search_finds_topic_absent_from_line_title(
    sector_origin,
):
    sector_origin.db.executescript("""
        INSERT INTO public.setor_aplicacao(id,nome)
            VALUES ('s5','Robótica aplicada');
        INSERT INTO public.linha_pesquisa_setor_aplicacao
            (linha_pesquisa_id,setor_aplicacao_id) VALUES ('l5','s5');
    """)
    sql = example_sql('possuem linhas no setor').replace(
        "'educa'", "'robotic'"
    )
    rows = sector_origin.query(sql)
    assert ('NPAI', 'Educação básica', 'Robótica aplicada') in {
        (r[0], r[2], r[3]) for r in rows
    }


def test_catalog_explains_sector_context_and_preserves_optional_links():
    doc = load_catalog_file(Path('catalog/oda.yaml'))
    assert 'setores de aplicação ligados' in TOOL_RULES_PROMPT
    assert 'Use LEFT JOIN' in doc.datasource.instructions
    assert 'não é classificação individual' in doc.datasource.instructions
    assert {
        (r.from_, r.to) for r in doc.relationships
        if r.from_.startswith('linha_pesquisa_setor_aplicacao.')
    } == {
        ('linha_pesquisa_setor_aplicacao.linha_pesquisa_id',
         'linha_pesquisa.id'),
        ('linha_pesquisa_setor_aplicacao.setor_aplicacao_id',
         'setor_aplicacao.id'),
    }
