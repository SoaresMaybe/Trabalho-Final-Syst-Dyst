from pathlib import Path


def verificar():
    from concorrencia import mysql
    from provisionar import inicializar_banco

    host, porta = Path("/endpoints/mysql").read_text().strip().rsplit(":", 1)
    with mysql() as db, db.cursor() as cursor:
        cursor.execute("SHOW TABLES")
        assert {nome for nome, in cursor.fetchall()} == {"produto", "reserva_estoque", "estoque_evento"}
        cursor.execute("SELECT COUNT(*) FROM produto")
        assert cursor.fetchone() == (6,)
        cursor.execute("ALTER TABLE reserva_estoque MODIFY status ENUM('PENDENTE','RESERVADA','RECUSADA') NOT NULL")
        cursor.execute("INSERT INTO reserva_estoque (pedido_id, cliente_id, itens, status) "
                       "VALUES ('pedido-teste', 'cliente-teste', '[]', 'RESERVADA')")
        cursor.execute("INSERT INTO estoque_evento (message_id, tipo, pedido_id, payload) "
                       "VALUES ('evento-teste', 'ORDER.PAYMENT', 'pedido-teste', '{}')")
        cursor.execute("UPDATE produto SET qnt_estoque=1 WHERE ID='bosque'")
        db.commit()

        for _ in range(2):
            inicializar_banco(host, int(porta))
            cursor.execute("SELECT status FROM reserva_estoque WHERE pedido_id='pedido-teste'")
            assert cursor.fetchone() == ("RESERVADA",)
            cursor.execute("SELECT pedido_id FROM estoque_evento WHERE message_id='evento-teste'")
            assert cursor.fetchone() == ("pedido-teste",)
            cursor.execute("SELECT qnt_estoque FROM produto WHERE ID='bosque'")
            assert cursor.fetchone() == (1,)
            db.commit()

        for status in ("EFETIVADA", "COMPENSADA"):
            cursor.execute("UPDATE reserva_estoque SET status=%s WHERE pedido_id='pedido-teste'", (status,))
            cursor.execute("SELECT status FROM reserva_estoque WHERE pedido_id='pedido-teste'")
            assert cursor.fetchone() == (status,)


if __name__ == "__main__":
    from ambiente import projeto_isolado

    with projeto_isolado("qa-schema", "services: {}") as (_, _, _, comp):
        comp("run", "--rm", "--no-deps", "-T", "-v", "./testes:/testes:ro",
             "-e", "PYTHONPATH=/infra:/testes", "--entrypoint", "python", "provisionar",
             "-B", "-c", "from schema_estoque import verificar; verificar()")
        print("Schema criado antes do worker. Migração e reaplicação preservaram reserva, recibo e saldo.", flush=True)
