"""Escopo obrigatório de linhas para a fonte ODA/SIMCC."""

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from observatorio_maria.query.errors import QueryValidationError

SIMCC_INSTITUTION_ACRONYMS = (
    'UFBA',
    'EBMSP',
    'UESB',
    'UFOB',
    'UFSB',
    'UEFS',
    'UESC',
    'UFRB',
    'UNEB',
    'IFBA',
)

_ACRONYMS_SQL = ', '.join(
    f"'{acronym}'" for acronym in SIMCC_INSTITUTION_ACRONYMS
)


def _case_insensitive_like(column: str, pattern: str, *, portable=False):
    # Os padrões são constantes da política, não texto recebido do cliente.
    if portable:
        column = f'LOWER({column})'
        pattern = pattern.lower()
    operator = 'LIKE' if portable else 'ILIKE'
    escaped = pattern.replace("'", "''")
    return f"{column} {operator} '{escaped}'"


def _institution_filter(alias: str, *, portable: bool = False) -> str:
    # Instituições reconhecidas sem depender da unidade do vínculo.
    def matches(column, pattern):
        return _case_insensitive_like(
            f'{alias}.{column}', pattern, portable=portable
        )

    return (
        f'{alias}.sigla IN ({_ACRONYMS_SQL}) OR '
        f'{matches("sigla", "IFBA -%")} OR '
        f"({alias}.sigla = 'FIOCRUZ' AND "
        f'{matches("nome", "%Moniz%")}) OR '
        f'{matches("sigla", "CIMATEC")} OR '
        f'{matches("nome", "%SENAI CIMATEC%")} OR '
        f'{matches("nome", "%Centro Integrado de Manufatura e Tecnologia%")}'
    )


def _cimatec_regional_filter(alias: str, *, portable=False) -> str:
    acronym = _case_insensitive_like(
        f'{alias}.sigla', 'SENAI/DR/BA', portable=portable
    )
    name = _case_insensitive_like(
        f'{alias}.nome',
        'SENAI - Departamento Regional da Bahia%',
        portable=portable,
    )
    return f'({acronym} OR {name})'


def _cimatec_unit_filter(alias: str, *, portable=False) -> str:
    acronym = _case_insensitive_like(
        f'{alias}.unidade', '%CIMATEC%', portable=portable
    )
    name = _case_insensitive_like(
        f'{alias}.unidade',
        '%Centro Integrado de Manufatura e Tecnologia%',
        portable=portable,
    )
    return f'({acronym} OR {name})'


def oda_eligible_institution_link_sql(
    link_alias: str, institution_alias: str, *, portable=False
) -> str:
    """Sede SIMCC; SENAI regional exige unidade CIMATEC no mesmo vínculo."""
    direct = _institution_filter(institution_alias, portable=portable)
    regional = _cimatec_regional_filter(institution_alias, portable=portable)
    unit = _cimatec_unit_filter(link_alias, portable=portable)
    return (
        f"{link_alias}.tipo_relacao = 'sede' AND "
        f'(({direct}) OR ({regional} AND {unit}))'
    )


def _qualified_prefix(source: exp.Table, *, federated: bool) -> str:
    schema_name = source.db or 'public'
    if federated and source.catalog:
        return f'"{source.catalog}"."{schema_name}"'
    return schema_name


def oda_eligible_group_sql(
    alias: str, prefix: str = 'public', *, portable: bool = False
) -> str:
    """Predicado SQL que restringe `grupo_pesquisa` ao recorte SIMCC."""
    prefix = f'{prefix.rstrip(".")}.' if prefix else ''
    link = oda_eligible_institution_link_sql(
        'scope_gpi', 'scope_inst', portable=portable
    )
    return (
        'EXISTS ('
        f'SELECT 1 FROM {prefix}grupo_pesquisa_instituicao AS scope_gpi '
        f'JOIN {prefix}instituicao AS scope_inst '
        'ON scope_inst.id = scope_gpi.instituicao_id '
        f'WHERE scope_gpi.grupo_id = {alias}.id '
        f'AND ({link})'
        ')'
    )


def _eligible_line(alias: str, prefix: str = 'public') -> str:
    return (
        'EXISTS ('
        f'SELECT 1 FROM {prefix}.linha_pesquisa AS scope_line '
        f'JOIN {prefix}.grupo_pesquisa AS scope_group '
        'ON scope_group.id = scope_line.grupo_id '
        f'WHERE scope_line.id = {alias}.linha_pesquisa_id '
        f'AND {oda_eligible_group_sql("scope_group", prefix)}'
        ')'
    )


def _eligible_researcher(researcher_id: str, prefix: str) -> str:
    return (
        f'EXISTS (SELECT 1 FROM {prefix}.membro_grupo AS scope_member '
        f'JOIN {prefix}.grupo_pesquisa AS scope_group '
        'ON scope_group.id = scope_member.grupo_id '
        f'WHERE scope_member.pesquisador_id = {researcher_id} '
        f'AND {oda_eligible_group_sql("scope_group", prefix)})'
    )


