## ADDED Requirements

### Requirement: Ferramenta build_dataset condicionada à configuração
A ferramenta `build_dataset` SHALL ser oferecida ao modelo somente quando `SIMCC_API_URL` estiver configurada. Sem a URL, a ferramenta MUST NOT ser registrada.

#### Scenario: URL configurada
- **WHEN** `SIMCC_API_URL` tem valor
- **THEN** `build_dataset` está entre as ferramentas do modelo

#### Scenario: URL vazia
- **WHEN** `SIMCC_API_URL` está vazia
- **THEN** `build_dataset` não está entre as ferramentas do modelo

### Requirement: Validação da spec pelo catálogo de tabelas
`build_dataset` SHALL conferir grão, tipo de produção e colunas no catálogo do simcc-back antes de pedir a prévia. Chave fora do catálogo para o grão MUST ser recusada, com a lista das chaves válidas.

#### Scenario: Coluna inexistente
- **WHEN** a spec traz uma coluna que o grão não aceita
- **THEN** a ferramenta recusa, cita a coluna e lista as colunas válidas, sem chamar a prévia

#### Scenario: Coluna de outro tipo de produção
- **WHEN** a spec do grão `production` usa coluna que o tipo informado não aceita
- **THEN** a ferramenta recusa e lista só as colunas desse tipo

### Requirement: Prévia da tabela e bloco dataset
Com a spec válida, `build_dataset` SHALL pedir a prévia ao simcc-back e criar um bloco `dataset` com a spec, as colunas, até 10 linhas, o total e os avisos. As linhas mostradas ao modelo MUST ir em `<untrusted_database_data>`, mascaradas. Avisos, mensagens de recusa e rótulos vindos do simcc-back MUST passar pela mesma sanitização (máscara, escape das tags de quarentena e truncamento), inclusive no resumo do histórico.

#### Scenario: Prévia com sucesso
- **WHEN** o simcc-back devolve a prévia
- **THEN** o bloco `dataset` é criado e o modelo recebe o total, os avisos e o `block_index`

#### Scenario: Dados pessoais na prévia
- **WHEN** uma célula da prévia contém e-mail ou CPF
- **THEN** o valor aparece mascarado no bloco e no que o modelo recebe

### Requirement: Recusa do simcc-back
Quando o simcc-back responder 422 (`invalid_column`, `invalid_filter` ou `validation_error`), `build_dataset` SHALL devolver ao modelo a mensagem e os detalhes, sem criar bloco.

#### Scenario: Filtro inválido no grão
- **WHEN** o simcc-back responde 422 `invalid_filter`
- **THEN** o modelo recebe a mensagem e os detalhes, e nenhum bloco é criado

### Requirement: Falhas do serviço de tabelas
Tempo limite, indisponibilidade e resposta inesperada do simcc-back SHALL virar mensagem em português para o modelo. A mensagem MUST NOT repetir a URL configurada.

#### Scenario: Serviço fora do ar
- **WHEN** a conexão com o simcc-back falha
- **THEN** o modelo recebe a mensagem de indisponibilidade, sem a URL

### Requirement: Catálogo em cache
O catálogo de tabelas SHALL ficar em cache de memória por 10 minutos por URL base. Dentro do prazo, novas chamadas MUST NOT consultá-lo de novo.

#### Scenario: Duas tabelas seguidas
- **WHEN** duas chamadas de `build_dataset` ocorrem dentro do prazo
- **THEN** o catálogo é buscado uma só vez

### Requirement: build_dataset no orçamento de consultas
Cada chamada de `build_dataset` SHALL contar no limite de consultas por chamada. Excedido o limite, a ferramenta MUST recusar antes de qualquer acesso HTTP.

#### Scenario: Limite excedido
- **WHEN** `build_dataset` é chamada além de `QUERY_MAX_PER_CALL`
- **THEN** a chamada é recusada sem acessar o simcc-back

### Requirement: Orientação do prompt para tabelas
O prompt SHALL orientar o uso de `build_dataset` em pedidos de planilha, tabela para baixar ou listas grandes, com chaves do catálogo. Deve dizer que o download é feito na página "Exportar dados" do SimCC, por administradores, e pedir os avisos de deduplicação dos grãos coletivos.

#### Scenario: Regras de ferramenta
- **WHEN** o prompt de sistema é montado
- **THEN** ele cita `build_dataset`, a página "Exportar dados" e a repetição de produções em grãos coletivos
