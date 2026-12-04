# Loja distribuída da FURB

A vitrine consulta o Catálogo por HTTP. O Catálogo lê nomes e preços de `Catalogo/data/produtos.json` e consulta no Redis os saldos publicados pelo Estoque. Ao receber uma compra, Pedidos devolve um ID para acompanhamento. A reserva e o pagamento seguem pelo RabbitMQ. O Estoque registra as reservas no MySQL, Pagamentos registra as tentativas no SQLite e Pedidos usa seu próprio Redis para sessões, compras e publicações pendentes.

## Arquitetura

```mermaid
flowchart LR
    navegador[Navegador] --> loja["SiteLoja · React e Vue"]
    loja -->|Produtos| catalogo["Catálogo · Go"]
    loja -->|Sessão e compras| pedidos["Pedidos · Java"]
    pedidos -->|Preços e saldos| catalogo
    pedidos <-->|Intenções e resultados| broker[RabbitMQ]
    broker <-->|Reservas e pagamentos| estoque["Estoque · C#"]
    broker <-->|Intenções, reservas e pagamentos| pagamentos["Pagamentos · Python"]
    pagamentos --> sqlite[(SQLite)]
    subgraph MiniStack
        mysql[(RDS MySQL)]
        saldos[(ElastiCache Redis de saldos)]
        registros[(ElastiCache Redis de Pedidos)]
    end
    estoque --> mysql
    estoque -->|Publica saldos| saldos
    catalogo -->|Consulta saldos| saldos
    pedidos --> registros
```

## Executar com Docker Compose

1. Na raiz do projeto, use Docker com contêineres Linux e Docker Compose. O arquivo `.env.example` lista os valores padrão. Ajuste o `.env` local para o login do SiteLoja e para as credenciais de uma instância MySQL existente. Com `GOOGLE_CLIENT_ID` vazio, a vitrine permite consultar produtos e montar a sacola, mas o checkout pelo navegador exige a configuração do login.
2. Em um ambiente novo, execute `docker compose up -d --build`. O MiniStack usa o socket do Docker para criar os contêineres dos mecanismos na rede do projeto. A primeira inicialização inclui o download das imagens e a criação do banco.
3. Acompanhe `docker compose logs -f provisionar`. O processo termina com código zero após conectar ao MySQL, aplicar os scripts SQL e testar o Redis. Depois da primeira sincronização feita por Estoque, consulte `http://localhost:8081/produtos` ou abra a vitrine em `http://localhost:8080`.

Para inspecionar os recursos pela API local:

```sh
docker compose exec ministack awslocal rds describe-db-instances
docker compose exec ministack awslocal elasticache describe-cache-clusters --show-cache-node-info
```

O script `infra/ministack/provisionar.py` usa o SDK AWS com `AWS_ENDPOINT_URL=http://ministack:4566`. Reutiliza a instância e os dois clusters identificados por `RDS_INSTANCE_ID`, `CACHE_CLUSTER_ID` e `PEDIDOS_CACHE_CLUSTER_ID` e descobre seus endereços pelas APIs. O RDS conserva os dados em um volume do Docker com `RDS_PERSIST=1`. Os metadados ficam no volume `ministack_state`. O emulador usa uma identidade estável por projeto Compose para reconhecer os contêineres dos mecanismos após reinícios. Estoque recompõe o cache de saldos a partir do MySQL. Para rodar duas lojas no mesmo Docker, atribua IDs de recursos e portas distintos a cada projeto.

Se precisar atualizar os endereços após reiniciar o MiniStack, aguarde o serviço ficar saudável e execute `docker compose run --rm --no-deps provisionar`. O script grava os endereços no volume `endpoints`. Se eles mudaram, execute `docker compose restart pedidos estoque catalogo` para que os serviços releiam a configuração.

## Login e compra

