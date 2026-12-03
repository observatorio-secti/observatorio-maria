"""Construção reutilizável do catálogo ODA nos testes de federação."""

from pathlib import Path
from uuid import uuid4

from observatorio_maria.catalog.links import ResolvedLink
from observatorio_maria.catalog.yaml_io import load_catalog_file
from observatorio_maria.models import (
    CatalogColumn,
    CatalogDataSource,
    CatalogEntity,
)
from observatorio_maria.query.federated_validator import build_federated_schema


def federated_oda_schema(*, aggregate_group_name=False, schema_name='public'):
    document = load_catalog_file(Path('catalog/oda.yaml'))
    enums_map = {
        ('grupo_pesquisa', 'situacao'): ['certificado', 'excluido'],
        ('grupo_pesquisa_instituicao', 'tipo_relacao'): ['sede', 'parceira'],
        ('pesquisador', 'tipo'): ['pesquisador', 'estudante'],
        ('pesquisador', 'formacao_academica'): ['doutorado', 'mestrado'],
    }
    oda_entities = []
    for item in document.entities:
        entity = CatalogEntity(
            datasource_id='oda',
            schema_name=schema_name,
            name=item.name,
            visible=True,
            queryable=True,
            present=True,
        )
        for col in item.columns:
            access = (
                'aggregate'
                if (
                    aggregate_group_name
                    and item.name == 'grupo_pesquisa'
                    and col.name == 'nome'
                )
                else 'full'
            )
            entity.columns.append(
                CatalogColumn(
                    entity_id=entity.id,
                    name=col.name,
                    visible=True,
                    present=True,
                    searchable=col.searchable,
                    access=access,
                    enum_values=enums_map.get((
                        item.name.lower(),
                        col.name.lower(),
                    )),
                )
            )
        oda_entities.append(entity)

    simcc_researcher = CatalogEntity(
        datasource_id='simcc',
        schema_name=schema_name,
        name='researcher',
        visible=True,
        queryable=True,
        present=True,
    )
    simcc_researcher.columns = [
        CatalogColumn(
            entity_id=simcc_researcher.id,
            name='id',
            visible=True,
            present=True,
        ),
        CatalogColumn(
            entity_id=simcc_researcher.id,
            name='lattes_id',
            visible=True,
            present=True,
        ),
        CatalogColumn(
            entity_id=simcc_researcher.id,
            name='name',
            visible=True,
            present=True,
            searchable=True,
        ),
    ]
    link = ResolvedLink(
        id=uuid4(),
        from_datasource_id='oda',
        from_entity=f'{schema_name}.pesquisador',
        from_column='lattes_id',
        to_datasource_id='simcc',
        to_entity=f'{schema_name}.researcher',
        to_column='lattes_id',
        description=None,
        enabled=True,
        active=True,
    )
    return build_federated_schema(
        [
            (
                CatalogDataSource(
                    id='oda', name='ODA', connection_env='ODA_DATABASE_URL'
                ),
                oda_entities,
            ),
            (
                CatalogDataSource(
                    id='simcc',
                    name='Simcc',
                    connection_env='SIMCC_DATABASE_URL',
                ),
                [simcc_researcher],
            ),
        ],
        [link],
    )
