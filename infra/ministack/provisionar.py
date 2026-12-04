import os
import socket
import time
from ipaddress import ip_address
from pathlib import Path

import boto3
import pymysql
from botocore.config import Config
from botocore.exceptions import ClientError
from pymysql.constants import CLIENT


def criar_recurso(criar, ja_existe, **parametros):
    try:
        criar(**parametros)
    except ClientError as erro:
        if erro.response["Error"]["Code"] != ja_existe:
            raise


def endereco(endpoint):
    host = endpoint["Address"]
    try:
        ip_address(host)
    except ValueError:
        return host, endpoint["Port"]
    try:
        host = socket.gethostbyaddr(host)[0]
    except socket.herror:
        pass
    return host, endpoint["Port"]


def inicializar_banco(host, porta):
    db = pymysql.connect(host=host, port=porta, user=os.environ["MYSQL_USER"],
                         password=os.environ["MYSQL_PASSWORD"], database="loja",
                         charset="utf8mb4", connect_timeout=4, autocommit=True,
                         client_flag=CLIENT.MULTI_STATEMENTS)
    with db, db.cursor() as cursor:
        for sql in sorted(Path("/sql").glob("*.sql")):
            cursor.execute(sql.read_text(encoding="utf-8"))
            while cursor.nextset():
                pass


def cluster_redis(cache, nome, espera):
    criar_recurso(cache.create_cache_cluster, "CacheClusterAlreadyExists",
                  CacheClusterId=nome, Engine="redis", CacheNodeType="cache.t3.micro", NumCacheNodes=1)
    cache.get_waiter("cache_cluster_available").wait(CacheClusterId=nome, WaiterConfig=espera)
    grupo = cache.describe_cache_clusters(CacheClusterId=nome, ShowCacheNodeInfo=True)["CacheClusters"][0]
    endpoint = grupo["CacheNodes"][0]["Endpoint"]
    if endpoint["Address"] == "redis":
        raise RuntimeError(f"MiniStack retornou o Redis de fallback para {nome}")
    return endereco(endpoint)


def provisionar():
    config = Config(read_timeout=600, retries={"mode": "standard", "total_max_attempts": 3})
    rds = boto3.client("rds", config=config)
    cache = boto3.client("elasticache", config=config)
    instancia = os.environ["RDS_INSTANCE_ID"]
    cluster = os.environ["CACHE_CLUSTER_ID"]
    cluster_pedidos = os.environ["PEDIDOS_CACHE_CLUSTER_ID"]
    if cluster == cluster_pedidos:
        raise ValueError("Os clusters Redis de saldo e de pedidos precisam de IDs distintos")
    print(f"Provisionando RDS {instancia} e ElastiCache {cluster}, {cluster_pedidos}.")
    criar_recurso(rds.create_db_instance, "DBInstanceAlreadyExists",
                  DBInstanceIdentifier=instancia, Engine="mysql", EngineVersion="8.4",
                  DBInstanceClass="db.t3.micro", AllocatedStorage=20, DBName="loja",
                  MasterUsername=os.environ["MYSQL_USER"], MasterUserPassword=os.environ["MYSQL_PASSWORD"])
    espera = {"Delay": 3, "MaxAttempts": 160}
    rds.get_waiter("db_instance_available").wait(DBInstanceIdentifier=instancia, WaiterConfig=espera)
    banco = rds.describe_db_instances(DBInstanceIdentifier=instancia)["DBInstances"][0]
    mysql = endereco(banco["Endpoint"])
    redis = cluster_redis(cache, cluster, espera)
    pedidos = cluster_redis(cache, cluster_pedidos, espera)
    for tentativa in range(90):
        try:
            for endpoint in (redis, pedidos):
                with socket.create_connection(endpoint, timeout=4) as conexao, conexao.makefile("rb") as resposta:
                    conexao.sendall(b"*1\r\n$4\r\nPING\r\n")
                    if resposta.readline() != b"+PONG\r\n":
                        raise RuntimeError("Resposta inesperada do Redis")
            inicializar_banco(*mysql)
            break
        except (OSError, pymysql.OperationalError) as erro:
            if tentativa == 89 or (isinstance(erro, pymysql.OperationalError) and erro.args[0] not in (2003, 2013)):
                raise
            time.sleep(2)

    dados = {"mysql": f"{mysql[0]}:{mysql[1]}", "redis": f"{redis[0]}:{redis[1]}",
             "pedidos.properties": f"spring.data.redis.host={pedidos[0]}\nspring.data.redis.port={pedidos[1]}"}
    for nome, conteudo in dados.items():
        arquivo = Path("/endpoints") / nome
        temporario = arquivo.with_suffix(".tmp")
        temporario.write_text(conteudo + "\n", encoding="ascii")
        temporario.replace(arquivo)
    print("MySQL inicializado e Redis respondeu PONG.")


if __name__ == "__main__":
    provisionar()
