"""AWS Academy us-east-1: preflight sem escrita e deploy por CloudFormation."""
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
          "Environment=QUEUE=${QueueURL}",f"Environment=RELEASE={release}",f"Environment=WORKER_ID={label}",
          "Environment=PYTHONUNBUFFERED=1","NoNewPrivileges=yes","PrivateTmp=yes",
          f"ExecStart=/opt/focos/venv/bin/python -m {module}","Restart=on-failure","RestartSec=4",
          "[Install]","WantedBy=multi-user.target","EOF","systemctl enable --now focos.service",
          "echo 'FOCOS: serviço instalado' >/dev/console"
        ])+"\n"
        resources[name] = {"Type":"AWS::EC2::Instance","Properties":{
          "ImageId":ami,"InstanceType":"t3.micro","IamInstanceProfile":"LabInstanceProfile",
          "CreditSpecification":{"CPUCredits":"standard"},"MetadataOptions":{"HttpTokens":"required","HttpEndpoint":"enabled"},
          "NetworkInterfaces":[{"DeviceIndex":"0","AssociatePublicIpAddress":True,
                                "SubnetId":zones[n][1],"GroupSet":[ref(sg)]}],
          "BlockDeviceMappings":[{"DeviceName":"/dev/xvda","Ebs":{"VolumeType":"gp3","VolumeSize":8,
                                                           "Encrypted":True,"DeleteOnTermination":True}}],
          "Tags":[{"Key":"Name","Value":f"focos-pa-{label.lower()}"}],
          "UserData":{"Fn::Base64":{"Fn::Sub":[user_data,{"QueueURL":ref(queue)}]}}}}
        outputs[label+"Id"] = {"Value":ref(name)}
        outputs[label+"AZ"] = {"Value":att(name,"AvailabilityZone")}
        if label=="Api":
            outputs["ApiUrl"] = {"Value":{"Fn::Sub":["http://${IP}:8080",{"IP":att(name,"PublicIp")}]}}
    return {"AWSTemplateFormatVersion":"2010-09-09","Description":"Projeto Tema F: API, SQS e dois workers entre AZs",
            "Resources":resources,"Outputs":outputs}


def get_stack(stack):
    items = aws("cloudformation","describe-stacks","--stack-name",stack)["Stacks"][0]["Outputs"]
    return {i["OutputKey"]:i["OutputValue"] for i in items}


def main():
    global PROFILE
    p = argparse.ArgumentParser()
    p.add_argument("acao", choices=["preflight","deploy","status","excluir-stack"])
    p.add_argument("--profile", default=PROFILE)
    p.add_argument("--stack", default="focos-pa")
    p.add_argument("--cidr", help="Seu IPv4 público com /32 (somente no deploy)")
    p.add_argument("--apply", action="store_true", help="Confirma que você quer criar recursos cobrados.")
    args = p.parse_args()
    PROFILE = args.profile
    if not re.fullmatch("[a-z][a-z0-9-]{1,30}",args.stack):
        p.error("Nome da stack: 2–31 caracteres, minúsculas, números e hífen.")
    if not shutil.which("aws"):
        p.error("Instale AWS CLI v2 e reabra o PowerShell.")
    if args.acao == "status":
        print(json.dumps(get_stack(args.stack), indent=2))
        return
    if args.acao == "excluir-stack":
        if not args.apply:
            p.error("Para excluir recursos da stack, confirme com --apply. O bucket permanece.")
        aws("cloudformation","delete-stack","--stack-name",args.stack)
        aws("cloudformation","wait","stack-delete-complete","--stack-name",args.stack,timeout=900)
        print("Stack removida. O bucket dedicado permanece; preserve as evidências antes de limpá-lo.")
        return
    vpc, zones = subnets()
    identity = aws("sts","get-caller-identity")
    print(f"Perfil {PROFILE} autenticado; {REGION}; {vpc}.")
    for zone, subnet in zones:
        print(f"  {zone} → {subnet}")
    # Valida existência da imagem; não verifica permissões de escrita.
    ami = aws("ssm","get-parameter","--name",
              "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64")["Parameter"]["Value"]
    print(f"Imagem do Amazon Linux: {ami}")
    if args.acao == "preflight":
        print("Somente leitura. Confirme saldo do Lab e permissões com o professor.")
        return
    try:
        net = ipaddress.IPv4Network(args.cidr or "")
        if net.prefixlen != 32 or not net.network_address.is_global:
            raise ValueError()
    except ValueError:
        p.error("Informe --cidr com o IPv4 público atual e máscara /32.")
    if not args.apply:
        p.error("Para criar recursos, confirme explicitamente com --apply.")
    account = identity["Account"]
    bucket = f"{args.stack}-dados-{account}-{REGION}"
    try:
        aws("s3api","head-bucket","--bucket",bucket,"--expected-bucket-owner",account)
    except RuntimeError as exc:
        if "404" not in str(exc) and "Not Found" not in str(exc):
            raise
        aws("s3api","create-bucket","--bucket",bucket)
    aws("s3api","put-public-access-block","--bucket",bucket,"--expected-bucket-owner",account,
        "--public-access-block-configuration","BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true")
    with tempfile.TemporaryDirectory() as d:
        package = Path(d)/"app.tar.gz"
        release = bundle(package)
        aws("s3","cp",package,f"s3://{bucket}/releases/{release}.tar.gz","--only-show-errors")
        template = Path(d)/"infra.json"
        template.write_text(json.dumps(spec(bucket,release,vpc,zones,str(net),ami)),encoding="utf-8")
        print("Criando/atualizando stack; aguarde. EC2 ainda pode levar alguns minutos para carregar a API.",flush=True)
        aws("cloudformation","deploy","--stack-name",args.stack,"--template-file",template,
             "--no-fail-on-empty-changeset",timeout=1200,json_response=False)
    print(json.dumps(get_stack(args.stack),indent=2))
    print("Dimensionamento: 3 t3.micro e 3 discos gp3 de 8 GiB; SQS/S3 por uso; 3 IPv4 públicos.")
    print("O resultado da stack não comprova que o código iniciou. Teste /health e um pedido pequeno.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError,ValueError,KeyError,subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"Não foi possível concluir: {exc}")
