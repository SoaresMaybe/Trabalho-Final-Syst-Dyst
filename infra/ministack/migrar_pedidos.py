import json
from pathlib import Path
import socket
from uuid import UUID


COMPRA = """
local anterior = redis.call('HGET', KEYS[1], ARGV[1])
if anterior then return anterior == ARGV[2] and 0 or -1 end
redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
redis.call('SADD', KEYS[2], ARGV[1])
if ARGV[3] == 'pendente' then redis.call('ZADD', KEYS[3], 0, ARGV[1]) end
return 1
"""

RECIBO = """
local resultado = redis.call('GET', KEYS[1])
local recibo = redis.call('GET', KEYS[2])
if (resultado and resultado ~= ARGV[1]) or (recibo and recibo ~= ARGV[1]) then return -1 end
redis.call('MSET', KEYS[1], ARGV[1], KEYS[2], ARGV[1])
return 1
"""


def importar(conexao, resposta, arquivo):
    valor = json.loads(arquivo.read_bytes())
    identificador = str(UUID(arquivo.stem))
    if arquivo.suffix == ".json":
        evento = valor["evento"]
        if identificador != valor["messageId"]:
            raise ValueError(f"ID incompatível em {arquivo}")
        chaves = ["pedidos:resultado:" + evento["pedidoId"] + ":" + evento["clienteId"],
                  "pedidos:recibo:" + identificador]
        campos = ("clienteId", "pedidoId", "produtoIndisponivel", "status", "totalCentavos")
        argumentos = [json.dumps({c: evento.get(c) for c in campos}, ensure_ascii=False, separators=(",", ":"))]
        script = RECIBO
    else:
        if identificador != valor["pedido"]["id"]:
            raise ValueError(f"ID incompatível em {arquivo}")
        chaves = ["pedidos:registros", "pedidos:cliente:" + valor["cliente"], "pedidos:pendentes"]
        argumentos = [identificador, arquivo.read_text(encoding="utf-8"), arquivo.suffix[1:]]
        script = COMPRA
    partes = [s.encode() for s in ["EVAL", script, str(len(chaves)), *chaves, *argumentos]]
    conexao.sendall(f"*{len(partes)}\r\n".encode() + b"".join(
        f"${len(p)}\r\n".encode() + p + b"\r\n" for p in partes))
    retorno = resposta.readline()
    if retorno not in (b":0\r\n", b":1\r\n"):
        raise RuntimeError(f"Importação interrompida em {arquivo}: {retorno!r}")


def migrar():
    raiz = Path("/legado")
    if not any((raiz / nome).is_dir() for nome in ("pedidos", "resultados")):
        raise ValueError("Monte em /legado o volume antigo com as pastas pedidos ou resultados")
    config = dict(linha.split("=", 1) for linha in Path("/endpoints/pedidos.properties").read_text().splitlines())
    pedidos = raiz / "pedidos"
    arquivos = [*(raiz / "resultados").glob("*.json"), *pedidos.glob("*.enviado"), *pedidos.glob("*.pendente")]
    with socket.create_connection((config["spring.data.redis.host"], int(config["spring.data.redis.port"])),
                                  timeout=10) as conexao, conexao.makefile("rb") as resposta:
        for arquivo in arquivos:
            importar(conexao, resposta, arquivo)
    print(f"{len(arquivos)} arquivos conferidos e importados.")


if __name__ == "__main__":
    migrar()
