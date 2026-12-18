# Maria monta tabelas para o construtor de tabelas do SimCC

## What Changes
- Nova ferramenta `build_dataset(title, spec)`: a Maria monta a especificação de uma tabela (grão, colunas, filtros, janela de anos e ordem) com o catálogo e a prévia do construtor de tabelas do simcc-back.
- Nova configuração `SIMCC_API_URL`; vazia, a ferramenta não é oferecida ao modelo.
- Novo bloco `dataset` (título, spec, colunas, até 10 linhas, total e avisos) no contrato de blocos e no SSE.
- Blocos `dataset` anteriores entram no histórico do modelo com a spec, para ajustes como "agora adicione patentes".
- O prompt orienta usar `build_dataset` em pedidos de planilha, tabela para baixar e listas grandes, e explica que o download é feito na página "Exportar dados" do SimCC, por administradores.
- A demo renderiza o bloco `dataset`.

## Why
Pedidos de planilhas e listas grandes (muitos pesquisadores, programas, instituições ou grupos, com contagens) não cabem em consultas SQL e tabelas de 100 linhas. O simcc-back já tem um catálogo fechado de colunas e uma prévia; a Maria só precisa escolher chaves válidas e apresentar o resultado.

## Impact
- Depende do construtor de tabelas do simcc-back (`GET /v2/datasets/catalog` e `POST /v2/datasets/preview`), ainda não publicado; os testes usam transporte HTTP simulado. Nenhuma change do repositório fica pendente de arquivamento além de `oda-simcc-grupos`, cujo requisito de `data-querying` esta change não altera.
- Chama endpoints públicos do simcc-back sem autenticação; não toca bancos externos nem segredos. A URL vem de `SIMCC_API_URL`, não é gravada no banco e não aparece em mensagens de erro.
- Adiciona `httpx` às dependências de execução (antes só em desenvolvimento).
- A nova rota de download não existe aqui: a Maria não gera arquivos.

## Fora do escopo
- Gerar ou baixar arquivos (XLSX, CSV, Parquet): é feito no simcc-admin, por administradores.
- Fórmulas, pivôs, médias ou SQL livre sobre a tabela.
- Editar o catálogo de colunas do simcc-back.
- Autenticação do cliente do construtor de tabelas.
