from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


def aguardar(consulta, esperado, segundos=120):
    fim = time.monotonic() + segundos
    observado = None
    while time.monotonic() < fim:
        try:
            observado = consulta()
        except subprocess.CalledProcessError as e:
            observado = e.stderr
        if observado == esperado:
            return
        time.sleep(0.25)
    raise AssertionError(f"Esperado {esperado}, observado {observado}")


@contextmanager
def projeto_isolado(prefixo, configuracao, **variaveis):
    raiz = Path(__file__).resolve().parents[1]
    projeto = prefixo + "-" + uuid4().hex[:10]
    chaves_loja = {linha.split("=", 1)[0] for linha in (raiz / ".env.example").read_text(encoding="utf-8").splitlines()
                   if linha and not linha.startswith("#") and "=" in linha}
    base_local = {k: v for k, v in os.environ.items() if k not in chaves_loja}
    ambiente = dict(base_local, COMPOSE_PROJECT_NAME=projeto, MINISTACK_PORT="0", PEDIDOS_PORT="0", CATALOGO_PORT="0",
                    RDS_INSTANCE_ID=projeto, CACHE_CLUSTER_ID=projeto, PEDIDOS_CACHE_CLUSTER_ID=projeto + "-pedidos",
                    RABBITMQ_USER="pedidos",
                    RABBITMQ_PASSWORD="qa-rabbit", MYSQL_USER="estoque", MYSQL_PASSWORD="qa-mysql",
                    PAGAMENTO_LATENCIA_SEGUNDOS="0", PAGAMENTO_FALHA_PERCENTUAL="0", PAGAMENTO_PRAZO_SEGUNDOS="60")
    ambiente.update(variaveis)
    docker = shutil.which("docker.exe" if os.name == "nt" else "docker")
    if not docker and os.name == "nt":
        desktop = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Docker/Docker/resources/bin/docker.exe"
        if desktop.is_file():
            docker = str(desktop)
    if not docker:
        raise SystemExit("Docker CLI ausente")
    compose = shutil.which("docker-compose")
    plugin = Path(docker).resolve().parents[1] / "cli-plugins/docker-compose.exe"
    cli = [compose] if compose else ([str(plugin)] if plugin.is_file() else [docker, "compose"])

    def run(args, entrada=None, capturar=True):
        processo = subprocess.run(args, cwd=raiz, env=ambiente, input=entrada, encoding="utf-8", errors="replace",
                                  capture_output=capturar)
        if processo.returncode and processo.stderr:
            print(processo.stderr, file=sys.stderr)
        processo.check_returncode()
        return processo.stdout

    with tempfile.TemporaryDirectory() as tmp:
        override = Path(tmp, "qa.yml")
        override.write_text(configuracao, encoding="utf-8")
        base = cli + ["--env-file", str(raiz / ".env.example"), "-p", projeto,
                      "-f", str(raiz / "docker-compose.yml"), "-f", str(override)]

        def comp(*args, **kwargs):
            return run(base + list(args), **kwargs)

        try:
            print(f"Projeto {projeto}", flush=True)
            comp("up", "-d", "provisionar", "topologia", capturar=False)
            topologia = comp("ps", "-aq", "topologia").strip()
            if run([docker, "wait", topologia]).strip() != "0":
                raise AssertionError(comp("logs", "topologia"))
            provisionador = comp("ps", "-aq", "provisionar").strip()
            assert run([docker, "wait", provisionador]).strip() == "0", "Falha no provisionamento MiniStack"
            yield projeto, docker, run, comp
        finally:
            rede = run([docker, "network", "ls", "--format", "{{.Name}}"]).splitlines()
            if projeto + "_default" in rede:
                membros = json.loads(run([docker, "network", "inspect", projeto + "_default"]))[0]["Containers"]
                volumes = set()
                for cid in membros:
                    info = json.loads(run([docker, "inspect", cid]))[0]
                    if (info["Config"]["Labels"] or {}).get("com.docker.compose.project") == projeto:
                        continue
                    if projeto not in info["Name"]:
                        continue
                    volumes.update(m["Name"] for m in info["Mounts"] if m["Type"] == "volume" and projeto in m["Name"])
                    run([docker, "rm", "-fv", cid])
                for volume in volumes:
                    run([docker, "volume", "rm", volume])
            comp("down", "--volumes", "--remove-orphans", "--rmi", "local", capturar=False)
