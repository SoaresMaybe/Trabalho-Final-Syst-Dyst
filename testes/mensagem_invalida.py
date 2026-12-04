from collections import defaultdict
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import UUID, uuid4, uuid5


def casos(compra):
    for tipo, filas in (
        ("ORDER.PAYMENT", ["estoque.reservar", "pagamentos.intencao"]),
        ("ESTOQUE.RESERVA.RESULTADO", ["pagamentos.reserva", "pedidos.reserva-recusada"]),
        ("PAYMENT.CONFIRMED", ["estoque.pagamento-confirmado", "pedidos.pagamento-confirmado"]),
        ("PAYMENT.FAILED", ["estoque.pagamento-falhou", "pedidos.pagamento-falhou"]),
    ):
        mid = str(uuid5(UUID(compra), tipo))
        corpo = b'{"payload":' if tipo == "ORDER.PAYMENT" else json.dumps({
            "type": tipo, "messageId": mid, "correlationId": compra, "occurredAt": "2026-01-01T00:00:00Z", "version": 1,
            "payload": {"pedidoId": compra, "clienteId": "f4", "status": "INVALIDO", "totalCentavos": 3900},
        }).encode()
        yield tipo, filas, mid, corpo


def sondar(modo, compra):
    import pika
    cred = pika.PlainCredentials(os.environ["RABBITMQ_USER"], os.environ["RABBITMQ_PASSWORD"])
    with pika.BlockingConnection(pika.ConnectionParameters("rabbitmq", credentials=cred)) as con:
        canal = con.channel()
        esperadas = {fila: (tipo, mid, corpo) for tipo, filas, mid, corpo in casos(compra) for fila in filas}
        if modo == "pronto":
            try:
                return all(canal.queue_declare(fila, passive=True).method.consumer_count for fila in esperadas)
            except pika.exceptions.ChannelClosedByBroker as e:
                if e.reply_code != 404:
                    raise
                return False
        if modo == "injetar":
            canal.confirm_delivery()
            for tipo, filas, mid, corpo in casos(compra):
                props = pika.BasicProperties(message_id=mid, correlation_id=compra, type=tipo, delivery_mode=2,
                                            content_type="application/json", headers={"teste-f4": "original"})
                if tipo == "ORDER.PAYMENT":
                    canal.basic_publish(tipo, "", corpo, props, mandatory=True)
                else:
                    for fila in filas:
                        canal.basic_publish("", fila, corpo, props, mandatory=True)
            fila = os.environ["FILA_PAGAMENTOS_INTENCAO"]
            entrega, props, _ = canal.basic_get(fila, auto_ack=False)
            assert props.message_id == esperadas[fila][1]
            canal.basic_reject(entrega.delivery_tag, requeue=True)
            assert canal.basic_get(fila)[0] is None
            return time.time()
        dlq = os.environ["RABBITMQ_DLQ"]
        recebidas = set()
        fim = time.monotonic() + 90
        while recebidas != esperadas.keys():
            entrega, props, corpo = canal.basic_get(dlq, auto_ack=False)
            if entrega is None:
                if time.monotonic() >= fim:
                    raise AssertionError(f"Cópias ausentes na DLQ: {esperadas.keys() - recebidas}")
                time.sleep(0.2)
                continue
            morte = props.headers["x-death"][0]
            assert morte["reason"] == "delivery_limit" and morte["count"] == 1, morte
            fila = morte["queue"]
            assert fila not in recebidas and esperadas[fila] == (props.type, props.message_id, corpo)
            assert props.correlation_id == compra and props.delivery_mode == 2
            assert "loja-tentativas" not in props.headers
            assert props.headers["teste-f4"] == "original"
            recebidas.add(fila)
            canal.basic_ack(entrega.delivery_tag)
        assert canal.queue_declare(dlq, passive=True).method.message_count == 0
        return len(recebidas)


