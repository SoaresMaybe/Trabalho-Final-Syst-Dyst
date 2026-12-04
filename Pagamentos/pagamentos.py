import json
import hashlib
import logging
import math
import os
import random
import sqlite3
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import UUID

import pika


INTENCAO = os.getenv("FILA_PAGAMENTOS_INTENCAO", "pagamentos.intencao")
RESERVA = os.getenv("FILA_PAGAMENTOS_RESERVA", "pagamentos.reserva")
CONFIRMADO = "PAYMENT.CONFIRMED"
FALHA = "PAYMENT.FAILED"
EXCHANGE_RESULTADO = {
    CONFIRMADO: os.getenv("EXCHANGE_CONFIRMADO", CONFIRMADO),
    FALHA: os.getenv("EXCHANGE_FALHOU", FALHA),
}


class Saude(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_error(404)
            return
        ciclo = self.server.ultimo_ciclo
        pronto = ciclo is not None and time.monotonic() - ciclo < 5
        self.send_response(200 if pronto else 503)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status":"UP"}' if pronto else b'{"status":"DOWN"}')

    def log_request(self, code="-", size="-"):
        pass


@dataclass(frozen=True)
class Gateway:
    latencia: float
    falha_percentual: float
    prazo: float

    @classmethod
    def configurar(cls):
        latencia = float(os.getenv("PAGAMENTO_LATENCIA_SEGUNDOS", "1"))
        falha = float(os.getenv("PAGAMENTO_FALHA_PERCENTUAL", "0"))
        prazo = float(os.getenv("PAGAMENTO_PRAZO_SEGUNDOS", "30"))
        if not (math.isfinite(latencia) and latencia >= 0 and 0 <= falha <= 100
                and math.isfinite(prazo) and prazo > 0):
            raise ValueError("Latência deve ser não negativa, falha entre 0 e 100 e prazo positivo")
        return cls(latencia, falha, prazo)

    def agendar(self, db, pedido):
        agora = time.time()
        db.execute("""
            INSERT OR IGNORE INTO tentativa (pedido, resposta_em, vence_em, aprovado)
            VALUES (?, ?, ?, ?)
        """, (pedido, agora + self.latencia, agora + self.prazo, random.random() * 100 >= self.falha_percentual))


def id_evento(tipo, pedido):
    digest = hashlib.md5(f"{tipo}:{pedido}".encode(), usedforsecurity=False).digest()
    return str(UUID(bytes=digest, version=3))


def ler_evento(corpo, tipo):
    raiz = json.loads(corpo)
    if not isinstance(raiz, dict):
        raise ValueError("Evento inválido")
    if "pedidoId" in raiz and not {"payload", "messageId", "version"}.intersection(raiz):
        pedido = str(UUID(str(raiz["pedidoId"])))
        return id_evento(tipo, pedido), raiz
    evento = raiz.get("payload")
    if (raiz.get("type") != tipo or type(raiz.get("version")) is not int or raiz["version"] != 1
            or not isinstance(evento, dict) or raiz.get("correlationId") != evento.get("pedidoId")
            or not isinstance(raiz.get("occurredAt"), str)
            or datetime.fromisoformat(raiz["occurredAt"].replace("Z", "+00:00")).tzinfo is None):
        raise ValueError("Envelope incompatível com a entrega")
    cliente = evento.get("clienteId")
    if not isinstance(cliente, str) or not cliente.strip() or len(cliente) > 255:
        raise ValueError("Comprador inválido")
    if tipo == "ORDER.PAYMENT":
        itens = evento.get("itens")
        if not isinstance(itens, list) or not itens:
            raise ValueError("Pedido sem itens")
        ids = set()
        for item in itens:
            if not isinstance(item, dict):
                raise ValueError("Item inválido")
            produto, titulo = item.get("produtoId"), item.get("titulo")
            qtd, valor = item.get("quantidade"), item.get("valorUnitarioCentavos")
            if (not isinstance(produto, str) or not produto.strip() or len(produto) > 64 or produto in ids
                    or not isinstance(titulo, str) or not titulo.strip()
                    or type(qtd) is not int or not 1 <= qtd <= 2**31 - 1 or type(valor) is not int or valor < 0):
                raise ValueError("Item inválido ou repetido")
            ids.add(produto)
    elif evento.get("status") == "RECUSADA":
        produto = evento.get("produtoIndisponivel")
        if not isinstance(produto, str) or not produto.strip() or len(produto) > 64:
            raise ValueError("Recusa sem produto indisponível")
    return str(UUID(str(raiz.get("messageId")))), evento


def registrar(db, gateway, fila, corpo):
    tipo = "ORDER.PAYMENT" if fila == INTENCAO else "ESTOQUE.RESERVA.RESULTADO"
    message_id, evento = ler_evento(corpo, tipo)
    if not isinstance(evento, dict) or not isinstance(evento.get("pedidoId"), str):
        raise ValueError("Mensagem sem pedidoId")
    pedido = str(UUID(evento["pedidoId"]))
    if fila == INTENCAO:
        cliente, total = evento.get("clienteId"), evento.get("totalCentavos")
        if not isinstance(cliente, str) or not cliente.strip() or type(total) is not int or total < 0:
            raise ValueError("Intenção com comprador ou valor inválido")
        coluna = "intencao"
        valor = json.dumps({"clienteId": cliente, "totalCentavos": total}, sort_keys=True)
    else:
        coluna, valor = "reserva", evento.get("status")
        if valor not in ("RESERVADA", "RECUSADA"):
            raise ValueError("Resultado de reserva inválido")

    with db:
        payload = json.dumps(evento, sort_keys=True, separators=(",", ":"))
        inserido = db.execute("INSERT OR IGNORE INTO evento_recebido VALUES (?, ?, ?)", (message_id, tipo, payload))
        if not inserido.rowcount:
            anterior = db.execute("SELECT tipo, payload FROM evento_recebido WHERE message_id=?", (message_id,)).fetchone()
            if anterior != (tipo, payload):
                raise ValueError("messageId reutilizado com outro conteúdo")
            return
        db.execute("INSERT OR IGNORE INTO pagamento (pedido) VALUES (?)", (pedido,))
        atualizado = db.execute(
            f"UPDATE pagamento SET {coluna} = ? WHERE pedido = ? AND ({coluna} IS NULL OR {coluna} = ?)",
            (valor, pedido, valor),
        )
        if not atualizado.rowcount:
            raise ValueError(f"Evento conflitante para o pedido {pedido}")
        intencao, reserva, publicado = db.execute(
            "SELECT intencao, reserva, publicado FROM pagamento WHERE pedido = ?", (pedido,)
        ).fetchone()
        if intencao is not None and reserva == "RESERVADA" and not publicado:
            gateway.agendar(db, pedido)


def receber(db, gateway, fila, canal, entrega, propriedades, corpo):
    try:
        registrar(db, gateway, fila, corpo)
    except (ValueError, RecursionError, sqlite3.Error) as erro:
        logging.warning("Falha de consumo fila=%s id=%s pedido=%s: %s", fila, propriedades.message_id,
                        propriedades.correlation_id, erro)
        canal.basic_reject(entrega.delivery_tag, requeue=True)
        return
    canal.basic_ack(entrega.delivery_tag)


def processar(db, canal, agora):
    with db:
        db.execute("""
            UPDATE tentativa SET resultado = CASE
                WHEN vence_em <= resposta_em THEN 'EXPIRADO'
                WHEN aprovado THEN 'CONFIRMADO' ELSE 'FALHOU' END
            WHERE resultado IS NULL AND MIN(resposta_em, vence_em) <= ?
        """, (agora,))
        estornos = db.execute("""
            UPDATE tentativa SET estornado_em = ? WHERE resultado = 'EXPIRADO'
            AND aprovado AND resposta_em <= ? AND estornado_em IS NULL RETURNING pedido
        """, (agora, agora)).fetchall()
    for (pedido,) in estornos:
        logging.info("Aprovação tardia do gateway estornada para %s", pedido)

    pendentes = db.execute("""
        SELECT p.pedido, p.intencao, t.resultado, MIN(t.resposta_em, t.vence_em)
        FROM pagamento p JOIN tentativa t USING (pedido)
        WHERE p.publicado = 0 AND t.resultado IS NOT NULL LIMIT 100
    """).fetchall()
    for pedido, intencao, status, ocorrido in pendentes:
        resultado = {"pedidoId": pedido, **json.loads(intencao), "status": status}
        tipo = CONFIRMADO if status == "CONFIRMADO" else FALHA
        message_id = id_evento(tipo, pedido)
        envelope = {"messageId": message_id, "correlationId": pedido, "type": tipo, "version": 1,
                    "occurredAt": datetime.fromtimestamp(ocorrido, timezone.utc).isoformat(), "payload": resultado}
        canal.basic_publish(
            exchange=EXCHANGE_RESULTADO[tipo], routing_key="", mandatory=True,
            body=json.dumps(envelope).encode(),
            properties=pika.BasicProperties(type=tipo, message_id=message_id, correlation_id=pedido,
                                            content_type="application/json", delivery_mode=2),
        )
        with db:
            db.execute("UPDATE pagamento SET publicado = 1 WHERE pedido = ?", (pedido,))
        logging.info("Pagamento %s para %s", status, pedido)


def consumir(db, gateway, conexao, saude):
    canal = conexao.channel()
    canal.confirm_delivery()
    canal.basic_qos(prefetch_count=1)
    for fila in (INTENCAO, RESERVA):
        canal.basic_consume(queue=fila, on_message_callback=partial(receber, db, gateway, fila), auto_ack=False)
    logging.info("Aguardando intenção e resultado da reserva")
    while canal.is_open:
        conexao.process_data_events(time_limit=0.2)
        processar(db, canal, time.time())
        if len(canal.consumer_tags) != 2:
            raise ConnectionError("Consumo das filas interrompido")
        saude.ultimo_ciclo = time.monotonic()


def inicializar(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS evento_recebido (
            message_id TEXT PRIMARY KEY, tipo TEXT NOT NULL, payload TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS pagamento (
            pedido TEXT PRIMARY KEY, intencao TEXT, reserva TEXT, publicado INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS tentativa (
            pedido TEXT PRIMARY KEY, resposta_em REAL NOT NULL, vence_em REAL NOT NULL,
            aprovado INTEGER NOT NULL, resultado TEXT, estornado_em REAL
        )
    """)
    with db:
        db.execute("""
            INSERT OR IGNORE INTO tentativa (pedido, resposta_em, vence_em, aprovado, resultado)
            SELECT pedido, unixepoch(), unixepoch(), 1, 'CONFIRMADO' FROM pagamento WHERE publicado = 0
            AND intencao IS NOT NULL AND reserva = 'RESERVADA'
        """)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("pika").setLevel(logging.WARNING)
    gateway = Gateway.configurar()
    db = sqlite3.connect("/dados/pagamentos.sqlite3")
    inicializar(db)
    parametros = pika.ConnectionParameters(
        host=os.getenv("RABBITMQ_HOST", "localhost"),
        port=int(os.getenv("RABBITMQ_PORT", "5672")),
        credentials=pika.PlainCredentials(os.getenv("RABBITMQ_USER", "pedidos"),
                                          os.getenv("RABBITMQ_PASSWORD", "pedidos_dev")),
        blocked_connection_timeout=30,
    )
    saude = ThreadingHTTPServer(("", int(os.getenv("PAGAMENTOS_HEALTH_PORT", "8084"))), Saude)
    saude.ultimo_ciclo = None
    Thread(target=saude.serve_forever, daemon=True).start()
    try:
        while True:
            try:
                with pika.BlockingConnection(parametros) as conexao:
                    try:
                        consumir(db, gateway, conexao, saude)
                    finally:
                        saude.ultimo_ciclo = None
            except (pika.exceptions.AMQPError, socket.gaierror, ConnectionError, TimeoutError, sqlite3.OperationalError) as erro:
                logging.warning("Falha ao processar pagamentos: %s. Nova tentativa em 3 segundos.", erro)
                time.sleep(3)
    finally:
        saude.shutdown()
        saude.server_close()
        db.close()


if __name__ == "__main__":
    main()
