import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
from uuid import uuid4


def sonda(modo, pedido, message_id):
    if modo == "saldo":
        import pymysql
        host, porta = Path("/endpoints/mysql").read_text().strip().rsplit(":", 1)
        with pymysql.connect(host=host, port=int(porta), user=os.environ["MYSQL_USER"],
                             password=os.environ["MYSQL_PASSWORD"], database="loja") as db, db.cursor() as c:
            c.execute("SELECT qnt_estoque FROM produto WHERE ID='bosque'")
            saldo = c.fetchone()[0]
            c.execute("SELECT status FROM reserva_estoque WHERE pedido_id=%s", (pedido,))
            reserva = c.fetchone()
            c.execute("SELECT count(*) FROM estoque_evento WHERE pedido_id=%s", (pedido,))
            return [saldo, reserva and reserva[0], c.fetchone()[0]]
    if modo in ("endereco", "cache"):
        host, porta = Path("/endpoints/redis").read_text().strip().rsplit(":", 1)
        if modo == "endereco":
            Path("/endpoints/redis-f2").write_text(f"{host}:{porta},asyncTimeout=120000,syncTimeout=120000")
            return socket.gethostbyname(host)
        with socket.create_connection((host, int(porta)), timeout=5) as s, s.makefile("rb") as resposta:
            s.sendall(b"*2\r\n$3\r\nGET\r\n$17\r\nestoque:saldos:v1\r\n")
            tamanho = int(resposta.readline()[1:])
            return json.loads(resposta.read(tamanho))["saldos"]["bosque"]
    if modo == "tentativas":
        with sqlite3.connect("/dados/pagamentos.sqlite3") as db:
            return list(db.execute("SELECT (SELECT count(*) FROM tentativa WHERE pedido=?), "
                                   "(SELECT count(*) FROM evento_recebido), publicado FROM pagamento WHERE pedido=?",
                                   (pedido, pedido)).fetchone())

    import pika
    cred = pika.PlainCredentials(os.environ["RABBITMQ_USER"], os.environ["RABBITMQ_PASSWORD"])
    with pika.BlockingConnection(pika.ConnectionParameters("rabbitmq", credentials=cred)) as con:
        canal = con.channel()
        if modo == "pronto":
            try:
                return all(canal.queue_declare(fila, passive=True).method.consumer_count > 0
                           for fila in ("estoque.reservar", "pagamentos.intencao", "pagamentos.reserva"))
            except pika.exceptions.ChannelClosedByBroker as erro:
                if erro.reply_code == 404:
                    return False
                raise
        if modo == "saidas":
            resultados = []
            while True:
                entrega, props, corpo = canal.basic_get("qa.resultados", auto_ack=True)
                if entrega is None:
                    return resultados
                evento = json.loads(corpo)
                assert evento["messageId"] == props.message_id and evento["correlationId"] == props.correlation_id == pedido
                resultados.append(evento)
        canal.queue_declare("qa.resultados", durable=True)
        canal.queue_bind("qa.resultados", "ESTOQUE.RESERVA.RESULTADO", "RESERVADA")
        evento = {"messageId": message_id, "correlationId": pedido, "type": "ORDER.PAYMENT", "version": 1,
                  "occurredAt": "2026-01-01T00:00:00Z", "payload": {"pedidoId": pedido, "clienteId": "teste-f2",
                  "totalCentavos": 7800, "itens": [{"produtoId": "bosque", "titulo": "Caderno Bosque",
                                                    "quantidade": 2, "valorUnitarioCentavos": 3900}]}}
        canal.confirm_delivery()
        for _ in range(int(modo)):
            canal.basic_publish("ORDER.PAYMENT", "", json.dumps(evento).encode(), mandatory=True,
                                properties=pika.BasicProperties(message_id=message_id, correlation_id=pedido,
                                                                type="ORDER.PAYMENT", delivery_mode=2))


def executar():
    from ambiente import aguardar, projeto_isolado
    codigo = Path(__file__).read_text(encoding="utf-8")
    pedido, message_id = str(uuid4()), str(uuid4())
    override = "services:\n  estoque:\n    environment:\n      REDIS_ADDR_FILE: /endpoints/redis-f2\n"
    with projeto_isolado("qa-r1", override, ESTOQUE_REPLICAS="1") as (projeto, docker, run, comp):
        def probe(container, modo):
            return json.loads(run([docker, "exec", "-i", container, "python", "-", modo, pedido, message_id], codigo))

        redis = None
        pausado = False
        try:
            print(f"Pedido {pedido}; mensagem {message_id}", flush=True)
            aux = comp("run", "-d", "--no-deps", "--entrypoint", "sleep", "provisionar", "3600").strip()
            ip_redis = probe(aux, "endereco")
            rede = json.loads(run([docker, "network", "inspect", projeto + "_default"]))[0]
            redis = next(cid for cid, info in rede["Containers"].items() if info["IPv4Address"].split("/")[0] == ip_redis)
            comp("up", "-d", "--build", "--no-deps", "estoque", "pagamentos", capturar=False)
            pagamentos = comp("ps", "-q", "pagamentos").strip()
            estoque = comp("ps", "-q", "estoque").strip()
            aguardar(lambda: probe(pagamentos, "pronto"), True)
            inicial = probe(aux, "saldo")
            assert inicial == [8, None, 0], inicial
            run([docker, "pause", redis])
            pausado = True
            probe(pagamentos, "1")
            aguardar(lambda: probe(aux, "saldo"), [6, "RESERVADA", 1], 60)
            assert probe(pagamentos, "saidas") == []
            run([docker, "kill", estoque])
            run([docker, "unpause", redis])
            pausado = False
            run([docker, "start", estoque])
            aguardar(lambda: probe(aux, "saldo"), [6, "EFETIVADA", 2])
            assert f"Reentrega de ORDER.PAYMENT {message_id}" in comp("logs", "estoque")
            print("F2: commit observado antes da queda; reentrega confirmada pelo RabbitMQ.", flush=True)
            probe(pagamentos, "5")
            saidas = []

            def contar_saidas():
                saidas.extend(probe(pagamentos, "saidas"))
                return len(saidas)

            aguardar(contar_saidas, 6)
            assert all(s == saidas[0] for s in saidas)
            assert saidas[0]["messageId"] != message_id and saidas[0]["payload"]["status"] == "RESERVADA"
            assert probe(aux, "saldo") == [6, "EFETIVADA", 2]
            assert probe(aux, "cache") == 6
            assert probe(pagamentos, "tentativas") == [1, 2, 1]
            print("F3: cinco duplicatas; uma reserva, uma tentativa de pagamento, saldo 6 no MySQL e no Redis.")
        finally:
            if pausado:
                run([docker, "unpause", redis])


if __name__ == "__main__":
    if len(sys.argv) == 4:
        print(json.dumps(sonda(*sys.argv[1:])))
    else:
        executar()
