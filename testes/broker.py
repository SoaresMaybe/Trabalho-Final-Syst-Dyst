import json
import os
from pathlib import Path
import sqlite3
import socket
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

from concorrencia import ISSUER, mysql, preparar, requisicao


def sonda(modo, ids):
    if modo == "legado":
        from contextlib import redirect_stdout
        sys.path.insert(0, "/infra")
        from migrar_pedidos import migrar
        id = ids[0]
        raiz = Path("/legado")
        for pasta in ("pedidos", "resultados"):
            (raiz / pasta).mkdir(parents=True, exist_ok=True)
        registro = {"cliente": "cliente-f5", "pedido": {"id": id, "criadoEm": "2026-01-01T00:00:00Z",
                    "status": "CRIADA", "totalCentavos": 100, "itens": [], "produtoIndisponivel": None}}
        recibo = {"messageId": str(uuid4()), "evento": {"pedidoId": id, "clienteId": "cliente-f5",
                  "totalCentavos": 100, "status": "CONFIRMADO", "produtoIndisponivel": None}}
        (raiz / "pedidos" / (id + ".enviado")).write_text(json.dumps(registro))
        (raiz / "resultados" / (recibo["messageId"] + ".json")).write_text(json.dumps(recibo))
        with redirect_stdout(sys.stderr):
            migrar()
            migrar()
    elif modo == "cache":
        linhas = Path("/endpoints/pedidos.properties").read_text().splitlines()
        host = dict(linha.split("=", 1) for linha in linhas)["spring.data.redis.host"]
        return socket.gethostbyname(host)
    elif modo == "saude":
        estados = {}
        for servico, endereco in {
            "siteloja": "siteloja:8080/health", "catalogo": "catalogo:8081/health",
            "pedidos": "pedidos:8082/actuator/health", "estoque": "estoque:8083/health",
            "pagamentos": "pagamentos:8084/health",
        }.items():
            try:
                with urlopen("http://" + endereco, timeout=4) as resposta:
                    estados[servico] = resposta.status
            except HTTPError as erro:
                estados[servico] = erro.code
            except (URLError, TimeoutError, ConnectionError):
                estados[servico] = None
        return estados
    elif modo == "emails":
        import pika
        cred = pika.PlainCredentials(os.environ["RABBITMQ_USER"], os.environ["RABBITMQ_PASSWORD"])
        with pika.BlockingConnection(pika.ConnectionParameters(os.environ["RABBITMQ_HOST"],
                                     int(os.environ["RABBITMQ_PORT"]), credentials=cred)) as conexao:
            canal = conexao.channel()
            mensagens = []
            while True:
                entrega, props, corpo = canal.basic_get(os.environ["FILA_EMAIL_CONFIRMADO"], auto_ack=True)
                if entrega is None:
                    break
                evento = json.loads(corpo)
                assert props.type == evento["type"] == "PAYMENT.CONFIRMED"
                mensagens.append(evento["correlationId"])
            return sorted(mensagens) == sorted(ids)
    elif modo == "preparar":
        preparar()
    elif modo == "pronto":
        try:
            with requisicao() as resposta:
                return resposta.status == 200
        except (URLError, ConnectionError):
            return False
    elif modo == "comprar":
        for id in ids:
            with requisicao(b'{"itens":[{"produtoId":"bosque","quantidade":1}]}', id) as resposta:
                assert resposta.status == 202 and resposta.headers["Location"] == "/pedidos/" + id
                assert json.load(resposta)["id"] == id
    elif modo == "replicas":
        chave, *hosts = ids
        with urlopen(f"http://{hosts[0]}:8082/auth/sessao") as resposta:
            cookie = resposta.headers["Set-Cookie"].split(";", 1)[0]
            nonce = json.load(resposta)["nonce"]
        consulta = Request(f"http://{hosts[1]}:8082/auth/sessao", headers={"Cookie": cookie})
        with urlopen(consulta) as resposta:
            assert "Set-Cookie" not in resposta.headers and json.load(resposta)["nonce"] == nonce

        def criar(host):
            with requisicao(b'{"itens":[{"produtoId":"bosque","quantidade":1}]}', chave, host=host) as resposta:
                assert json.load(resposta)["id"] == chave
                return resposta.status
        with ThreadPoolExecutor(2) as pool:
            respostas = sorted(pool.map(criar, hosts))
        assert respostas == [200, 202], respostas
        for host in hosts:
            with requisicao(caminho="/" + chave, host=host) as resposta:
                assert json.load(resposta)["id"] == chave
    elif modo == "repetir":
        with requisicao(b'{"itens":[{"produtoId":"bosque","quantidade":1}]}', ids[0]) as resposta:
            assert resposta.status == 200 and json.load(resposta)["id"] == ids[0]
    elif modo == "status":
        estados = []
        for id in ids:
            with requisicao(caminho="/" + id) as resposta:
                pedido = json.load(resposta)
                assert pedido["id"] == id
                estados.append(pedido["status"])
        return estados
    elif modo == "estoque":
        with mysql() as db, db.cursor() as c:
            c.execute("SELECT pedido_id FROM reserva_estoque WHERE status='EFETIVADA'")
            efetivados = {row[0] for row in c.fetchall()}
            c.execute("SELECT qnt_estoque FROM produto WHERE ID='bosque'")
            return efetivados == set(ids) and c.fetchone() == (10 - len(ids),)
    elif modo == "pagamentos":
        with sqlite3.connect("/dados/pagamentos.sqlite3") as db:
            linhas = db.execute("SELECT pedido, publicado, resultado FROM pagamento JOIN tentativa USING(pedido)")
            return sorted(linhas) == sorted((id, 1, "CONFIRMADO") for id in ids)
    else:
        raise ValueError(modo)


