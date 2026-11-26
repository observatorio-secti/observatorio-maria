# Tasks

## 1. Validação federada e escopo ODA
- [x] 1.1 Parametrizar `apply_oda_simcc_scope` em `row_scope.py` para qualificar tabelas `oda` no fluxo federado DuckDB sem alterar outras fontes.
- [x] 1.2 Generalizar `oda_validation.py` e `_check_aggregate_columns` para operar sobre chaves federadas (`fonte.schema.tabela`) e `FederatedSchema.enum_values`.
- [x] 1.3 Remover o bloqueio de `oda` em `federated_validator.py` e aplicar o recorte SIMCC também na consulta de cobertura (`_coverage_query`).
- [x] 1.4 Atualizar e executar os testes de validação e execução DuckDB (`test_oda_scope.py`, `test_query_federation.py`).

## 2. Catálogo e documentação
- [x] 2.1 Adicionar a ligação `oda:public.pesquisador.lattes_id` → `simcc:public.researcher.lattes_id` e vínculos de conceitos em `catalog/concepts.yaml`.
- [x] 2.2 Atualizar instruções em `catalog/oda.yaml` e `catalog/simcc.yaml` (incluindo esclarecimento sobre `institution.acronym`).
- [x] 2.3 Atualizar `openspec/specs/data-querying/spec.md`, `README.md` e `docs/deploy.md`, além de `test_catalog_concepts_yaml.py`.
