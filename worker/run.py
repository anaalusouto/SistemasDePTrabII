"""Worker: trata um município por vez e só confirma após persistir o resultado."""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import PurePosixPath
from focos import FONTE, carregar, normalizar
from shared import AWS, DATA, JOB, MUNICIPIOS, START, END, encode, now, result_key

WORKER = os.environ.get("WORKER_ID", socket.gethostname())


def load_data():
    names = {normalizar(name): code for code, name in MUNICIPIOS.items()}
    groups = {code: [] for code in MUNICIPIOS}
    for name, points in carregar(DATA, START, END).items():
        groups[names[normalizar(name)]].extend(points)
    return groups


def process(store, groups, message, label=WORKER, sleep=time.sleep):
    task = json.loads(message["Body"])
    job, code = task["job"], task["codigo"]
    if not JOB.fullmatch(job) or code not in MUNICIPIOS:
        raise ValueError("A tarefa não é válida.")
    key = result_key(job, code)
    if store.get(key) is not None:
        store.ack(message)
        return
    spec = store.get(f"{job}/pedido.json")
    if spec is None or code not in spec["municipios"]:
        raise ValueError("Tarefa não bate com seu pedido.")
    attempt = int(message.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
    if spec["demo_segundos"]:
        tag = PurePosixPath(label).name
        store.put_once(f"{job}/tentativas/{code}-{attempt}-{tag}.json",
                       dict(worker=label, tentativa=attempt, inicio=now()))
        if attempt == 1:
            sleep(spec["demo_segundos"])
    points = [p for p in groups[code] if spec["inicio"] <= p[2] <= spec["fim"]]
    name = MUNICIPIOS[code]
    child = subprocess.run([sys.executable, "-m", "worker.municipio"],
                           input=encode({"nome": name, "pontos": points}),
                           capture_output=True, check=True, timeout=20)
    data = json.loads(child.stdout)
    store.put_once(key, dict(codigo=code, municipio=name, focos=len(points), mapa=data,
                            worker=label, tentativa=attempt, publicado_em=now(), fonte=FONTE))
    store.ack(message)


def run():
    groups, store = load_data(), AWS()
    while True:
        message = None
        try:
            message = store.receive()
            if message:
                process(store, groups, message)
        except Exception as exc:
            print(f"Processamento não concluído: {exc}", flush=True)
            if message:
                try:
                    store.retry(message, int(message.get("Attributes", {}).get("ApproximateReceiveCount", "1")))
                except Exception as retry_exc:
                    print(f"Reentrega pelo timeout padrão: {retry_exc}", flush=True)
            time.sleep(2)


if __name__ == "__main__":
    run()
