import base64
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


def configurar():
    env = os.environ
    tentativas = int(env["MENSAGEM_MAX_TENTATIVAS"])
    minimo = int(env["RETRY_MIN_MS"])
    maximo = int(env["RETRY_MAX_MS"])
    if tentativas < 1 or not 0 < minimo <= maximo:
        raise ValueError("Verifique MENSAGEM_MAX_TENTATIVAS, RETRY_MIN_MS e RETRY_MAX_MS")
    credencial = base64.b64encode(f"{env['RABBITMQ_USER']}:{env['RABBITMQ_PASSWORD']}".encode()).decode()

    def api(metodo, caminho, dados=None):
        req = Request(f"http://{env['RABBITMQ_HOST']}:15672/api/{caminho}", method=metodo,
                      headers={"Authorization": "Basic " + credencial, "Content-Type": "application/json"},
                      data=json.dumps(dados).encode() if dados is not None else None)
        try:
            with urlopen(req, timeout=30) as resposta:
                return resposta.read()
        except HTTPError as erro:
            raise RuntimeError(f"{metodo} {caminho}: {erro.code} {erro.read().decode()}") from erro

    rotas = {
        "EXCHANGE_PEDIDO": [("FILA_ESTOQUE_RESERVAR", ""), ("FILA_PAGAMENTOS_INTENCAO", "")],
        "EXCHANGE_RESERVA": [("FILA_PAGAMENTOS_RESERVA", "RESERVADA"), ("FILA_PAGAMENTOS_RESERVA", "RECUSADA"),
                             ("FILA_PEDIDOS_RECUSADA", "RECUSADA")],
        "EXCHANGE_CONFIRMADO": [("FILA_ESTOQUE_CONFIRMADO", ""), ("FILA_PEDIDOS_CONFIRMADO", ""),
                                ("FILA_EMAIL_CONFIRMADO", "")],
        "EXCHANGE_FALHOU": [("FILA_ESTOQUE_FALHOU", ""), ("FILA_PEDIDOS_FALHOU", "")],
    }
    ativas = {env[fila] for destinos in rotas.values() for fila, _ in destinos if fila != "FILA_EMAIL_CONFIRMADO"}
    dlq = env["RABBITMQ_DLQ"]
    email = env["FILA_EMAIL_CONFIRMADO"]
    if len(ativas | {dlq, email}) != 10 or "" in ativas | {dlq, email}:
        raise ValueError("As oito filas consumidoras, a DLQ e a fila de e-mail precisam de nomes distintos")

    existentes = {q["name"]: q for q in json.loads(api("GET", "queues/%2F"))}
    for nome in ativas:
        if nome in existentes and existentes[nome]["type"] != "quorum":
            raise ValueError(f"A fila {nome} precisa ser migrada para quorum. Consulte a seção RabbitMQ do README.")

    for nome in sorted(ativas | {dlq, email}):
        tipo = existentes.get(nome, {}).get("type", "quorum")
        api("PUT", "queues/%2F/" + quote(nome, safe=""),
            {"durable": True, "auto_delete": False, "arguments": {"x-queue-type": tipo}})

    api("PUT", "policies/%2F/loja-retry", {
        "pattern": "^(" + "|".join(re.escape(fila) for fila in sorted(ativas)) + ")$",
        "apply-to": "quorum_queues", "priority": 10,
        "definition": {"delayed-retry-type": "failed", "delayed-retry-min": minimo,
                       "delayed-retry-max": maximo, "delivery-limit": tentativas - 1,
                       "dead-letter-exchange": "", "dead-letter-routing-key": dlq,
                       "dead-letter-strategy": "at-least-once", "overflow": "reject-publish"},
    })
    for variavel, destinos in rotas.items():
        exchange = quote(env[variavel], safe="")
        tipo = "direct" if variavel == "EXCHANGE_RESERVA" else "fanout"
        api("PUT", "exchanges/%2F/" + exchange,
            {"type": tipo, "durable": True, "auto_delete": False, "internal": False, "arguments": {}})
        for fila, chave in destinos:
            api("POST", f"bindings/%2F/e/{exchange}/q/{quote(env[fila], safe='')}",
                {"routing_key": chave, "arguments": {}})


if __name__ == "__main__":
    configurar()