def _policy(table_name: str, prefix: str = 'public') -> str | None:
    group = oda_eligible_group_sql('scope_group', prefix)
    policies = {
        'instituicao': (
            f'({_institution_filter("_scope")}) OR '
            f'({_cimatec_regional_filter("_scope")} AND EXISTS ('
            'SELECT 1 FROM '
            f'{prefix}.grupo_pesquisa_instituicao AS scope_cimatec_gpi '
            'WHERE scope_cimatec_gpi.instituicao_id = _scope.id '
            "AND scope_cimatec_gpi.tipo_relacao = 'sede' "
            f'AND {_cimatec_unit_filter("scope_cimatec_gpi")}))'
        ),
        'grupo_pesquisa': oda_eligible_group_sql('_scope', prefix),
        'grupo_pesquisa_instituicao': (
            f'EXISTS (SELECT 1 FROM {prefix}.instituicao AS scope_inst '
            'WHERE scope_inst.id = _scope.instituicao_id AND '
            f'{oda_eligible_institution_link_sql("_scope", "scope_inst")})'
        ),
        'membro_grupo': (
            f'EXISTS (SELECT 1 FROM {prefix}.grupo_pesquisa AS scope_group '
            f'WHERE scope_group.id = _scope.grupo_id AND {group})'
        ),
        'pesquisador': _eligible_researcher('_scope.id', prefix),
        # IDs elegíveis locais à consulta; nunca cria objetos no banco ODA.
        'producao': (
            '_scope.id IN (WITH scope_work_ids AS MATERIALIZED ('
            'SELECT scope_author.producao_id '
            f'FROM {prefix}.producao_pesquisador AS scope_author '
            'WHERE '
            f'{_eligible_researcher("scope_author.pesquisador_id", prefix)}'
            ') SELECT producao_id FROM scope_work_ids)'
        ),
        # Coautoria de um trabalho elegível não libera autores externos.
        'producao_pesquisador': _eligible_researcher(
            '_scope.pesquisador_id', prefix
        ),
        'linha_pesquisa': (
            f'EXISTS (SELECT 1 FROM {prefix}.grupo_pesquisa AS scope_group '
            'WHERE scope_group.id = _scope.grupo_id '
            f'AND {group})'
        ),
        'membro_linha_pesquisa': _eligible_line('_scope', prefix),
        'linha_pesquisa_setor_aplicacao': _eligible_line('_scope', prefix),
        'setor_aplicacao': (
            'EXISTS ('
            'SELECT 1 FROM '
            f'{prefix}.linha_pesquisa_setor_aplicacao AS scope_map '
            f'JOIN {prefix}.linha_pesquisa AS scope_line '
            'ON scope_line.id = scope_map.linha_pesquisa_id '
            f'JOIN {prefix}.grupo_pesquisa AS scope_group '
            'ON scope_group.id = scope_line.grupo_id '
            'WHERE scope_map.setor_aplicacao_id = _scope.id '
            f'AND {oda_eligible_group_sql("scope_group", prefix)}'
            ')'
        ),
    }
    return policies.get(table_name)


def _predicate_expression(
    predicate: str, dialect: str = 'postgres'
) -> exp.Expression:
    parsed = sqlglot.parse_one(f'SELECT 1 WHERE {predicate}', read=dialect)
    return parsed.args['where'].this


def apply_oda_simcc_scope(
    statement: exp.Expression,
    datasource_id: str,
    *,
    federated: bool = False,
    dialect: str = 'postgres',
) -> exp.Expression:
    """Restringe toda referência às entidades ODA ao recorte SIMCC.

    O filtro é aplicado à árvore SQL validada, não só às instruções enviadas
    ao modelo. A origem é acessada com credenciais somente leitura.
    """
    if not federated and datasource_id != 'oda':
        return statement

    scopes = list(traverse_scope(statement))
    for scope in scopes:
        for table_alias, (_, source) in scope.selected_sources.items():
            if not isinstance(source, exp.Table):
                continue
            if federated and source.catalog.lower() != 'oda':
                continue
            prefix = _qualified_prefix(source, federated=federated)
            predicate_sql = _policy(source.name.lower(), prefix)
            if predicate_sql is None:
                raise QueryValidationError(
                    f"A entidade '{source.name}' não está liberada "
                    'na fonte ODA/SIMCC.'
                )

            predicate = _predicate_expression(predicate_sql, dialect=dialect)
            original_alias = source.args.get('alias')
            if original_alias is None:
                for column in scope.expression.find_all(exp.Column):
                    nearest_select = column.find_ancestor(exp.Select)
                    if (
                        nearest_select is scope.expression
                        and column.table.lower() == source.name.lower()
                    ):
                        column.set('catalog', None)
                        column.set('db', None)
                        column.set('table', exp.to_identifier(table_alias))

            inner_table = source.copy()
            # O alias do cliente só existe fora da subconsulta filtrada.
            # Assim ele nunca captura as referências internas da política.
            inner_table.set(
                'alias', exp.TableAlias(this=exp.to_identifier('_scope'))
            )

            scoped_select = exp.Select(
                expressions=[exp.Star()],
                from_=exp.From(this=inner_table),
                where=exp.Where(this=predicate),
            )
            outer_alias = (
                original_alias.copy()
                if original_alias is not None
                else exp.TableAlias(this=exp.to_identifier(table_alias))
            )
            source.replace(exp.Subquery(this=scoped_select, alias=outer_alias))

    return statement
