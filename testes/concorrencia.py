import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from threading import Barrier
import time
from urllib.request import Request, urlopen
from uuid import uuid4


TOTAL = 100
UNIDADES = 10
ISSUER = "https://issuer.test"


def mysql():
    import pymysql
    host, porta = Path("/endpoints/mysql").read_text().strip().rsplit(":", 1)
    return pymysql.connect(host=host, port=int(porta), user=os.environ["MYSQL_USER"],
                           password=os.environ["MYSQL_PASSWORD"], database="loja")


def preparar():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    def b64(dados):
        return base64.urlsafe_b64encode(dados).rstrip(b"=").decode()

    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    publica = chave.public_key().public_numbers()
    jwk = {"kty": "RSA", "kid": "qa", "alg": "RS256", "use": "sig",
           "e": b64(publica.e.to_bytes(3, "big")), "n": b64(publica.n.to_bytes(256, "big"))}
    pasta = Path("/tmp/jwks")
    pasta.mkdir()
    (pasta / "jwks.json").write_text(json.dumps({"keys": [jwk]}))
    cabecalho = {"alg": "RS256", "kid": "qa"}
    claims = {"iss": ISSUER, "aud": "pedidos", "sub": "cliente-f5", "exp": int(time.time()) + 3600}
    dados = ".".join(b64(json.dumps(parte).encode()) for parte in (cabecalho, claims))
    assinatura = chave.sign(dados.encode(), padding.PKCS1v15(), hashes.SHA256())
    Path("/tmp/token-f5").write_text(dados + "." + b64(assinatura))
    with mysql() as db, db.cursor() as c:
        c.execute("UPDATE produto SET qnt_estoque=%s WHERE ID='bosque'", (UNIDADES,))
        db.commit()


def requisicao(dados=None, pedido=None, caminho="", host="pedidos"):
    headers = {"Authorization": "Bearer " + Path("/tmp/token-f5").read_text()}
    if dados is not None:
        headers.update({"Content-Type": "application/json", "Idempotency-Key": pedido})
    req = Request(f"http://{host}:8082/pedidos" + caminho, data=dados, headers=headers)
    return urlopen(req, timeout=45)


def api(dados=None, pedido=None):
    with requisicao(dados, pedido) as resp:
        return resp.status, json.load(resp)


def carregar():
    chaves = [str(uuid4()) for _ in range(TOTAL)]
    barreira = Barrier(TOTAL, timeout=30)

    def comprar(chave):
        barreira.wait()
        status, corpo = api(b'{"itens":[{"produtoId":"bosque","quantidade":1}]}', chave)
        assert status == 202 and corpo["id"] == chave, (status, corpo)

    with mysql() as db, db.cursor() as c:
        c.execute("SELECT qnt_estoque FROM produto WHERE ID='bosque' FOR UPDATE")
        assert c.fetchone() == (UNIDADES,)
        with ThreadPoolExecutor(max_workers=TOTAL) as pool:
            list(pool.map(comprar, chaves))
        db.commit()
    return chaves


def resultados():
    _, pedidos = api()
    if len(pedidos) != TOTAL or any(p["status"] == "CRIADA" for p in pedidos):
        return None
    clientes = {p["id"]: p["status"] for p in pedidos}
    with mysql() as db, db.cursor() as c:
        c.execute("SELECT pedido_id, status FROM reserva_estoque")
        reservas = dict(c.fetchall())
        if "RESERVADA" in reservas.values():
            return None
        c.execute("SELECT qnt_estoque FROM produto WHERE ID='bosque'")
        assert c.fetchone() == (0,)
        c.execute("SELECT tipo, COUNT(*) FROM estoque_evento GROUP BY tipo")
        assert dict(c.fetchall()) == {"ORDER.PAYMENT": TOTAL, "PAYMENT.CONFIRMED": UNIDADES}
    assert Counter(reservas.values()) == {"EFETIVADA": UNIDADES, "RECUSADA": TOTAL - UNIDADES}, reservas
    estados = {"EFETIVADA": "EM_SEPARACAO", "RECUSADA": "RECUSADA_POR_ESTOQUE"}
    assert clientes == {pedido: estados[status] for pedido, status in reservas.items()}
    with urlopen("http://catalogo:8081/produtos", timeout=5) as resp:
        assert all(p["id"] != "bosque" for p in json.load(resp))
    return sorted(p for p, status in reservas.items() if status == "EFETIVADA")


