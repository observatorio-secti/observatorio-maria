# Estender escopo ODA para consultas federadas (DuckDB)

## What Changes
- Remover o bloqueio de consultas entre fontes para `oda` em `validate_federated_query`, aplicando `apply_oda_simcc_scope`, `prepare_oda_query` e resolução de colunas `aggregate` por escopo no dialeto `duckdb`.
- Aplicar o mesmo recorte SIMCC na consulta auxiliar de cobertura (`_coverage_query`).
- Adicionar a ligação `oda:public.pesquisador.lattes_id` → `simcc:public.researcher.lattes_id` e vincular `oda:public.pesquisador` e `oda:public.instituicao` em `catalog/concepts.yaml`.
- Atualizar instruções de `catalog/oda.yaml` e `catalog/simcc.yaml` (incluindo esclarecimento sobre `institution.acronym`).

### Fora do escopo
- Criar views, roles ou políticas RLS nos bancos externos (ODA ou Simcc).
- Adicionar ligação direta entre `oda` e `fomento`.
- Alterar o comportamento de `show_researchers` para consultas exclusivas de `oda` via `query_data`.

## Why
A Maria precisa cruzar grupos de pesquisa do ODA (recorte SIMCC) com produções científicas, currículos e programas de pós-graduação do Simcc usando o padrão `query_across_sources` via DuckDB, sem duplicar dados nem relaxar o recorte institucional.

## Impact
- Os bancos externos (ODA e Simcc) permanecem estritamente somente leitura; nenhum objeto é criado ou alterado neles.
- Não adiciona novos segredos, variáveis de ambiente ou endpoints sem autenticação.
