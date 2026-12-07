import io
import unittest
from datetime import date
from focos import calcular, ler_focos

CSV = '''estado,municipio,data_pas,lat,lon
PARÁ,BELÉM,2025-01-01 12:00:00,-1.4,-48.5
PARÁ,BELÉM,2025-12-31 23:59:00,-1.5,-48.6
PARÁ,SANTARÉM,2025-05-01 12:00:00,-2.4,-54.7
PARÁ,BELÉM,2026-01-01 00:00:00,-1.4,-48.5
AMAZONAS,MANAUS,2025-01-01 12:00:00,-3.1,-60.0
'''
INI, FIM = date(2025, 1, 1), date(2025, 12, 31)


class FocosTest(unittest.TestCase):
    def test_ano_estado_e_limites_inclusivos(self):
        grupos = ler_focos(io.StringIO(CSV), INI, FIM)
        self.assertEqual({k: len(v) for k, v in grupos.items()}, {'BELÉM': 2, 'SANTARÉM': 1})

    def test_recorte_e_ordem_geojson(self):
        resultado = calcular(ler_focos(io.StringIO(CSV), INI, FIM, 'belem'))
        self.assertEqual(list(resultado), ['BELÉM'])
        self.assertEqual(resultado['BELÉM']['features'][0]['geometry']['coordinates'], [-48.5, -1.4])

    def test_paralelo_igual_ao_sequencial(self):
        grupos = ler_focos(io.StringIO(CSV), INI, FIM)
        self.assertEqual(calcular(grupos, 1), calcular(grupos, 2))

    def test_rejeita_intervalo_invertido(self):
        with self.assertRaises(ValueError):
            ler_focos(io.StringIO(CSV), FIM, INI)


if __name__ == '__main__':
    unittest.main()