def fila(modo, vencedor=None):
    import pika
    cred = pika.PlainCredentials(os.environ["RABBITMQ_USER"], os.environ["RABBITMQ_PASSWORD"])
    with pika.BlockingConnection(pika.ConnectionParameters("rabbitmq", credentials=cred)) as con:
        canal = con.channel()
        if modo == "consumidores":
            try:
                return canal.queue_declare("estoque.reservar", passive=True).method.consumer_count
            except pika.exceptions.ChannelClosedByBroker as erro:
                if erro.reply_code == 404:
                    return 0
                raise
        fila_teste = "qa.intencoes"
        if modo == "observar":
            canal.queue_declare(fila_teste, durable=True)
            canal.queue_bind(fila_teste, "ORDER.PAYMENT")
            return
        canal.queue_unbind(fila_teste, "ORDER.PAYMENT", routing_key=fila_teste)
        for _ in range(TOTAL):
            entrega, props, corpo = canal.basic_get(fila_teste, auto_ack=True)
            assert entrega is not None
            if props.correlation_id == vencedor:
                canal.confirm_delivery()
                for _ in range(6):
                    canal.basic_publish("ORDER.PAYMENT", "", corpo, properties=props, mandatory=True)
                return
        raise AssertionError("Intenção da compra confirmada ausente na fila de observação")


def executar():
    from ambiente import aguardar, projeto_isolado
    codigo = Path(__file__).read_text(encoding="utf-8")
    override = """services:
  pedidos:
    environment:
      SPRING_SECURITY_OAUTH2_RESOURCESERVER_JWT_JWKSETURI: http://${COMPOSE_PROJECT_NAME}-sonda:8090/jwks.json
"""
    with projeto_isolado("qa-f5", override, ESTOQUE_REPLICAS="3", OIDC_ISSUER_URI=ISSUER,
                         OIDC_AUDIENCE="pedidos") as (projeto, docker, run, comp):
        aux = comp("run", "-d", "--no-deps", "--name", projeto + "-sonda", "--entrypoint", "python",
                   "provisionar", "-m", "http.server", "8090", "--directory", "/tmp/jwks").strip()

        def probe(container, *args):
            return json.loads(run([docker, "exec", "-i", container, "python", "-", *args], codigo))

        probe(aux, "preparar")
        comp("up", "-d", "--build", "--no-deps", "estoque", "pagamentos", "catalogo", "pedidos", capturar=False)
        pagamentos = comp("ps", "-q", "pagamentos").strip()
        aguardar(lambda: probe(pagamentos, "consumidores"), 3)
        aguardar(lambda: probe(aux, "pronto"), True)
        probe(pagamentos, "observar")
        pedidos = set(probe(aux, "carregar"))
        assert len(pedidos) == TOTAL

        def distribuicao():
            logs = comp("logs", "--no-color", "estoque")
            return [(r, p) for r, p in re.findall(r"Reserva processada replica=(\S+) pedido=(\S+)", logs) if p in pedidos]

        aguardar(lambda: len(set(p for _, p in distribuicao())), TOTAL)
        por_replica = Counter(r for r, _ in set(distribuicao()))
        assert len(por_replica) == 3, por_replica
        aguardar(lambda: bool(probe(aux, "resultados")), True)
        vencedores = probe(aux, "resultados")
        aguardar(lambda: sorted(probe(pagamentos, "cobrados")), vencedores)
        print(f"F5: {TOTAL} requisições, {UNIDADES} vendas, {TOTAL - UNIDADES} recusas e saldo zero.", flush=True)
        vencedor = vencedores[0]
        probe(pagamentos, "duplicar", vencedor)
        aguardar(lambda: sum(p == vencedor for _, p in distribuicao()), 7)
        assert len({r for r, p in distribuicao() if p == vencedor}) >= 2
        assert probe(aux, "resultados") == vencedores
        aguardar(lambda: sorted(probe(pagamentos, "cobrados")), vencedores)
        print(f"F8: pedidos por réplica {dict(por_replica)}. Seis cópias adicionais, mesmas dez vendas.", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        executar()
    else:
        modo = sys.argv[1]
        if modo == "preparar":
            valor = preparar()
        elif modo == "pronto":
            import urllib.error
            try:
                valor = api() == (200, [])
            except (urllib.error.URLError, ConnectionError):
                valor = False
        elif modo == "carregar":
            valor = carregar()
        elif modo == "resultados":
            valor = resultados()
        elif modo == "cobrados":
            with sqlite3.connect("/dados/pagamentos.sqlite3") as db:
                valor = [p for p, in db.execute("SELECT pedido FROM tentativa JOIN pagamento USING(pedido) "
                                                "WHERE resultado='CONFIRMADO' AND publicado=1")]
                assert db.execute("SELECT count(*) FROM tentativa").fetchone() == (UNIDADES,)
        else:
            valor = fila(*sys.argv[1:])
        print(json.dumps(valor))
