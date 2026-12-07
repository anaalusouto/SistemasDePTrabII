import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import gzip
import tarfile

ROOT = Path(__file__).resolve().parents[1]
REGION = "us-east-1"
PROFILE = "learner-lab"


def aws(*args, timeout=120, json_response=True):
    r = subprocess.run(["aws", "--profile", PROFILE, "--region", REGION, "--no-cli-pager",
                        "--output", "json", *map(str,args)], capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(r.stderr.strip() or r.stdout.strip())
    if not json_response:
        if r.stdout.strip():
            print(r.stdout.strip())
        return {}
    return json.loads(r.stdout) if r.stdout.strip() else {}


def subnets():
    default = aws("ec2", "describe-vpcs", "--filters", "Name=is-default,Values=true")["Vpcs"]
    if len(default) != 1:
        raise ValueError("VPC padrão não encontrada. Não criamos rede automaticamente neste Lab.")
    vpc = default[0]["VpcId"]
    items = aws("ec2", "describe-subnets", "--filters", f"Name=vpc-id,Values={vpc}")["Subnets"]
    tables = aws("ec2", "describe-route-tables", "--filters", f"Name=vpc-id,Values={vpc}")["RouteTables"]
    main = next((t for t in tables if any(a.get("Main") for a in t["Associations"])), {})
    by_zone = {}
    for item in sorted(items, key=lambda s: (s["AvailabilityZone"], not s["DefaultForAz"], s["SubnetId"])):
        sid = item["SubnetId"]
        table = next((t for t in tables if any(a.get("SubnetId") == sid for a in t["Associations"])), main)
        public = any(r.get("DestinationCidrBlock") == "0.0.0.0/0" and r.get("State") == "active"
                     and r.get("GatewayId", "").startswith("igw-") for r in table.get("Routes", []))
        if public and item["State"] == "available" and item["AvailableIpAddressCount"] >= 4:
            by_zone.setdefault(item["AvailabilityZone"], sid)
    if len(by_zone) < 2:
        raise ValueError("A VPC padrão não tem duas sub-redes públicas disponíveis em AZs distintas.")
    return vpc, list(by_zone.items())[:2]


def bundle(path):
    inputs = [ROOT/"shared.py", ROOT/"focos.py", *(ROOT/"dados").iterdir(),
              *(ROOT/"api").glob("*.py"), ROOT/"api/index.html", *(ROOT/"worker").glob("*.py")]
    with path.open("wb") as raw, gzip.GzipFile(filename="",mode="wb",fileobj=raw,mtime=0) as gz:
        with tarfile.open(fileobj=gz,mode="w") as tar:
            for file in sorted(inputs):
                info = tar.gettarinfo(str(file), str(file.relative_to(ROOT)).replace(os.sep, "/"))
                info.uid = info.gid = info.mtime = 0
                info.uname = info.gname = ""
                with file.open("rb") as f:
                    tar.addfile(info,f)
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def spec(bucket, release, vpc, zones, cidr, ami):
    def ref(n): return {"Ref": n}
    def att(n, a): return {"Fn::GetAtt":[n,a]}
    suffix = release.upper()
    queue, dlq = "Fila"+suffix, "FilaErros"+suffix
    resources = {
      dlq: {"Type":"AWS::SQS::Queue","Properties":{"MessageRetentionPeriod":1209600,"SqsManagedSseEnabled":True}},
      queue: {"Type":"AWS::SQS::Queue","Properties":{"VisibilityTimeout":60,
          "ReceiveMessageWaitTimeSeconds":10,"SqsManagedSseEnabled":True,
          "RedrivePolicy":{"deadLetterTargetArn":att(dlq,"Arn"),"maxReceiveCount":5}}},
      "ApiSG":{"Type":"AWS::EC2::SecurityGroup","Properties":{"GroupDescription":"HTTP do projeto: somente IP da equipe",
          "VpcId":vpc,"SecurityGroupIngress":[{"IpProtocol":"tcp","FromPort":8080,"ToPort":8080,"CidrIp":cidr}]}},
      "WorkerSG":{"Type":"AWS::EC2::SecurityGroup","Properties":{"GroupDescription":"Worker: nenhuma porta de entrada","VpcId":vpc}}
    }
    outputs = {"QueueUrl":{"Value":ref(queue)}, "DeadLetterQueueUrl":{"Value":ref(dlq)},
               "Bucket":{"Value":bucket}}
    for label, n, sg, module in (("Api",0,"ApiSG","api.server"),("WorkerA",0,"WorkerSG","worker.run"),("WorkerB",1,"WorkerSG","worker.run")):
        name = label+suffix
        user_data = "\n".join([
          "#!/bin/bash","set -euxo pipefail","exec > >(tee -a /var/log/focos-bootstrap.log /dev/console) 2>&1",
          "dnf install -y python3.11 python3.11-pip",
          "install -d /opt/focos",
          f'aws s3 cp "s3://{bucket}/releases/{release}.tar.gz" /tmp/focos.tar.gz --region {REGION} --only-show-errors',
          "tar -xzf /tmp/focos.tar.gz -C /opt/focos",
          "python3.11 -m venv /opt/focos/venv",
          "/opt/focos/venv/bin/python -m pip install --disable-pip-version-check 'boto3>=1.38,<2'",
          "cat > /etc/systemd/system/focos.service <<'EOF'",
          "[Unit]","Description=Focos de Queimada - "+label,"After=network-online.target","Wants=network-online.target",
          "[Service]","User=ec2-user","WorkingDirectory=/opt/focos",
          f"Environment=BUCKET={bucket}",f"Environment=AWS_DEFAULT_REGION={REGION}",