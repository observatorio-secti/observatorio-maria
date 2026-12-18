# Tarefas

## 1. Cliente e configuração
- [x] Adicionar `SIMCC_API_URL` em `settings.py`, `.env.example` e na tabela de configuração do README; mover `httpx` para as dependências de execução.
- [x] Criar `query/datasets.py` com `get_catalog()` em cache por TTL, `preview(spec)`, tradução de erros e validação da spec pelo catálogo.
- [x] Testar o cliente com `httpx.MockTransport` (cache, prévia, 422, indisponível, tempo limite).

## 2. Ferramenta e bloco
- [x] Criar `DatasetBlock` em `schemas.py` e incluí-lo no contrato de blocos e no SSE.
- [x] Implementar `build_dataset` em `QueryRunner`, registrada só com `SIMCC_API_URL`, contando no orçamento de consultas, e despachá-la no `ChatService`.
- [x] Resumir blocos `dataset` anteriores com a spec no histórico do modelo.
- [x] Testar recusa por chave inválida, sucesso, orçamento, ferramenta desligada, bloco no schema e histórico.

## 3. Prompt, demo e documentação
- [x] Orientar o uso de `build_dataset` no prompt, com os avisos de deduplicação.
- [x] Renderizar o bloco `dataset` na demo.
- [x] Atualizar README (API, blocos, configuração, estrutura de diretórios, segurança e demo).
- [ ] Verificar a demo no navegador (desktop e celular a 375px).
- [ ] Verificar a ferramenta contra o simcc-back real quando `/v2/datasets` for publicado.
