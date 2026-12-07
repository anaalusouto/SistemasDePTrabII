"""Processo filho descartável: recebe os pontos de um único município pelo stdin."""
import json
import sys
from focos import processar_municipio

if __name__ == "__main__":
    task = json.load(sys.stdin)
    _, collection = processar_municipio((task["nome"], task["pontos"]))
    json.dump(collection, sys.stdout, ensure_ascii=True, separators=(",", ":"))
