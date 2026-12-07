"""Serviço HTTP: valida o pedido, enfileira tarefas e consulta resultados."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from shared import AWS, JOB, MUNICIPIOS, encode, now, request, result_key


def submit(store, body):
    job, params = request(body)
    store.put_once(f"{job}/pedido.json", {**params, "criado_em": now()})
    done = set(store.keys(f"{job}/resultados/"))
    store.send([{"job": job, "codigo": code} for code in params["municipios"]
                if result_key(job, code) not in done])
    return {"job": job, "esperados": len(params["municipios"]), "consulta": f"/jobs/{job}"}


def status(store, job):
    doc = store.get(f"{job}/pedido.json")
    if doc is None:
        return None
    done = set(store.keys(f"{job}/resultados/"))
    ids = doc["municipios"]
    rows = [{"codigo": code, "nome": MUNICIPIOS[code],
             "pronto": result_key(job, code) in done, "url": f"/jobs/{job}/mapas/{code}"}
            for code in ids]
    finished = sum(r["pronto"] for r in rows)
    reply = dict(job=job, concluidos=finished, esperados=len(ids), completo=finished == len(ids),
                 municipios=rows, inicio=doc["inicio"], fim=doc["fim"], criado_em=doc["criado_em"])
    if doc["demo_segundos"]:
        reply["tentativas"] = [store.get(k) for k in store.keys(f"{job}/tentativas/")]
    return reply


class HTTP(BaseHTTPRequestHandler):
    timeout = 12

    def reply(self, code, payload, content="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else encode(payload)
        self.send_response(code)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if urlsplit(self.path).path != "/jobs":
            return self.reply(404, {"erro": "Rota não encontrada."})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"erro": "Use application/json."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 10000:
                raise ValueError("Corpo JSON vazio ou grande demais.")
            payload = json.loads(self.rfile.read(size))
            result = submit(self.server.store, payload)
        except (ValueError, TimeoutError) as exc:
            return self.reply(400, {"erro": str(exc)})
        except Exception as exc:
            self.log_error("AWS: %s", exc)
            return self.reply(503, {"erro": "Serviço temporariamente indisponível. Repita com a mesma chave."})
        self.reply(202, result)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/":
            return self.reply(200, Path(__file__).with_name("index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/health":
            return self.reply(200, {"status": "api online"})
        p = path.strip("/").split("/")
        try:
            if len(p) == 2 and p[0] == "jobs" and JOB.fullmatch(p[1]):
                data = status(self.server.store, p[1])
            elif len(p) == 4 and p[0] == "jobs" and JOB.fullmatch(p[1]) and p[2] == "mapas" and p[3] in MUNICIPIOS:
                data = self.server.store.get(result_key(p[1], p[3]))
            else:
                data = None
        except Exception as exc:
            self.log_error("AWS: %s", exc)
            return self.reply(503, {"erro": "Resultado temporariamente indisponível."})
        self.reply(200 if data is not None else 404, data if data is not None else {"erro": "Não encontrado ou ainda pendente."})


def serve(store, host="127.0.0.1", port=8080):
    server = ThreadingHTTPServer((host, port), HTTP)
    server.store = store
    return server


if __name__ == "__main__":
    with serve(AWS(), "0.0.0.0", int(os.environ.get("PORT", 8080))) as server:
        server.serve_forever()
