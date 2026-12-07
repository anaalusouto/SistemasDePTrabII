"""Envio, cronômetro e ensaio de falha. Rode na raiz do projeto."""
import argparse
from datetime import datetime, timezone
import json
import time
from urllib.request import urlopen, Request
from urllib.error import HTTPError, URLError
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import deploy


def http(base, path, data=None):
    body = None if data is None else json.dumps(data).encode()
    req = Request(base.rstrip("/") + path, data=body, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=30) as r:
        return json.load(r)


def start(base, mode):
    payload = dict(chave=uuid4().hex, inicio="2025-01-01", fim="2025-12-31")
    if mode in ("amostra","falha"):
        payload["municipios"] = ["1505486"]  # Pacajá (IBGE)
    if mode == "falha":
        payload["demo_segundos"] = 45
    print("Chave:",payload["chave"],flush=True)
    t0 = time.monotonic()
    for attempt in range(3):
        try:
            job = http(base,"/jobs",payload)
            return t0,job["consulta"]
        except (TimeoutError, URLError) as exc:
            if attempt == 2 or (isinstance(exc,HTTPError) and exc.code < 500):
                raise
            time.sleep(2**attempt)


def run(args):
    deploy.PROFILE = args.profile
    stack = deploy.get_stack(args.stack) if not args.url or args.tipo=="falha" else {}
    base = args.url or stack["ApiUrl"]
    http(base,"/health")
    if args.tipo == "falha" and not args.parar_worker:
        raise ValueError("Ensaio para uma EC2 de worker. Confirme com --parar-worker e verifique que ambas estão ativas.")
    t0,path = start(base,args.tipo)
    print("Consulta:",base+path,flush=True)
    stopped = None
    halt = None
    to_stop = None
    last = -1
    while time.monotonic()-t0 < 360:
        d = http(base,path)
        if d["concluidos"] != last:
            last = d["concluidos"]
            print(f"{last}/{d['esperados']} prontos",flush=True)
        if d["completo"]:
            break
        if args.tipo=="falha" and not stopped and d.get("tentativas"):
            attempt = min(d["tentativas"],key=lambda row:row["tentativa"])
            stopped = attempt["worker"]
            to_stop = stack[stopped+"Id"]
            age = (datetime.now(timezone.utc)-datetime.fromisoformat(attempt["inicio"])).total_seconds()
            if attempt["tentativa"]!=1 or not -5 < age < 20:
                raise RuntimeError("Janela do teste perdida; nenhuma instância foi parada.")
            print(f"{stopped} recebeu a tarefa; solicitando parada de {to_stop}.",flush=True)
            halt = time.monotonic()
            deploy.aws("ec2","stop-instances","--instance-ids",to_stop)
        time.sleep(1 if args.tipo=="falha" else 2)
    else:
        raise TimeoutError("Não terminou em seis minutos. Confira SQS e a fila de erros.")
    published_observed = time.monotonic()
    elapsed = published_observed-t0
    with ThreadPoolExecutor(max_workers=5) as pool:
        data = list(pool.map(lambda row:http(base,row["url"]),d["municipios"]))
    workers = sorted({m["worker"] for m in data})
    total = sum(m["focos"] for m in data)
    if args.tipo=="benchmark" and (len(data)!=144 or total !=18367):
        raise RuntimeError(f"Resultado anual divergente: {len(data)} municípios / {total} focos.")
    if args.tipo=="falha":
        state = deploy.aws("ec2","describe-instances","--instance-ids",to_stop) if to_stop else {}
        states = [v["State"]["Name"] for r in state.get("Reservations",[]) for v in r["Instances"]]
        if not stopped or len(data)!=1 or data[0]["worker"]==stopped or data[0]["tentativa"]<2 or not any(s in ("stopping","stopped") for s in states):
            raise RuntimeError("Não ficou comprovada a troca de worker com reentrega. Não use como evidência.")
        print(f"Parada solicitada → conclusão observada: {published_observed-halt:.2f}s; nova tentativa {data[0]['tentativa']}.")
        print(f"Reative depois: aws --profile {args.profile} --region us-east-1 ec2 start-instances --instance-ids {to_stop}")
    print(json.dumps(dict(job=d["job"],municipios=len(data),focos=total,workers=workers,
                          segundos=round(elapsed,3)),ensure_ascii=False))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("tipo",choices=["amostra","benchmark","falha"])
    p.add_argument("--stack",default="focos-pa")
    p.add_argument("--profile",default="learner-lab")
    p.add_argument("--url")
    p.add_argument("--parar-worker",action="store_true")
    try:
        run(p.parse_args())
    except (HTTPError,URLError,TimeoutError,ValueError,RuntimeError,KeyError) as exc:
        raise SystemExit(f"Ensaio não concluído: {exc}")


if __name__=="__main__":
    main()
