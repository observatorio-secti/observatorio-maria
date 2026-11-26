# Design

## Decisões

1. Reutilizar `apply_oda_simcc_scope` e `prepare_oda_query` no fluxo de `validate_federated_query` com qualificador dinâmico por catálogo/schema (`"oda"."public"` em produção e `"oda"."main"` nos testes DuckDB+SQLite). Alternativa descartada: criar views ou RLS no banco ODA, pois a Maria não modifica bancos de origem.
2. Aplicar `apply_oda_simcc_scope` também sobre a AST de `_coverage_query` sempre que `oda` for origem ou destino da ligação. Alternativa descartada: calcular cobertura sobre tabelas brutas, o que contaria pesquisadores fora do recorte SIMCC.
3. Executar `_check_cross_source` e `rewrite_match_text` antes de `apply_oda_simcc_scope`, mantendo os nós `exp.Table` originais visíveis para resolução de ligações e colunas pesquisáveis. Alternativa descartada: inspecionar ligações após embrulhar tabelas em subconsultas `SELECT *`, o que quebraria `_column_origin`.
4. Declarar apenas a ligação `oda:public.pesquisador.lattes_id` → `simcc:public.researcher.lattes_id` em `catalog/concepts.yaml`. Alternativa descartada: hidratação em duas etapas limitada a `QUERY_MAX_ROWS`, que impediria agregações completas entre grupos e produções.

## Riscos
- [Risco] Diferença de dialeto entre PostgreSQL e DuckDB nas políticas internas de `row_scope` → Mitigação: usar SQL compatível (`EXISTS`, `ILIKE`, qualificadores por catálogo/schema) e validar com testes reais DuckDB + SQLite.
- [Risco] Regressão em consultas federadas `fomento × simcc` que não envolvem ODA → Mitigação: aplicar `prepare_oda_query` e `apply_oda_simcc_scope` apenas quando `oda` é citada e manter intacta a suíte de federação existente.
- [Risco] Seleção de `p.id` (UUID ODA) ao chamar `show_researchers` em resultado `oda+simcc` → Mitigação: orientar nas instruções de `catalog/oda.yaml` o uso de `r.id` do Simcc ou `lattes_id`.
