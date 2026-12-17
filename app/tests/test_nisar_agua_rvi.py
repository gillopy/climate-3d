"""Reglas puras del umbral automático de agua y del recorte del RVI.

Sin red y sin abrir .h5: se cargan los prototipos por ruta y se ejercitan las
funciones puras que resuelven el umbral de agua por percentil y el recorte del
RVI a [0, 1].

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_agua_rvi -q
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun", RAIZ / "prototipos"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))


def _cargar_modulo(nombre: str, ruta: Path):
    """Carga un prototipo por ruta: esos scripts no son un paquete importable."""
    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


try:
    agua = _cargar_modulo("nisar_agua", RAIZ / "prototipos" / "nisar_agua.py")
    rvi = _cargar_modulo("nisar_rvi", RAIZ / "prototipos" / "nisar_rvi.py")
except (ImportError, OSError):  # pragma: no cover - faltan dependencias del venv
    agua = rvi = None


@unittest.skipIf(agua is None, "el producto agua necesita el venv del pipeline")
class UmbralAuto(unittest.TestCase):
    LO = -22.0
    HI = -18.0

    def test_rampa_conocida_devuelve_el_percentil_2(self):
        # 101 muestras de -22 a -14: el percentil 2 cae justo en -21.84. El p1
        # (-21.92) quedaba demasiado cerca del piso y dejaba afuera los bordes
        # someros de los embalses.
        rampa = np.linspace(-22.0, -14.0, 101)

        umbral = agua.umbral_auto(rampa)

        self.assertAlmostEqual(umbral, -21.84, places=4)
        self.assertAlmostEqual(umbral, float(np.percentile(rampa, 2)), places=6)

    def test_sin_valores_finitos_devuelve_lo(self):
        self.assertEqual(agua.umbral_auto(np.full(10, -9999.0)), self.LO)
        self.assertEqual(agua.umbral_auto(np.full(10, np.nan)), self.LO)

    def test_valores_extremos_se_acotan_en_los_dos_sentidos(self):
        bajos = np.array([-100.0, -90.0, -80.0])
        altos = np.array([-13.0, -12.0, -11.0])

        self.assertEqual(agua.umbral_auto(bajos), self.LO)
        # El techo es -18: por encima de eso ya se cuela suelo humedo.
        self.assertEqual(agua.umbral_auto(altos), self.HI)


@unittest.skipIf(agua is None, "el producto agua necesita el venv del pipeline")
class CompararMascaras(unittest.TestCase):
    """Delta entre dos máscaras de agua del mismo track/frame (en ha)."""

    def test_delta_entre_dos_mascaras_de_agua(self):
        # Grilla de 2x2 de 100 m: cada píxel son 1 ha.
        antes = np.array([[True, True], [False, False]])
        despues = np.array([[True, False], [True, False]])
        valido = np.ones((2, 2), dtype=bool)

        mascaras, stats = agua.comparar_mascaras(
            antes, despues, valido, valido, 100.0, 100.0
        )

        self.assertEqual(stats["conteos_px"]["nueva"], 1)
        self.assertEqual(stats["conteos_px"]["perdida"], 1)
        self.assertEqual(stats["conteos_px"]["estable"], 1)
        self.assertTrue(mascaras["nueva"][1, 0])
        self.assertTrue(mascaras["perdida"][0, 1])
        self.assertTrue(mascaras["estable"][0, 0])
        self.assertEqual(stats["areas_ha"]["agua_antes_ha"], 2.0)
        self.assertEqual(stats["areas_ha"]["agua_despues_ha"], 2.0)
        self.assertEqual(stats["areas_ha"]["agua_nueva_ha"], 1.0)
        self.assertEqual(stats["areas_ha"]["agua_perdida_ha"], 1.0)
        self.assertEqual(stats["areas_ha"]["agua_estable_ha"], 1.0)
        self.assertEqual(stats["areas_ha"]["agua_delta_ha"], 0.0)

    def test_el_cambio_solo_se_cuenta_donde_las_dos_fechas_tienen_dato(self):
        # (0,0) agua estable; (0,1) agua que el después no tiene dato de ver;
        # (1,0) agua que el antes no tiene dato de ver; (1,1) seco en ambas.
        antes = np.array([[True, True], [False, False]])
        despues = np.array([[True, False], [True, False]])
        valido_antes = np.array([[True, True], [False, True]])
        valido_despues = np.array([[True, False], [True, True]])

        mascaras, stats = agua.comparar_mascaras(
            antes, despues, valido_antes, valido_despues, 100.0, 100.0
        )

        self.assertFalse(mascaras["nueva"][1, 0])
        self.assertFalse(mascaras["perdida"][0, 1])
        self.assertEqual(stats["conteos_px"]["nueva"], 0)
        self.assertEqual(stats["conteos_px"]["perdida"], 0)
        self.assertEqual(stats["conteos_px"]["estable"], 1)
        self.assertEqual(stats["conteos_px"]["validos_ambos"], 2)
        # Cada máscara se mide sobre sus propios píxeles válidos.
        self.assertEqual(stats["areas_ha"]["agua_antes_ha"], 2.0)
        self.assertEqual(stats["areas_ha"]["agua_despues_ha"], 2.0)
        self.assertEqual(stats["areas_ha"]["agua_delta_ha"], 0.0)
        self.assertEqual(stats["porcentajes"]["agua_antes_pct"], 66.67)
        self.assertEqual(stats["porcentajes"]["agua_despues_pct"], 66.67)

    def test_el_mapa_de_cambio_destaca_el_agua_nueva(self):
        mascaras = {
            "antes": np.zeros((1, 3), dtype=bool),
            "despues": np.zeros((1, 3), dtype=bool),
            "nueva": np.array([[True, False, False]]),
            "perdida": np.array([[False, False, True]]),
            "estable": np.array([[False, True, False]]),
            "validos_ambos": np.ones((1, 3), dtype=bool),
        }

        rgb = agua._pintar_cambio(mascaras)

        np.testing.assert_array_equal(rgb[0, 0], agua.AMARILLO_NUEVA)
        np.testing.assert_array_equal(rgb[0, 1], agua.AZUL_ESTABLE)
        np.testing.assert_array_equal(rgb[0, 2], agua.NARANJA_PERDIDA)

    def test_el_mapa_de_cambio_se_solapa_sobre_el_fondo_satelital(self):
        mascaras = {
            "antes": np.zeros((2, 2), dtype=bool),
            "despues": np.zeros((2, 2), dtype=bool),
            "nueva": np.array([[True, False], [False, False]]),
            "perdida": np.array([[False, True], [False, False]]),
            "estable": np.array([[False, False], [True, False]]),
            "validos_ambos": np.ones((2, 2), dtype=bool),
        }
        fondo = np.full((2, 2, 3), 100, dtype=np.uint8)

        rgb = agua._pintar_cambio(mascaras, fondo)

        # Fuera de las máscaras se ve el color real del fondo.
        np.testing.assert_array_equal(rgb[1, 1], fondo[1, 1])
        # Dentro, el color de la categoría queda mezclado con el fondo a
        # nuestro alfa (ni fondo puro ni color puro).
        for (fila, col), color in (
            ((0, 0), agua.AMARILLO_NUEVA),
            ((0, 1), agua.NARANJA_PERDIDA),
            ((1, 0), agua.AZUL_ESTABLE),
        ):
            self.assertFalse(np.array_equal(rgb[fila, col], fondo[fila, col]))
            self.assertFalse(np.array_equal(rgb[fila, col], color))
            # Cada canal queda entre el fondo y el color puro.
            for canal in range(3):
                valor = int(rgb[fila, col, canal])
                bajo = min(int(fondo[fila, col, canal]), int(color[canal]))
                alto = max(int(fondo[fila, col, canal]), int(color[canal]))
                self.assertTrue(bajo <= valor <= alto)

        # Las capas de antes/después también usan el fondo satelital.
        agua_mask = np.array([[True, False], [False, False]])
        valido = np.ones((2, 2), dtype=bool)
        capa = agua._pintar_mascara(agua_mask, valido, fondo)
        np.testing.assert_array_equal(capa[1, 1], fondo[1, 1])
        self.assertFalse(np.array_equal(capa[0, 0], fondo[0, 0]))
        self.assertFalse(np.array_equal(capa[0, 0], agua.AZUL_ESTABLE))

    def test_el_delta_neto_lleva_signo_y_el_relativo_evita_dividir_por_cero(self):
        antes = np.array([[False, False]])
        despues = np.array([[True, True]])
        valido = np.ones((1, 2), dtype=bool)

        _, stats = agua.comparar_mascaras(antes, despues, valido, valido, 100.0, 100.0)

        self.assertEqual(stats["areas_ha"]["agua_nueva_ha"], 2.0)
        self.assertEqual(stats["areas_ha"]["agua_delta_ha"], 2.0)
        self.assertEqual(stats["porcentajes"]["agua_despues_pct"], 100.0)
        self.assertEqual(stats["porcentajes"]["agua_antes_pct"], 0.0)
        self.assertIsNone(stats["porcentajes"]["agua_delta_pct"])

        _, baja = agua.comparar_mascaras(despues, antes, valido, valido, 100.0, 100.0)
        self.assertEqual(baja["areas_ha"]["agua_delta_ha"], -2.0)
        self.assertEqual(baja["porcentajes"]["agua_delta_pct"], -100.0)


@unittest.skipIf(rvi is None, "el producto rvi necesita el venv del pipeline")
class RecorteRvi(unittest.TestCase):
    def test_un_valor_mayor_a_uno_se_recorta(self):
        valores = np.array([0.5, 1.4, -0.2, np.nan, 0.9])

        recortados, _ = rvi.recortar_rvi(valores)

        self.assertEqual(float(recortados[1]), 1.0)
        self.assertEqual(float(recortados[2]), 0.0)
        self.assertEqual(float(recortados[0]), 0.5)
        self.assertEqual(float(recortados[4]), 0.9)
        self.assertTrue(np.isnan(recortados[3]))

    def test_el_porcentaje_va_sobre_los_finitos(self):
        valores = np.array([0.5, 1.4, -0.2, np.nan, 0.9])

        _, pct = rvi.recortar_rvi(valores)

        # 2 de 4 finitos cambiaron; el NaN no cuenta.
        self.assertAlmostEqual(pct, 50.0, places=6)

    def test_sin_recortes_el_porcentaje_es_cero(self):
        valores = np.array([0.0, 0.5, 1.0, np.nan])

        recortados, pct = rvi.recortar_rvi(valores)

        self.assertAlmostEqual(pct, 0.0, places=6)
        np.testing.assert_allclose(recortados[:3], [0.0, 0.5, 1.0])


if __name__ == "__main__":
    unittest.main()
