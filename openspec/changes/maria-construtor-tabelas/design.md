# Design

## Decisões

1. Cliente `httpx` assíncrono em `query/datasets.py`, com `QUERY_TIMEOUT_SECONDS` como tempo limite. Alternativa descartada: reaproveitar o executor SQL, pois a origem é uma API HTTP e não um banco do catálogo.
2. Catálogo em cache de memória por URL, com TTL de 10 minutos, compartilhado no processo. Alternativa descartada: buscar o catálogo a cada resposta, que acrescentaria uma chamada HTTP a cada pedido de tabela.
3. A ferramenta valida grão, tipo e colunas no catálogo antes da prévia e recusa com a lista das chaves válidas. Alternativa descartada: delegar tudo ao 422 do simcc-back, pois o modelo corrige mais rápido com a lista, e a prévia é cara (até 10 s no back). Filtros, janela e ordem ficam com o simcc-back, para não duplicar regras.
4. `build_dataset` conta no limite de consultas por chamada, como `search_researchers`. Alternativa descartada: isentá-la, pois o back limita prévias por custo, não por quantidade.
5. A ferramenta só é registrada com `SIMCC_API_URL`. Alternativa descartada: oferecê-la sempre e recusar na chamada, o que induziria o modelo a prometer tabelas que não saem.
6. As linhas mostradas ao modelo vão em `<untrusted_database_data>`, mascaradas como os demais resultados. O bloco também é mascarado. Listas viram texto com `; `.
7. O bloco `dataset` no histórico traz a spec em JSON e não recebe identificador `h1`, `h2`…, porque não é reapresentado com `show_table`. Alternativa descartada: restaurá-lo no `ResultStore`, que misturaria uma spec com resultados de consulta.
8. O bloco guarda a spec devolvida pelo simcc-back (com padrões aplicados), reaproveitável na página "Exportar dados". Até 10 linhas da prévia de 50, para manter a mensagem pequena.

## Riscos
- [Risco] O endpoint ainda não existe ou muda o contrato → Mitigação: ferramenta desligada sem `SIMCC_API_URL`; respostas inesperadas viram mensagem de serviço indisponível; testes cobrem o envelope atual.
- [Risco] O modelo inventar colunas → Mitigação: validação pelo catálogo e prompt "não invente colunas".
- [Risco] Soma de linhas de grãos coletivos repetir produções → Mitigação: os avisos do catálogo vão no bloco, e o prompt manda repeti-los.
- [Risco] Dados de pesquisadores no contexto do modelo → Mitigação: quarentena, mascaramento de CPF e e-mail e só 10 linhas.
- [Risco] Cache do catálogo desatualizado por até 10 minutos → Mitigação: recusa local relê o catálogo uma vez; um 422 do back invalida o cache e volta ao modelo com os detalhes.
- [Risco] Endpoints sem autenticação → Mitigação: são públicos no simcc-back; a Maria não envia credenciais.

## Migration Plan
Sem migração de banco. Rollback: esvaziar `SIMCC_API_URL`; blocos `dataset` já gravados continuam válidos e clientes que não os conhecem os ignoram.
