"""Núcleo local do tema F: recorte temporal, contagem e pontos por município."""
import argparse
import csv
import io
import json
import unicodedata
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path
from zipfile import ZipFile

FONTE = ('https://dataserver-coids.inpe.br/queimadas/queimadas/focos/'
         'csv/anual/Brasil_sat_ref/focos_br_ref_2025.zip')


def normalizar(texto):
    return ''.join(c for c in unicodedata.normalize('NFKD', texto.strip().upper())
                   if not unicodedata.combining(c))


def ler_focos(entrada, inicio, fim, municipio=None):
    if inicio > fim:
        raise ValueError('A data inicial deve ser anterior ou igual à final.')
    leitor = csv.DictReader(entrada)
    exigidas = {'estado', 'municipio', 'data_pas', 'lat', 'lon'}
    faltantes = exigidas - set(leitor.fieldnames or [])
    if faltantes:
        raise ValueError(f'Colunas ausentes no CSV: {", ".join(sorted(faltantes))}')
    grupos = {}
    for linha in leitor:
        if normalizar(linha['estado']) not in {'PARA', 'PA'}:
            continue
        nome = (linha['municipio'] or '').strip()
        if municipio and normalizar(nome) != normalizar(municipio):
            continue
        dia = date.fromisoformat(linha['data_pas'].strip()[:10])
        if not inicio <= dia <= fim:
            continue
        lat, lon = float(linha['lat']), float(linha['lon'])
        if not nome or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f'Município ou coordenada inválida na linha {leitor.line_num}.')
        grupos.setdefault(nome, []).append((lon, lat, dia.isoformat()))
    return grupos


def carregar(caminho, inicio, fim, municipio=None):
    caminho = Path(caminho)
    if caminho.suffix.lower() == '.zip':
        with ZipFile(caminho) as z:
            candidatos = [n for n in z.namelist() if n.lower().endswith('.csv')]
            if len(candidatos) != 1:
                raise ValueError('O ZIP precisa conter exatamente um CSV.')
            with z.open(candidatos[0]) as dados, io.TextIOWrapper(dados, encoding='utf-8-sig', newline='') as f:
                return ler_focos(f, inicio, fim, municipio)
    with caminho.open(encoding='utf-8-sig', newline='') as f:
        return ler_focos(f, inicio, fim, municipio)


def processar_municipio(tarefa):
    """Unidade de trabalho reaproveitável: um município por tarefa."""
    municipio, pontos = tarefa
    return municipio, {'type': 'FeatureCollection', 'features': [
        {'type': 'Feature',
         'geometry': {'type': 'Point', 'coordinates': [lon, lat]},
         'properties': {'municipio': municipio, 'data': dia}}
        for lon, lat, dia in pontos]}


def calcular(grupos, processos=1):
    if processos < 1:
        raise ValueError('Use ao menos um processo.')
    tarefas = sorted(grupos.items())
    if processos == 1 or not tarefas:
        return dict(map(processar_municipio, tarefas))
    with ProcessPoolExecutor(max_workers=processos) as pool:
        return dict(pool.map(processar_municipio, tarefas))


def salvar(resultados, pasta, inicio, fim):
    pasta.mkdir(parents=True, exist_ok=True)
    resumo = {'inicio': inicio.isoformat(), 'fim': fim.isoformat(),
              'municipios_com_focos': len(resultados), 'total_focos': 0, 'municipios': []}
    for i, (municipio, colecao) in enumerate(resultados.items(), 1):
        arquivo = f'municipio-{i:03}.geojson'
        (pasta / arquivo).write_text(json.dumps(colecao, ensure_ascii=False), encoding='utf-8')
        contagem = len(colecao['features'])
        resumo['total_focos'] += contagem
        resumo['municipios'].append({'municipio': municipio, 'focos': contagem, 'mapa': arquivo})
    (pasta / 'resumo.json').write_text(json.dumps(resumo, ensure_ascii=False, indent=2), encoding='utf-8')
    return resumo


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('arquivo', help='CSV do INPE ou seu ZIP original')
    p.add_argument('--inicio', type=date.fromisoformat, required=True)
    p.add_argument('--fim', type=date.fromisoformat, required=True)
    p.add_argument('--municipio', help='Recorte opcional, ex.: Belém')
    p.add_argument('--processos', type=int, default=1)
    p.add_argument('--saida', type=Path, default=Path('resultado'))
    args = p.parse_args()
    try:
        if args.saida.exists() and any(args.saida.iterdir()):
            p.error('Use uma pasta de saída nova ou vazia.')
        grupos = carregar(args.arquivo, args.inicio, args.fim, args.municipio)
        resumo = salvar(calcular(grupos, args.processos), args.saida, args.inicio, args.fim)
    except (ValueError, OSError) as e:
        p.error(str(e))
    print(f"{resumo['total_focos']} focos em {resumo['municipios_com_focos']} municípios com registros.")


if __name__ == '__main__':
    main()
