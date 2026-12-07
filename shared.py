"""Formatos e adaptador S3/SQS. Credenciais vêm do perfil da instância."""
import json
import re
import os
import time
from datetime import date, datetime, timezone
from pathlib import Path
import hashlib

ROOT = Path(__file__).resolve().parent
DATA = next((ROOT / "dados").glob("*.zip"))
MUNICIPIOS = {str(row["codigo_ibge"]): row["municipio"]
              for row in json.loads((ROOT / "dados/municipios.json").read_text(encoding="utf-8"))}
JOB = re.compile(r"[a-f0-9]{32}")
START, END = date(2025, 1, 1), date(2025, 12, 31)


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def now():
    return datetime.now(timezone.utc).isoformat()


def request(data):
    if not isinstance(data, dict):
        raise ValueError("Envie um objeto JSON.")
    token = data.get("chave")
    if not isinstance(token, str) or not JOB.fullmatch(token):
        raise ValueError("chave: UUID em 32 caracteres hexadecimais, sem hífens.")
    try:
        d1, d2 = (date.fromisoformat(data[k]) for k in ("inicio", "fim"))
    except (TypeError, KeyError, ValueError):
        raise ValueError("Use inicio e fim no formato AAAA-MM-DD.") from None
    if not START <= d1 <= d2 <= END:
        raise ValueError("Selecione um período válido dentro de 2025.")
    municipios = data.get("municipios", sorted(MUNICIPIOS))
    if not isinstance(municipios, list) or not 1 <= len(municipios) <= len(MUNICIPIOS):
        raise ValueError("Envie uma lista não vazia de códigos IBGE, ou omita para todo o Pará.")
    if any(not isinstance(c, str) or c not in MUNICIPIOS for c in municipios):
        raise ValueError("Código IBGE inválido para o Pará.")
    delay = data.get("demo_segundos", 0)
    if type(delay) is not int or delay not in (0, 45) or (delay and len(municipios) != 1):
        raise ValueError("Modo falha: 45 segundos, somente para um município.")
    params = dict(inicio=d1.isoformat(), fim=d2.isoformat(),
                  municipios=sorted(set(municipios)), demo_segundos=delay)
    # Mesma chave com mesmos parâmetros = mesmo job. Mudança de parâmetros = novo job.
    job = hashlib.sha256(encode([token, params])).hexdigest()[:32]
    return job, params


def result_key(job, code):
    return f"{job}/resultados/{code}.json"


class AWS:
    def __init__(self):
        import boto3
        from botocore.config import Config
        self.bucket = os.environ["BUCKET"]
        self.queue = os.environ["QUEUE"]
        self.prefix = os.environ["RELEASE"] + "/jobs/"
        cfg = Config(connect_timeout=4, read_timeout=24,
                     retries={"mode": "standard", "total_max_attempts": 3})
        self.s3 = boto3.client("s3", config=cfg)
        self.sqs = boto3.client("sqs", config=cfg)

    def put_once(self, key, doc):
        from botocore.exceptions import ClientError
        try:
            self.s3.put_object(Bucket=self.bucket, Key=self.prefix + key, Body=encode(doc),
                               ContentType="application/json", IfNoneMatch="*")
            return True
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 412:
                return False
            raise

    def get(self, key):
        from botocore.exceptions import ClientError
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=self.prefix + key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        with obj["Body"] as body:
            return json.load(body)

    def keys(self, prefix):
        pages = self.s3.get_paginator("list_objects_v2").paginate(
            Bucket=self.bucket, Prefix=self.prefix + prefix)
        return [obj["Key"][len(self.prefix):] for page in pages for obj in page.get("Contents", [])]

    def send(self, tasks):
        for i in range(0, len(tasks), 10):
            pending = [dict(Id=str(j), MessageBody=encode(task).decode())
                       for j, task in enumerate(tasks[i:i+10])]
            for attempt in range(3):
                reply = self.sqs.send_message_batch(QueueUrl=self.queue, Entries=pending)
                failed = {e["Id"] for e in reply.get("Failed", [])}
                if not failed:
                    break
                if any(e.get("SenderFault") for e in reply["Failed"]) or attempt == 2:
                    raise RuntimeError("SQS não aceitou todo o lote; reenvie com a mesma chave.")
                pending = [e for e in pending if e["Id"] in failed]
                time.sleep(2 ** attempt)

    def receive(self):
        messages = self.sqs.receive_message(QueueUrl=self.queue, MaxNumberOfMessages=1,
                       WaitTimeSeconds=10, MessageSystemAttributeNames=["ApproximateReceiveCount"])
        return next(iter(messages.get("Messages", [])), None)

    def ack(self, message):
        self.sqs.delete_message(QueueUrl=self.queue, ReceiptHandle=message["ReceiptHandle"])

    def retry(self, message, attempt):
        self.sqs.change_message_visibility(QueueUrl=self.queue,
                      ReceiptHandle=message["ReceiptHandle"], VisibilityTimeout=min(90, 5 * 2 ** min(attempt, 5)))