def executar():
    from ambiente import aguardar, projeto_isolado
    from concorrencia import ISSUER
    testes = Path(__file__).resolve().parent
    override = """services:
  pagamentos:
    volumes:
      - ./testes:/testes:ro
  pedidos:
    environment:
      SPRING_SECURITY_OAUTH2_RESOURCESERVER_JWT_JWKSETURI: http://${COMPOSE_PROJECT_NAME}-sonda:8090/jwks.json
"""
    invalida, valida = str(uuid4()), str(uuid4())
    limite = 3
    atraso = 12
    with projeto_isolado("qa-f4", override, ESTOQUE_REPLICAS="1", RABBITMQ_DLQ="loja.dlq",
                         MENSAGEM_MAX_TENTATIVAS=str(limite), RETRY_MIN_MS=str(atraso * 1000),
                         RETRY_MAX_MS=str(2 * atraso * 1000), OIDC_ISSUER_URI=ISSUER,
                         OIDC_AUDIENCE="pedidos") as (projeto, docker, run, comp):
        aux = comp("run", "-d", "--no-deps", "-e", "PYTHONOPTIMIZE=0", "--name", projeto + "-sonda", "-v", f"{testes}:/testes:ro",
                   "--entrypoint", "python", "provisionar", "-m", "http.server", "8090", "--directory", "/tmp/jwks").strip()

        def api(modo, *args):
            return json.loads(run([docker, "exec", aux, "python", "-B", "/testes/broker.py", modo, *args]))

        def pagamentos(script, *args):
            return json.loads(comp("exec", "-T", "pagamentos", "python", "-B", "/testes/" + script, *args))

        api("preparar")
        servicos = ("estoque", "pagamentos", "catalogo", "pedidos")
        comp("build", *servicos, capturar=False)
        injetor = comp("run", "-d", "--no-deps", "--entrypoint", "sleep", "pagamentos", "600").strip()
        broker = comp("ps", "-q", "rabbitmq").strip()
        rejeitada = json.loads(run([docker, "exec", injetor, "python", "-B", "/testes/mensagem_invalida.py",
                                    "injetar", invalida]))
        run([docker, "kill", broker])
        fim = json.loads(run([docker, "inspect", broker]))[0]["State"]["FinishedAt"]
        assert datetime.fromisoformat(fim).timestamp() < rejeitada + atraso, "Broker caiu após a espera"
        comp("start", "rabbitmq")
        comp("up", "-d", "--no-deps", *servicos, capturar=False)
        aguardar(lambda: api("pronto"), True)
        aguardar(lambda: pagamentos("mensagem_invalida.py", "pronto", invalida), True)
        api("comprar", valida)
        assert pagamentos("mensagem_invalida.py", "conferir", invalida) == 8
        aguardar(lambda: api("status", valida), ["EM_SEPARACAO"])
        aguardar(lambda: api("estoque", valida), True)
        aguardar(lambda: pagamentos("broker.py", "pagamentos", valida), True)
        logs = comp("logs", "--timestamps", "--no-color", "estoque", "pagamentos", "pedidos")
        assert "unknown delivery tag" not in logs, "Entrega confirmada ou rejeitada mais de uma vez"
        entregas = defaultdict(list)
        for linha in logs.splitlines():
            falha = re.search(r"Falha de consumo fila=(\S+) id=([\w-]+) pedido=", linha)
            if falha:
                instante = linha.split("|", 1)[1].strip().split()[0]
                entregas[falha.groups()].append(datetime.fromisoformat(instante).timestamp())
        for _, filas, mid, _ in casos(invalida):
            for fila in filas:
                tempos = sorted(entregas[fila, mid])
                if fila == "pagamentos.intencao":
                    tempos.insert(0, rejeitada)
                assert len(tempos) == limite, (fila, tempos)
                for n in range(1, limite):
                    assert tempos[n] - tempos[n - 1] >= atraso * n - 0.5, (fila, tempos)
        print("F4: retry sobreviveu à queda do broker. Três entregas por fila, esperas crescentes, "
              "oito cópias na DLQ e compra válida confirmada.")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        executar()
    else:
        print(json.dumps(sondar(*sys.argv[1:])))
