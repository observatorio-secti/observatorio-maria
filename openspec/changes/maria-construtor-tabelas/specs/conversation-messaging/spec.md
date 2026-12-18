## ADDED Requirements

### Requirement: Bloco dataset
O contrato de blocos SHALL incluir `dataset` com `title`, `source` (`simcc`), `spec`, `columns` (`key`, `label`, `type`), `rows` (até 10), `total_rows` e `notices`. O bloco MUST seguir a ordem e o posicionamento dos demais blocos de dados.

#### Scenario: Bloco na resposta
- **WHEN** o modelo chama `build_dataset` com sucesso
- **THEN** a mensagem traz um bloco `dataset` válido, também nos fragmentos `content.delta` do streaming

#### Scenario: Tipo desconhecido no cliente
- **WHEN** um cliente antigo recebe o bloco `dataset`
- **THEN** ele pode ignorá-lo sem afetar os demais blocos

### Requirement: Bloco dataset no histórico do modelo
Um bloco `dataset` anterior SHALL entrar no histórico do modelo com a spec em JSON, as colunas, o total e os avisos. Ele MUST NOT consumir identificador de resultado (`h1`, `h2`…).

#### Scenario: Ajuste da tabela anterior
- **WHEN** a pessoa pede "agora adicione patentes" depois de um bloco `dataset`
- **THEN** o modelo recebe a spec anterior no histórico e pode editá-la

#### Scenario: Identificadores de resultado
- **WHEN** um bloco `dataset` precede um gráfico no histórico
- **THEN** o gráfico mantém o identificador que teria sem o bloco `dataset`
