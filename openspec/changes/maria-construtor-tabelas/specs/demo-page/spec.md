## ADDED Requirements

### Requirement: Demo do bloco dataset
A demo SHALL renderizar o bloco `dataset` com título, total de linhas, prévia curta e avisos, e incluí-lo no exemplo do contrato de blocos.

#### Scenario: Bloco dataset no chat
- **WHEN** a resposta traz um bloco `dataset`
- **THEN** a demo mostra o título, o total, a tabela de prévia e os avisos

#### Scenario: Exemplo do contrato
- **WHEN** a aba de contrato de blocos é aberta
- **THEN** o exemplo inclui um bloco `dataset` renderizado e seu JSON
