import json
import sqlite3
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import pagamentos as p


class TestGateway(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.canal = Mock()
        self.pedido = str(uuid4())
        self.intencao = json.dumps({"pedidoId": self.pedido, "clienteId": "cliente", "totalCentavos": 100})
        self.reserva = json.dumps({"pedidoId": self.pedido, "status": "RESERVADA"})

    def iniciar(self, gateway):
        p.inicializar(self.db)
        with patch("pagamentos.time.time", return_value=1000):
            p.registrar(self.db, gateway, p.RESERVA, self.reserva)
            p.registrar(self.db, gateway, p.INTENCAO, self.intencao)

    def verificar_evento(self, exchange, status):
        self.canal.basic_publish.assert_called_once()
        envio = self.canal.basic_publish.call_args.kwargs
        self.assertEqual(envio["exchange"], exchange)
        envelope = json.loads(envio["body"])
        self.assertEqual(envelope["payload"]["status"], status)
        self.assertEqual(envelope["type"], exchange)
        self.assertEqual(envelope["correlationId"], self.pedido)
        self.assertEqual(envelope["messageId"], envio["properties"].message_id)

    def test_expira_no_prazo_e_estorna_aprovacao_tardia_uma_vez(self):
        self.iniciar(p.Gateway(10, 0, 3))
        p.processar(self.db, self.canal, 1002)
        self.canal.basic_publish.assert_not_called()
        p.processar(self.db, self.canal, 1003)
        self.verificar_evento(p.FALHA, "EXPIRADO")
        self.assertIsNone(self.db.execute("SELECT estornado_em FROM tentativa").fetchone()[0])
        nova_config = p.Gateway(0, 0, 60)
        p.inicializar(self.db)
        p.registrar(self.db, nova_config, p.RESERVA, self.reserva)
        p.processar(self.db, self.canal, 1010)
        p.processar(self.db, self.canal, 1020)
        self.verificar_evento(p.FALHA, "EXPIRADO")
        self.assertEqual(self.db.execute("SELECT estornado_em FROM tentativa").fetchone(), (1010,))

    def test_recusa_e_republica_a_mesma_decisao_apos_falha_no_broker(self):
        self.iniciar(p.Gateway(1, 100, 10))
        self.canal.basic_publish.side_effect = ConnectionError()
        with self.assertRaises(ConnectionError):
            p.processar(self.db, self.canal, 1001)
        original = self.canal.basic_publish.call_args.kwargs["body"]
        self.canal = Mock()
        p.processar(self.db, self.canal, 1100)
        self.verificar_evento(p.FALHA, "FALHOU")
        self.assertEqual(self.canal.basic_publish.call_args.kwargs["body"], original)

    def test_confirma_no_fluxo_normal(self):
        self.iniciar(p.Gateway(1, 0, 30))
        p.processar(self.db, self.canal, 1001)
        self.verificar_evento(p.CONFIRMADO, "CONFIRMADO")

    def test_reconecta_quando_dns_do_broker_retorna(self):
        db = sqlite3.connect(":memory:")
        falha_dns = p.socket.gaierror("broker temporariamente fora da rede")
        with patch.dict(p.os.environ, PAGAMENTOS_HEALTH_PORT="0"), \
                patch.object(p.sqlite3, "connect", return_value=db), patch.object(p.time, "sleep") as esperar, \
                patch.object(p.pika, "BlockingConnection", side_effect=[falha_dns, KeyboardInterrupt]) as conectar:
            with self.assertRaises(KeyboardInterrupt):
                p.main()
        self.assertEqual(conectar.call_count, 2)
        esperar.assert_called_once_with(3)

    def test_cinco_duplicatas_e_id_conflitante(self):
        p.inicializar(self.db)
        gateway = p.Gateway(1, 0, 30)
        envelope = {"messageId": str(uuid4()), "type": "ORDER.PAYMENT", "correlationId": self.pedido,
                    "version": 1, "occurredAt": "2026-01-01T00:00:00Z", "payload": json.loads(self.intencao)}
        envelope["payload"]["itens"] = [{"produtoId": "bosque", "titulo": "Caderno", "quantidade": 1, "valorUnitarioCentavos": 100}]
        for _ in range(6):
            p.registrar(self.db, gateway, p.INTENCAO, json.dumps(envelope))
            p.registrar(self.db, gateway, p.RESERVA, self.reserva)
        self.assertEqual(self.db.execute("SELECT count(*) FROM evento_recebido").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM tentativa").fetchone(), (1,))
        envelope["payload"]["totalCentavos"] = 200
        with self.assertRaises(ValueError):
            p.registrar(self.db, gateway, p.INTENCAO, json.dumps(envelope))

    def test_falha_delegada_ao_broker(self):
        props = p.pika.BasicProperties(message_id=self.pedido)
        p.receber(self.db, p.Gateway(1, 0, 30), p.INTENCAO, self.canal, Mock(delivery_tag=1), props, b"{")
        self.canal.basic_reject.assert_called_once_with(1, requeue=True)
        self.canal.basic_publish.assert_not_called()
        self.canal.basic_ack.assert_not_called()

    def test_recupera_decisao_pendente_da_versao_anterior(self):
        self.db.execute("CREATE TABLE pagamento (pedido TEXT PRIMARY KEY, intencao TEXT, reserva TEXT, publicado INTEGER)")
        self.db.execute("INSERT INTO pagamento VALUES (?, ?, 'RESERVADA', 0)",
                        (self.pedido, json.dumps({"clienteId": "cliente", "totalCentavos": 100})))
        p.inicializar(self.db)
        p.processar(self.db, self.canal, 1000)
        self.verificar_evento(p.CONFIRMADO, "CONFIRMADO")


if __name__ == "__main__":
    unittest.main()