1. No Google Auth Platform, configure a tela de consentimento e crie um cliente OAuth do tipo **Aplicativo da Web**. Cadastre as contas de teste se o aplicativo estiver em modo de teste. [Configuração do cliente Web](https://developers.google.com/identity/gsi/web/guides/get-google-api-clientid)
2. Para a configuração padrão do Compose, cadastre as origens JavaScript `http://localhost` e `http://localhost:8080`. Se alterar `SITELOJA_PORT`, cadastre a origem com a porta escolhida. Para usar o Vite, cadastre também a origem mostrada pelo servidor de desenvolvimento, normalmente `http://localhost:5173`.
3. Defina `GOOGLE_CLIENT_ID` no `.env` da raiz e execute `docker compose up -d --build` para aplicar a configuração. Em HTTPS, use também `SESSION_COOKIE_SECURE=true`.
4. Abra a vitrine, adicione um produto à sacola e clique em **Finalizar compra**. Entre com o Google, confirme a compra e acompanhe o ID em **Meus pedidos**.

A vitrine consulta `GET /auth/sessao` para obter o nonce de login e o token CSRF. Depois de autenticar o comprador em `POST /auth/google`, consulta novamente a sessão e usa o novo token em `X-CSRF-TOKEN` nos POSTs. Para autenticar chamadas a `/pedidos` por Bearer, configure `OIDC_ISSUER_URI`. A audiência esperada vem de `OIDC_AUDIENCE`, com padrão `pedidos`.

| Requisição autenticada | Resposta                                                                                     |
| ---------------------- | -------------------------------------------------------------------------------------------- |
| `POST /pedidos`        | Aceita a compra com `202 Accepted`. Devolve o ID no corpo e a URL de consulta em `Location`. |
| `GET /pedidos/{id}`    | Retorna o estado da compra. Um UUID desconhecido ou de outro comprador produz `404`.         |
| `GET /pedidos`         | Lista as compras do comprador, começando pela mais recente.                                  |

Para comprar duas unidades do produto `bosque`, envie este corpo em `POST /pedidos` com `Content-Type: application/json`.

```json
{"itens":[{"produtoId":"bosque","quantidade":2}]}
```

Para repetir uma tentativa após uma falha de conexão, envie o mesmo UUID no cabeçalho `Idempotency-Key` desde a primeira chamada. Se a compra já foi registrada para o mesmo comprador, produtos e quantidades, a API retorna `200` com o pedido existente. Reutilizar essa chave para outro comprador ou outra composição de itens válida retorna `409`.

## Eventos da compra

| Evento                      | Produtor   | Destino e efeito                                                                                          |
| --------------------------- | ---------- | --------------------------------------------------------------------------------------------------------- |
| `ORDER.PAYMENT`             | Pedidos    | Estoque tenta reservar os itens. Pagamentos guarda a intenção de cobrança.                                |
| `ESTOQUE.RESERVA.RESULTADO` | Estoque    | Pagamentos recebe aprovações e recusas. Pedidos também recebe a recusa para informar qual produto faltou. |
| `PAYMENT.CONFIRMED`         | Pagamentos | Estoque efetiva a reserva e Pedidos exibe `EM_SEPARACAO`. Uma cópia fica na fila de e-mail.               |
| `PAYMENT.FAILED`            | Pagamentos | Estoque devolve o saldo e Pedidos registra a recusa ou a expiração.                                       |

Pedidos grava a compra e a intenção pendente na outbox do Redis antes de responder ao cliente. Pagamentos correlaciona a intenção e a reserva pelo ID da compra, em qualquer ordem, e só agenda a cobrança após a aprovação da reserva. O `correlationId` acompanha a compra inteira. O `messageId` identifica cada evento e permanece o mesmo nas reentregas. Cada consumidor grava o recibo junto com o efeito da mensagem antes do ACK. [Contrato JSON dos eventos](contracts/evento-v1.schema.json)

## Health checks

Use `docker compose ps -a` para ver as réplicas em execução e o código de saída das tarefas `provisionar` e `topologia`. As portas da tabela são as padrão. Estoque e Pagamentos expõem suas sondas apenas dentro da rede Docker.

| Serviço    | Endpoint no Compose                     | O que o check verifica                                                                                                                  |
| ---------- | --------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| SiteLoja   | `http://localhost:8080/health`          | O Nginx consegue servir o arquivo inicial da vitrine.                                                                                   |
| Catálogo   | `http://localhost:8081/health`          | Lê os metadados do JSON e os saldos do Redis. Um catálogo sem produtos disponíveis também retorna `200`.                                |
| Pedidos    | `http://localhost:8082/actuator/health` | Saúde agregada do Spring Boot, incluindo a conexão com o RabbitMQ. Durante uma queda do broker, a API ainda aceita pedidos pela outbox. |
| Estoque    | `http://estoque:8083/health`            | A réplica registrou os consumidores e consegue acessar RabbitMQ, MySQL e Redis.                                                         |
| Pagamentos | `http://pagamentos:8084/health`         | O consumidor completou um ciclo com as duas filas e o SQLite nos últimos cinco segundos.                                                |

Para consultar a sonda de uma réplica específica, execute `docker compose exec --index 1 estoque dotnet Estoque.dll healthcheck` e confira o código de saída. O RabbitMQ verifica a conectividade e a porta de gerenciamento. Depois de uma inicialização bem-sucedida, `provisionar` e `topologia` aparecem como `Exited (0)`.

## Configuração por ambiente

Copie `.env.example` para um arquivo do ambiente, por exemplo `.env.homologacao`, ajuste os valores e execute `docker compose --env-file .env.homologacao -p loja-homologacao up -d --build`. Esse arquivo fica fora do Git. Use o mesmo arquivo e nome de projeto nos comandos seguintes. Para manter dois projetos em paralelo, atribua valores distintos a `RDS_INSTANCE_ID`, `CACHE_CLUSTER_ID`, `PEDIDOS_CACHE_CLUSTER_ID`, `MINISTACK_PORT`, `SITELOJA_PORT`, `CATALOGO_PORT` e `PEDIDOS_PORT`.

- `PEDIDOS_URL` e `CATALOGO_URL` são endereços internos, acessíveis aos contêineres. O navegador continua usando a origem da vitrine.
- `MYSQL_ENDPOINT` define o MySQL usado por Estoque. `REDIS_ADDR` define o Redis de saldos usado por Estoque e Catálogo. Em branco, os serviços leem os endereços do volume `endpoints`. Pedidos recebe o endereço de seu Redis em `/endpoints/pedidos.properties`. O provisionador obtém o endpoint da API, a região e as credenciais AWS pelo ambiente.
- `RABBITMQ_HOST`, `RABBITMQ_PORT`, `RABBITMQ_USER` e `RABBITMQ_PASSWORD` configuram a conexão AMQP de Pedidos, Estoque e Pagamentos. A tarefa `topologia` usa a API HTTP do mesmo broker na porta 15672. `FILA_*` e `EXCHANGE_*` definem os nomes físicos das filas e exchanges. `RABBITMQ_DLQ` nomeia a fila de mensagens rejeitadas após o limite de tentativas.

Os padrões preservam a topologia existente. Alterar um nome cria um novo destino. Em uma instalação com tráfego, drene as filas afetadas e remova os bindings antigos na troca para evitar que o fanout continue acumulando cópias nas filas anteriores.

## Concorrência e réplicas

Para executar duas instâncias da API, configure `PEDIDOS_REPLICAS=2` e execute `docker compose up -d --build`. O Nginx do SiteLoja publica a porta externa de Pedidos e encaminha as requisições às réplicas. Sessões, compras, recibos e outbox ficam no Redis dedicado. O cenário `python testes/broker.py` envia a mesma chave de checkout às duas réplicas durante a queda do broker e verifica um único aceite.

O Compose inicia três réplicas do Estoque na fila `estoque.reservar`. Para ajustar a quantidade, configure `ESTOQUE_REPLICAS` no `.env` e execute `docker compose up -d estoque`.

Quando duas réplicas disputam a última unidade, o MySQL só permite a baixa se `qnt_estoque >= @qtd` no momento da atualização. Cada réplica percorre os produtos em ordem de ID. Se faltar um item, a transação desfaz as baixas parciais daquele pedido.

Para demonstrar R2, R4, F5 e F8, execute `python testes/concorrencia.py` na raiz com Python 3 e Docker em execução. Em um projeto isolado, o teste envia 100 compras de uma unidade para um produto com saldo dez. O resultado esperado é dez vendas, 90 recusas e saldo zero. O script verifica a distribuição dos pedidos entre as três réplicas e compara os pedidos efetivados e os pagamentos publicados antes e depois de seis duplicatas.

A sonda de concorrência herda `PYTHONOPTIMIZE=2` da imagem do MiniStack. Nessa sonda, o Python omite as asserções que conferem o saldo zero no MySQL e a contagem exata de recusas. As comparações executadas pelo processo principal continuam ativas quando ele roda com Python sem otimização. [Teste de concorrência](testes/concorrencia.py) · [Configuração da imagem usada no Compose](https://raw.githubusercontent.com/ministackorg/ministack/v1.5.39/Dockerfile)

## Falha do gateway e aprovação tardia (F1 e F7)

| Cenário                     | `PAGAMENTO_LATENCIA_SEGUNDOS` | `PAGAMENTO_FALHA_PERCENTUAL` | `PAGAMENTO_PRAZO_SEGUNDOS` |
| --------------------------- | ----------------------------: | ---------------------------: | -------------------------: |
| Compra aprovada (padrão)    |                             1 |                            0 |                         30 |
| F1 · Recusa do gateway      |                             2 |                          100 |                         30 |
| F7 · Aprovação após o prazo |                            15 |                            0 |                          3 |

Com a loja em execução, aplique os valores do cenário no `.env` e execute `docker compose up -d --no-deps pagamentos`. Anote o saldo de um produto em `GET /produtos` e compre uma unidade. Em F1, **Meus pedidos** mostra a recusa. Em F7, o pedido expira 3 segundos após o agendamento da cobrança. Nos dois casos, Estoque compensa a reserva. Sem outra compra do mesmo item, o saldo volta ao valor inicial. Em F7, a aprovação simulada chega 15 segundos após o agendamento. Confira o estorno pelo ID do pedido em `docker compose logs pagamentos`. Ao terminar, restaure os valores padrão e execute novamente o comando do Compose.

## Reentrega e duplicatas (F2 e F3)

Execute `python testes/reentrega.py` na raiz. O teste pausa o Redis, observa a reserva já gravada no MySQL e derruba o Estoque antes do ACK. Após o reinício, verifica a reentrega e publica mais cinco cópias da mesma mensagem. O saldo deve cair uma única vez e Pagamentos deve registrar uma única tentativa.

## API assíncrona e indisponibilidade do RabbitMQ

Para demonstrar R3, R6 e F6, execute `python testes/broker.py` na raiz. O teste usa nomes próprios para filas e exchanges, interrompe o RabbitMQ de um projeto isolado por pelo menos 30 segundos, faz três compras pela API e consulta os IDs durante a indisponibilidade. Verifica os health checks antes, durante e após a queda. Ao religar o broker, confere a publicação dos pedidos pendentes, o saldo, os pagamentos e as confirmações na fila de e-mail.

Durante a queda, o teste exige que três pedidos distintos fiquem consultáveis como `CRIADA` e pendentes na outbox. Para a mesma chave enviada às duas réplicas, exige uma resposta `202` e outra `200`. Após a reconexão, confere quatro compras em `EM_SEPARACAO`, incluindo a compra de controle, outbox vazia, saldo final de seis unidades e recuperação dos serviços sem reinício.

## Mensagem inválida (F4)

A tarefa `topologia` configura oito filas de consumo como *quorum queues* no RabbitMQ 4.4.1. Com os padrões `MENSAGEM_MAX_TENTATIVAS=3`, `RETRY_MIN_MS=5000` e `RETRY_MAX_MS=10000`, uma mensagem inválida rejeitada com reenvio volta a ficar disponível após 5 segundos na primeira falha e 10 na segunda. Na terceira falha, a cópia segue para `RABBITMQ_DLQ` (padrão `loja.dlq`). A fila de e-mail recebe confirmações e fica fora dessa política.

O volume `rabbitmq_data` conserva as mensagens em espera e na DLQ quando o processo do broker cai. Os produtores publicam mensagens persistentes com confirmação. A política de dead-lettering usa `at-least-once` e `reject-publish`: a origem aguarda o aceite da DLQ. Uma reentrega pode ser duplicada. A DLQ conserva corpo, `messageId`, `correlationId` e a fila de origem em `x-death`; os consumidores registram o motivo nos logs. Falta de estoque e pagamento recusado continuam resultados de negócio.

**Volumes anteriores com filas clássicas.** A tarefa `topologia` interrompe a inicialização se encontrar uma das oito filas de consumo com tipo clássico. Confira os tipos e as entregas com `docker compose exec rabbitmq rabbitmqctl list_queues name type messages_ready messages_unacknowledged consumers`. Para migrar, suspenda os checkouts, drene a outbox e as filas com a instalação anterior e pare os consumidores. Para cada fila clássica de consumo já vazia e sem consumidores, execute `docker compose exec rabbitmq rabbitmqctl delete_queue NOME --if-empty --if-unused`. Ao subir a loja com `docker compose up -d --build`, `topologia` recria as filas removidas como quorum. Preserve o volume, a DLQ e a fila de e-mail.

Execute `python testes/mensagem_invalida.py` para reproduzir F4. Nesse projeto isolado, o script configura esperas de 12 e 24 segundos, derruba o broker durante a primeira espera e verifica os intervalos pelos logs. Também confere as oito cópias na DLQ e a confirmação da compra válida seguinte. [Teste F4](testes/mensagem_invalida.py)


## Dados de uma instalação anterior

Se a instalação anterior gravava pedidos em arquivos, pare as instâncias antigas de Pedidos e localize o volume com `docker volume ls --filter label=com.docker.compose.volume=pedidos_resultados`. Substitua `VOLUME_ANTIGO` pelo nome encontrado. O importador preserva o histórico, os recibos e as intenções pendentes, e pode ser executado novamente após uma interrupção.

```sh
docker compose stop pedidos
docker compose up -d provisionar
docker compose wait provisionar
docker compose run --rm --no-deps -v VOLUME_ANTIGO:/legado:ro --entrypoint python provisionar /infra/migrar_pedidos.py
```

Quando o importador terminar com código zero, execute `docker compose up -d --build`. As sessões da instalação anterior exigem novo login.

O provisionador aplica os scripts de `mysql/init` por ordem de nome. `python testes/schema_estoque.py` cria um projeto Docker isolado, reproduz a versão anterior do enum de reservas e reaplica os scripts duas vezes. A sonda também herda `PYTHONOPTIMIZE=2`. Erros SQL interrompem a execução, mas as asserções que comparam reservas, recibos e saldos são omitidas.

Um banco novo recebe os seis produtos de demonstração. Se for migrar um MySQL de uma instalação anterior, identifique o volume usado naquela instalação, suspenda os checkouts, aguarde o processamento das mensagens pendentes e pare os consumidores. Exporte o schema `loja` com as tabelas de produtos, reservas e, quando existir, `estoque_evento`, que contém os recibos de deduplicação.

Com os consumidores parados, execute `docker compose up -d provisionar` e `docker compose wait provisionar`. Após o provisionamento terminar com sucesso, restaure o dump no novo MySQL e execute `docker compose run --rm --no-deps provisionar` para reaplicar os scripts. Confira saldos, reservas e recibos antes de iniciar a loja. Ao iniciar, Estoque recompõe o cache de saldos. [Scripts de criação e migração do banco](mysql/init)

Documentação do emulador: [RDS](https://ministack.org/docs/services/rds), [ElastiCache](https://ministack.org/docs/services/elasticache) e [rede e persistência](https://ministack.org/docs/configuration).
