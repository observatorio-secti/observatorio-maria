# data-querying Specification

## MODIFIED Requirements

### Requirement: Proteções específicas da fonte ODA
Consultas ODA SHALL usar o critério institucional da API ODA, preservar aliases e junções e validar literais de enum pelos valores sincronizados. Categorias observadas MUST respeitar o recorte. Consultas ODA federadas SHALL ser permitidas somente por ligações declaradas e com o recorte SIMCC aplicado às tabelas ODA e à cobertura. Pesquisadores em consulta exclusiva ODA SHALL ser apresentados em tabela, sem hidratação no Simcc.

#### Scenario: Alias de busca e enum físico
- **WHEN** a consulta ODA usa alias com MATCH_TEXT ou enum com rótulo inválido
- **THEN** a busca válida funciona e o literal inválido é recusado antes da execução

#### Scenario: Categorias somente do recorte
- **WHEN** a sincronização lê valores observados ODA
- **THEN** somente categorias associadas ao recorte SIMCC são guardadas; em falha, valores antigos são descartados

#### Scenario: Consulta ODA entre fontes com ligação
- **WHEN** a consulta federada junta `oda.public.pesquisador` e `simcc.public.researcher` por `lattes_id`
- **THEN** a consulta é aceita com o recorte SIMCC injetado nas tabelas ODA e na consulta de cobertura

#### Scenario: Consulta ODA entre fontes sem ligação
- **WHEN** a consulta federada referencia ODA sem usar uma ligação declarada no catálogo
- **THEN** a consulta é recusada antes de abrir conexão com as fontes

#### Scenario: Apresentação de pesquisadores ODA
- **WHEN** show_researchers recebe resultado exclusivo da fonte ODA
- **THEN** a apresentação usa os dados já consultados em tabela, sem abrir conexão Simcc
