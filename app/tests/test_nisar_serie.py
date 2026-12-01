"""Lógica pura de la serie corta: persistencia, fecha de cambio y corrimiento.

Las escenas sintéticas tienen fondo estable y uno o dos píxeles objetivo, que es
lo que hace el test realista: la mediana del delta sale del fondo y la
corrección de corrimiento no se come el cambio.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_serie -q
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    import cambio_serie
except ImportError:  # pragma: no cover
    cambio_serie = None


@unittest.skipIf(cambio_serie is None, "falta numpy")
class DeteccionEnSerie(unittest.TestCase):
    def _escena(self, valores: list[float], celdas=None, fondo: float = -8.0):
        """Pila con fondo estable y valores por fecha en las celdas indicadas."""
        celdas = celdas or [(0, 0)]
        pila = np.full((len(valores), 6, 6), fondo, dtype=np.float32)
        for indice, valor in enumerate(valores):
            for fila, columna in celdas:
                pila[indice, fila, columna] = valor
        return pila, np.ones_like(pila, dtype=bool)

    def test_bosque_estable_no_cambia(self):
        pila, valido = self._escena([-8, -8, -8, -8])

        mascara, fecha, por_fecha = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertFalse(mascara.any())
        self.assertEqual(int(fecha[0, 0]), -1)
        self.assertEqual(por_fecha, [0, 0, 0, 0])

    def test_caida_sostenida_se_detecta_en_su_fecha(self):
        pila, valido = self._escena([-8, -8, -13, -13])

        mascara, fecha, por_fecha = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertTrue(mascara[0, 0])
        self.assertEqual(int(fecha[0, 0]), 2)
        self.assertEqual(por_fecha, [0, 0, 1, 0])

    def test_caida_que_rebrota_no_es_desmonte(self):
        pila, valido = self._escena([-8, -13, -8, -8])

        mascara, _, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertFalse(mascara.any())

    def test_vegetacion_baja_no_es_bosque(self):
        pila, valido = self._escena([-20, -20, -26, -26])

        mascara, _, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertFalse(mascara.any())

    def test_la_caida_fuerte_que_cruza_hv_min_se_detecta(self):
        # Bosque sano que pierde 10 dB: la fecha de detección queda por debajo
        # de hv_min. La puerta tiene que mirar la referencia, no esa fecha.
        pila, valido = self._escena([-12.0, -13.0, -22.0, -22.5])

        mascara, fecha, por_fecha = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertTrue(mascara[0, 0])
        self.assertEqual(int(fecha[0, 0]), 2)
        self.assertEqual(por_fecha, [0, 0, 1, 0])

    def test_una_perdida_gradual_se_detecta(self):
        # 0,86 dB por fecha: nunca hay un salto mayor al umbral, pero acumula.
        pila, valido = self._escena([-9.33, -9.95, -10.64, -11.91])

        mascara, fecha, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertTrue(mascara[0, 0])
        self.assertEqual(int(fecha[0, 0]), 3)

    def test_el_corrimiento_global_no_inventa_cambio(self):
        # Toda la escena 1,5 dB más oscura: es calibración/humedad, no pérdida.
        pila, valido = self._escena([-8, -9.5, -9.5, -9.5], celdas=[(0, 0), (2, 3)])

        mascara, _, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertFalse(mascara.any())

    def test_sin_correccion_una_escena_uniforme_se_marca(self):
        # Documenta por qué la corrección existe: sin ella el offset es cambio.
        pila, valido = self._escena([-8, -12, -12, -12], celdas=[(0, 0), (2, 3)])

        mascara, _, _ = cambio_serie.detectar(
            pila, valido, 2.0, -15.5, corregir=False
        )

        self.assertTrue(mascara.any())

    def test_una_fecha_sin_dato_no_bloquea_la_persistencia(self):
        pila, valido = self._escena([-8, -8, -13, -13])
        valido[3] = False

        mascara, fecha, _ = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertTrue(mascara[0, 0])
        self.assertEqual(int(fecha[0, 0]), 2)

    def test_un_pixel_puede_cambiar_en_distintas_fechas(self):
        pila = np.full((3, 6, 6), -8.0, dtype=np.float32)
        pila[1, 0, 0] = -13.0  # cambia en la fecha 1 y se sostiene
        pila[2, 0, 0] = -13.0
        pila[2, 0, 1] = -13.0  # cambia recién en la fecha 2
        valido = np.ones_like(pila, dtype=bool)

        mascara, fecha, por_fecha = cambio_serie.detectar(pila, valido, 2.0, -15.5)

        self.assertEqual(int(fecha[0, 0]), 1)
        self.assertEqual(int(fecha[0, 1]), 2)
        self.assertEqual(por_fecha, [0, 1, 1])

    def test_los_huecos_de_la_mayoria_heredan_la_fecha_mas_temprana(self):
        # Un píxel agregado por la mayoría 3x3 hereda la fecha del vecino más
        # temprano; las fechas descartadas por la mayoría siguen siendo donantes.
        mascara = np.zeros((3, 3), dtype=bool)
        mascara[1, 1] = True
        fecha = np.full((3, 3), -1, dtype=np.int8)
        fecha[0, 0] = 3  # descartado por la mayoría, pero es una detección real
        fecha[2, 2] = 2

        heredada = cambio_serie.heredar_fecha(mascara, fecha)

        self.assertEqual(int(heredada[1, 1]), 2)
        self.assertEqual(int(heredada[0, 0]), -1)  # fuera de la máscara final
        self.assertEqual(int(heredada[mascara].min()), 2)

    def test_heredar_fecha_no_inventa_si_no_hay_vecinos(self):
        mascara = np.zeros((4, 4), dtype=bool)
        mascara[2, 2] = True
        fecha = np.full((4, 4), -1, dtype=np.int8)

        heredada = cambio_serie.heredar_fecha(mascara, fecha)

        self.assertEqual(int(heredada[2, 2]), -1)

    def test_formas_invalidas(self):
        with self.assertRaises(ValueError):
            cambio_serie.detectar(np.zeros((2, 2)), np.ones((2, 2), bool), 2, -15)
        with self.assertRaises(ValueError):
            cambio_serie.detectar(np.zeros((1, 2, 2)), np.ones((1, 2, 2), bool), 2, -15)
        with self.assertRaises(ValueError):
            cambio_serie.detectar(
                np.zeros((2, 2, 2)), np.ones((2, 2, 2), bool), 2, -15, referencias=[0, 5]
            )


@unittest.skipIf(cambio_serie is None, "falta numpy")
class Estacional(unittest.TestCase):
    def test_empareja_el_mismo_mes_de_otro_anio(self):
        fechas = ["2025-11-21", "2026-06-13", "2026-11-16"]

        referencias = cambio_serie.referencias_estacionales(fechas)

        self.assertEqual(referencias, [0, -1, 0])

    def test_no_empareja_dentro_del_mismo_anio(self):
        fechas = ["2026-06-13", "2026-11-16", "2026-11-25"]

        referencias = cambio_serie.referencias_estacionales(fechas)

        self.assertEqual(referencias, [0, -1, -1])

    def test_empareja_noviembre_de_dos_anios(self):
        fechas = ["2025-11-21", "2026-06-13", "2026-11-16", "2027-06-20"]

        referencias = cambio_serie.referencias_estacionales(fechas)

        self.assertEqual(referencias, [0, -1, 0, 1])

    def test_diciembre_empareja_con_diciembre_del_anio_anterior(self):
        fechas = ["2025-12-27", "2026-03-09", "2026-12-15"]

        referencias = cambio_serie.referencias_estacionales(fechas, tolerancia_dias=30)

        self.assertEqual(referencias, [0, -1, 0])

    def test_empareja_con_tolerancia_amplia_cruzando_el_anio(self):
        fechas = ["2025-12-27", "2026-01-08"]

        referencias = cambio_serie.referencias_estacionales(fechas, tolerancia_dias=40)

        self.assertEqual(referencias, [0, 0])

    def test_sin_partner_cae_en_la_primera(self):
        fechas = ["2026-06-13", "2026-11-16"]

        referencias = cambio_serie.referencias_estacionales(fechas)

        self.assertEqual(referencias, [0, -1])

    def test_el_baseline_estacional_no_marca_lo_estacional(self):
        # El píxel está bajo en la estación seca de los dos años: caer contra la
        # primera fecha no es desmonte, y contra su propio año tampoco.
        pila = np.full((4, 6, 6), -8.0, dtype=np.float32)
        for indice in (1, 2, 3):
            pila[indice, 0, 0] = -13.0
        valido = np.ones_like(pila, dtype=bool)

        mascara, _, _ = cambio_serie.detectar(
            pila, valido, 2.0, -15.5, referencias=[0, 0, 0, 2]
        )

        self.assertFalse(mascara[0, 0])

    def test_el_baseline_estacional_marca_la_caida_contra_el_anio_anterior(self):
        pila = np.full((4, 6, 6), -8.0, dtype=np.float32)
        pila[3, 0, 0] = -13.0
        valido = np.ones_like(pila, dtype=bool)

        mascara, fecha, _ = cambio_serie.detectar(
            pila, valido, 2.0, -15.5, referencias=[0, 0, 0, 2]
        )

        self.assertTrue(mascara[0, 0])
        self.assertEqual(int(fecha[0, 0]), 3)

    def test_los_corrimientos_usan_la_referencia_de_cada_fecha(self):
        pila = np.full((3, 6, 6), -8.0, dtype=np.float32)
        pila[1, :, :] = -12.0  # la escena se va 4 dB abajo y se queda
        pila[2, :, :] = -12.0
        valido = np.ones_like(pila, dtype=bool)

        propios = cambio_serie.corrimientos(pila, valido, referencias=[0, 0, 1])
        contra_la_primera = cambio_serie.corrimientos(pila, valido, referencias=[0, 0, 0])

        self.assertEqual(propios[2], 0.0)
        self.assertEqual(contra_la_primera[2], -4.0)


if __name__ == "__main__":
    unittest.main()