def executar():
    from ambiente import aguardar, projeto_isolado
    testes = Path(__file__).resolve().parent
    override = """services:
  pagamentos:
    volumes:
      - ./testes:/testes:ro
  pedidos:
    environment:
      SPRING_SECURITY_OAUTH2_RESOURCESERVER_JWT_JWKSETURI: http://${COMPOSE_PROJECT_NAME}-sonda:8090/jwks.json
"""
    nomes = {nome: "qa." + nome.lower() for nome in (
        "EXCHANGE_PEDIDO", "EXCHANGE_RESERVA", "EXCHANGE_CONFIRMADO",
        "EXCHANGE_FALHOU", "FILA_ESTOQUE_RESERVAR", "FILA_PAGAMENTOS_INTENCAO",
        "FILA_PAGAMENTOS_RESERVA", "FILA_PEDIDOS_RECUSADA", "FILA_ESTOQUE_CONFIRMADO",
        "FILA_PEDIDOS_CONFIRMADO", "FILA_EMAIL_CONFIRMADO", "FILA_ESTOQUE_FALHOU",
        "FILA_PEDIDOS_FALHOU",
        "RABBITMQ_DLQ",
    )}
    with projeto_isolado("qa-f6", override, **nomes, SITELOJA_PORT="0", ESTOQUE_REPLICAS="1", PEDIDOS_REPLICAS="2",
                         GOOGLE_CLIENT_ID="qa.apps.googleusercontent.com", OIDC_ISSUER_URI=ISSUER,
                         OIDC_AUDIENCE="pedidos") as (projeto, docker, run, comp):
        aux = comp("run", "-d", "--no-deps", "-e", "PYTHONOPTIMIZE=0", "--name", projeto + "-sonda", "-v", f"{testes}:/testes:ro",
                   "--entrypoint", "python", "provisionar", "-m", "http.server", "8090", "--directory", "/tmp/jwks").strip()

        def probe(modo, *ids):
            return json.loads(run([docker, "exec", aux, "python", "-B", "/testes/broker.py", modo, *ids]))

        def pendentes():
            return set(run([docker, "exec", cache_pedidos, "redis-cli", "--raw", "ZRANGE",
                            "pedidos:pendentes", "0", "-1"]).split())

        def processos():
            containers = comp("ps", "-q", "pedidos", "estoque", "pagamentos").split()
            return {c["Id"]: c["State"]["StartedAt"] for c in json.loads(run([docker, "inspect", *containers]))}

        probe("preparar")
        legado = str(uuid4())
        probe("legado", legado)
        servicos = ["estoque", "pagamentos", "catalogo", "pedidos", "siteloja"]
        comp("up", "-d", "--build", "--no-deps", *servicos, capturar=False)
        saudaveis = dict.fromkeys(servicos, 200)
        aguardar(lambda: probe("saude"), saudaveis)
        containers = comp("ps", "-q", *servicos, "rabbitmq").split()
        endereco = probe("cache")
        membros = json.loads(run([docker, "network", "inspect", projeto + "_default"]))[0]["Containers"]
        cache_pedidos = next(cid for cid, dados in membros.items() if dados["IPv4Address"].split("/")[0] == endereco)

        def saude_docker():
            return [c["State"]["Health"]["Status"] for c in json.loads(run([docker, "inspect", *containers]))]

        aguardar(saude_docker, ["healthy"] * 7)
        aguardar(lambda: probe("pronto"), True)
        assert probe("status", legado) == ["EM_SEPARACAO"]
        inicial, *durante = [str(uuid4()) for _ in range(4)]
        probe("comprar", inicial)
        aguardar(lambda: probe("status", inicial), ["EM_SEPARACAO"])
        originais = processos()
        assert len(originais) == 4
        comp("stop", "rabbitmq")
        inicio = time.monotonic()
        probe("replicas", durante[0], projeto + "-pedidos-1", projeto + "-pedidos-2")
        probe("comprar", *durante[1:])
        probe("repetir", durante[0])
        assert probe("status", *durante) == ["CRIADA"] * len(durante)
        assert pendentes() == set(durante)
        aguardar(lambda: probe("saude"), {**saudaveis, "estoque": 503, "pagamentos": 503, "pedidos": 503})
        time.sleep(max(0, 30 - (time.monotonic() - inicio)))
        print(f"RabbitMQ parado por {time.monotonic() - inicio:.1f}s. Três pedidos aceitos e consultáveis.", flush=True)
        comp("start", "rabbitmq")
        todos = [inicial, *durante]
        aguardar(lambda: probe("status", *todos), ["EM_SEPARACAO"] * len(todos))
        aguardar(pendentes, set())
        aguardar(lambda: probe("saude"), saudaveis)
        aguardar(saude_docker, ["healthy"] * 7)
        aguardar(lambda: probe("estoque", *todos), True)
        aguardar(lambda: json.loads(comp("exec", "-T", "pagamentos", "python", "-B", "/testes/broker.py",
                                        "pagamentos", *todos)), True)
        assert processos() == originais
        assert json.loads(comp("exec", "-T", "pagamentos", "python", "-B", "/testes/broker.py", "emails", *todos))
        print("F6: outbox vazia, quatro compras confirmadas uma vez, saldo seis, serviços reconectados.", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        executar()
    else:
        print(json.dumps(sonda(sys.argv[1], sys.argv[2:])))
