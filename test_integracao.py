import collections
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from api.server import serve, status, submit
from shared import result_key
from worker.run import load_data, process


class Memory:
    def __init__(self):
        self.objects = {}
        self.messages = collections.deque()
        self.acked = []
        self.lock = threading.Lock()

    def put_once(self, key, value):
        with self.lock:
            if key in self.objects:
                return False
            self.objects[key] = value
            return True

    def get(self, key):
        return self.objects.get(key)

    def keys(self, prefix):
        with self.lock:
            return sorted(k for k in self.objects if k.startswith(prefix))

    def send(self, tasks):
        self.messages.extend({"Body":json.dumps(task),"Attributes":{"ApproximateReceiveCount":"1"}} for task in tasks)

    def ack(self, msg):
        self.acked.append(msg)


def payload(**overrides):
    return dict(chave="1234567890abcdef1234567890abcdef",inicio="2025-01-01",fim="2025-12-31") | overrides


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.groups = load_data()

    def setUp(self):
        self.store = Memory()

    def test_http_ano_completo(self):
        with serve(self.store,port=0) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            base=f"http://127.0.0.1:{server.server_port}"
            try:
                req=Request(base+"/jobs",data=json.dumps(payload()).encode(),headers={"Content-Type":"application/json"})
                with urlopen(req,timeout=5) as r:
                    self.assertEqual(202,r.status)
                    j=json.load(r)
                with urlopen(base+j["consulta"],timeout=5) as r:
                    self.assertEqual(0,json.load(r)["concluidos"])
                while self.store.messages:
                    process(self.store,self.groups,self.store.messages.popleft())
                with urlopen(base+j["consulta"],timeout=5) as r:
                    data=json.load(r)
                self.assertTrue(data["completo"])
                self.assertEqual(144,data["concluidos"])
                results=[self.store.get(result_key(j["job"],m["codigo"])) for m in data["municipios"]]
                self.assertEqual(18367,sum(m["focos"] for m in results))
                self.assertEqual(3,sum(m["focos"]==0 for m in results))
                pacaja=next(m for m in data["municipios"] if m["nome"]=="Pacajá")
                with urlopen(base+pacaja["url"],timeout=5) as r:
                    self.assertEqual(823,len(json.load(r)["mapa"]["features"]))
                bad=Request(base+"/jobs",data=json.dumps(payload(inicio="2024-01-01")).encode(),
                            headers={"Content-Type":"application/json"})
                with self.assertRaises(HTTPError) as err:
                    urlopen(bad,timeout=5)
                self.assertEqual(400,err.exception.code)
                with urlopen(base+"/",timeout=5) as r:
                    self.assertIn("Focos de queimada",r.read().decode())
            finally:
                server.shutdown()
                thread.join()

    def test_repeticao_mesmo_job_um_resultado(self):
        p = payload(municipios=["1505486"])
        j = submit(self.store,p)["job"]
        self.assertEqual(j,submit(self.store,p)["job"])
        self.assertEqual(2,len(self.store.messages))
        while self.store.messages:
            process(self.store,self.groups,self.store.messages.popleft())
        self.assertEqual([result_key(j,"1505486")],self.store.keys(f"{j}/resultados/"))
        self.assertEqual(2,len(self.store.acked))

    def test_interrupcao_e_reentrega_simuladas(self):
        j=submit(self.store,payload(municipios=["1505486"],demo_segundos=45))["job"]
        message=self.store.messages.popleft()
        def interrupted(seconds):
            self.assertEqual(45,seconds)
            raise InterruptedError()
        with self.assertRaises(InterruptedError):
            process(self.store,self.groups,message,label="WorkerA",sleep=interrupted)
        self.assertFalse(self.store.acked)
        self.assertFalse(status(self.store,j)["completo"])
        message["Attributes"]["ApproximateReceiveCount"]="2"
        process(self.store,self.groups,message,label="WorkerB",sleep=lambda _:self.fail("não atrasar reentrega"))
        result=self.store.get(result_key(j,"1505486"))
        self.assertEqual(("WorkerB",2,823),(result["worker"],result["tentativa"],result["focos"]))
        self.assertEqual(2,len(status(self.store,j)["tentativas"]))

    def test_deploy_template_two_azs_no_ingress_workers(self):
        module=Path(__file__).parent/"scripts/deploy.py"
        spec=importlib.util.spec_from_file_location("deploy",module)
        d=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(d)
        zones=[("us-east-1a","subnet-aaa"),("us-east-1b","subnet-bbb")]
        t=d.spec("example-bucket","abcd","vpc-example",zones,"192.0.2.10/32","ami-test")
        instances=[r["Properties"] for r in t["Resources"].values() if r["Type"]=="AWS::EC2::Instance"]
        self.assertEqual(3,len(instances))
        self.assertEqual({"subnet-aaa","subnet-bbb"},{i["NetworkInterfaces"][0]["SubnetId"] for i in instances})
        self.assertNotIn("SecurityGroupIngress",t["Resources"]["WorkerSG"]["Properties"])
        self.assertTrue(all(i["IamInstanceProfile"]=="LabInstanceProfile" for i in instances))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(d.bundle(Path(tmp)/"a"),d.bundle(Path(tmp)/"b"))


if __name__ == "__main__":
    unittest.main()
