"""Agua óptica Sentinel-2 L2A/L1C: núcleo, API, receta y conteos.

Sin red: el catálogo se mockea en la API; la lectura real de B03/B08 se prueba
en las corridas manuales.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_s2_agua -q
"""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    from fastapi.testclient import TestClient

    from app.api import sentinel2
    from app.api.main import app
    from app.api.recipes import _s2_instante, planear
    from comun import sentinel2_agua as s2
except ImportError:  # pragma: no cover - faltan dependencias del venv
    TestClient = None
    sentinel2 = None
    app = None
    planear = None
    _s2_instante = None
    s2 = None

CAJA = "-57.739334,-25.427772,-57.575912,-25.233827"
ANTES = "S2B_21JVM_20261211_0_L2A"
DESPUES = "S2C_21JVM_20261213_0_L2A"


def _cargar_modulo(nombre: str, ruta: Path):
    especificacion = importlib.util.spec_from_file_location(nombre, ruta)
    modulo = importlib.util.module_from_spec(especificacion)
    sys.modules[nombre] = modulo
    especificacion.loader.exec_module(modulo)
    return modulo


try:
    s2_agua_proto = _cargar_modulo("s2_agua_proto", RAIZ / "prototipos" / "s2_agua.py")
except Exception:  # pragma: no cover - faltan dependencias del venv
    s2_agua_proto = None


class Nucleo(unittest.TestCase):
    def test_agrupar_junta_dos_tiles_de_la_misma_pasada(self):
        fila_a = {
            "id": "S2C_21JVM_20261213_0_L2A",
            "datetime": "2026-12-13T13:59:45+00:00",
            "fecha": "2026-12-13",
            "plataforma": "sentinel-2c",
            "nube": 10.0,
            "tile": "MGRS-21JVM",
            "pasada": "GS2C_20261213T134731",
            "footprint": [[-58.0, -26.3], [-56.9, -26.3], [-56.9, -25.3], [-58.0, -25.3], [-58.0, -26.3]],
        }
        fila_b = {
            **fila_a,
            "id": "S2C_21JVN_20261213_0_L2A",
            "tile": "MGRS-21JVN",
            "nube": 30.0,
        }
        fila_c = {
            **fila_a,
            "id": "S2B_21JVM_20261211_0_L2A",
            "fecha": "2026-12-11",
            "datetime": "2026-12-11T14:09:43+00:00",
            "pasada": "GS2B_20261211T140000",
        }
        escenas = s2.agrupar([fila_c, fila_b, fila_a])
        self.assertEqual(len(escenas), 2)
        self.assertEqual(escenas[0]["fecha"], "2026-12-11")
        grupo = escenas[1]
        self.assertEqual(grupo["ids"], [fila_a["id"], fila_b["id"]])
        self.assertEqual(len(grupo["tiles"]), 2)
        self.assertEqual(grupo["nube"], 30.0)
        self.assertEqual(grupo["id"], fila_a["id"])

    def test_agrupar_prefiere_la_version_mas_nueva_del_mismo_tile(self):
        fila_0 = {
            "id": "S2C_21JVM_20261106_0_L2A",
            "datetime": "2026-11-06T13:59:00+00:00",
            "fecha": "2026-11-06",
            "plataforma": "sentinel-2c",
            "nube": 20.0,
            "tile": "MGRS-21JVM",
            "pasada": "GS2C_20261106T135741",
            "secuencia": 0,
            "updated": "2026-11-06T17:14:06Z",
        }
        fila_1 = {
            **fila_0,
            "id": "S2C_21JVM_20261106_1_L2A",
            "secuencia": 1,
            "updated": "2026-11-06T18:38:02Z",
        }
        escenas = s2.agrupar([fila_0, fila_1])
        self.assertEqual(len(escenas), 1)
        self.assertEqual(escenas[0]["ids"], [fila_1["id"]])
        self.assertEqual(len(escenas[0]["tiles"]), 1)

    def test_factor_l2a_earthsearch_no_duplica_offset(self):
        item = SimpleNamespace(
            id="x",
            properties={"earthsearch:boa_offset_applied": True, "s2:product_type": "S2MSI2A"},
            assets={
                "green": SimpleNamespace(
                    extra_fields={"raster:bands": [{"scale": 0.0001, "offset": -0.1}]}
                )
            },
        )
        escala, offset = s2._factor(item, "green")
        self.assertAlmostEqual(escala, 0.0001)
        self.assertEqual(offset, 0.0)

    def test_factor_l1c_usa_el_offset_del_metadata(self):
        item = SimpleNamespace(
            id="x",
            properties={"s2:product_type": "S2MSI1C"},
            assets={
                "green": SimpleNamespace(
                    extra_fields={"raster:bands": [{"scale": 0.0001, "offset": -0.1}]}
                )
            },
        )
        escala, offset = s2._factor(item, "green")
        self.assertAlmostEqual(escala, 0.0001)
        self.assertAlmostEqual(offset, -0.1)

    def test_mascara_agua_manual_filtra_objetos_pequenos(self):
        ndwi = np.full((5, 5), -0.5, dtype="float32")
        ndwi[0:2, 0:2] = 0.6   # 4 px -> se queda
        ndwi[4, 4] = 0.8       # 1 px -> se descarta
        mascara, umbral = s2.mascara_agua(ndwi, modo="manual", umbral=0.1, min_px=4)
        self.assertEqual(umbral, 0.1)
        self.assertFalse(mascara[4, 4])
        self.assertTrue(mascara[0:2, 0:2].all())
        self.assertEqual(int(mascara.sum()), 4)

    def test_mascara_agua_auto_otsu_separa_agua(self):
        ndwi = np.full((10, 20), -0.4, dtype="float32")
        ndwi[:, 10:] = 0.5
        ndwi[0, 0] = np.nan
        mascara, umbral = s2.mascara_agua(ndwi, modo="auto", min_px=1)
        self.assertGreater(umbral, -0.4)
        self.assertLess(umbral, 0.5)
        self.assertEqual(int(mascara.sum()), 100)
        self.assertFalse(mascara[0, 0])

    def test_comparar_calcula_nueva_perdida_estable(self):
        from rasterio.transform import from_origin

        ndwi = np.zeros((10, 10), dtype="float32")
        antes = np.zeros((10, 10), dtype=bool)
        despues = np.zeros((10, 10), dtype=bool)
        antes[:, 0:2] = True      # 20 px
        despues[:, 8:10] = True   # 20 px
        transform = from_origin(0.0, 100.0, 10.0, 10.0)  # 100 m2 por px
        mascaras, stats = s2.comparar(ndwi, ndwi, antes, despues, transform)
        self.assertEqual(int(mascaras["nueva"].sum()), 20)
        self.assertEqual(int(mascaras["perdida"].sum()), 20)
        self.assertEqual(int(mascaras["estable"].sum()), 0)
        self.assertAlmostEqual(stats["areas_km2"]["nueva"], 0.002, places=4)
        self.assertAlmostEqual(stats["areas_km2"]["perdida"], 0.002, places=4)
        self.assertAlmostEqual(stats["areas_km2"]["agua_antes"], 0.002, places=4)

    def test_capas_color_devuelve_reflectancia_y_omite_lo_invalido(self):
        item = SimpleNamespace(
            id="x",
            properties={
                "earthsearch:boa_offset_applied": True,
                "s2:product_type": "S2MSI2A",
            },
            assets={
                asset: SimpleNamespace(
                    extra_fields={"raster:bands": [{"scale": 0.0001, "offset": 0.0}]}
                )
                for asset in ("red", "green", "blue")
            },
        )
        dn = np.full((2, 2), 2000, dtype="float32")
        valida = np.array([[True, False], [True, True]])

        capas = s2.capas_color(
            {"red": dn, "green": dn * 10, "blue": dn * 100}, item, valida
        )

        self.assertIsNotNone(capas)
        self.assertAlmostEqual(float(capas["R"][0, 0]), 0.2, places=5)
        self.assertAlmostEqual(float(capas["G"][0, 0]), 2.0, places=5)
        self.assertAlmostEqual(float(capas["B"][0, 0]), 20.0, places=5)
        self.assertTrue(np.isnan(capas["R"][0, 1]))
        self.assertIsNone(s2.capas_color({"red": dn, "green": dn}, item, valida))

    def test_solapar_mascara_mezcla_solo_donde_hay_agua(self):
        rgb = np.full((2, 2, 3), 100, dtype=np.uint8)
        mascara = np.array([[True, False], [False, False]])

        salida = s2.solapar_mascara(rgb, mascara, (200, 0, 0), alfa=0.5)

        self.assertEqual(salida.shape, rgb.shape)
        self.assertEqual(salida.dtype, np.uint8)
        np.testing.assert_array_equal(salida[0, 1], rgb[0, 1])
        np.testing.assert_array_equal(salida[1, 1], rgb[1, 1])
        np.testing.assert_array_equal(
            salida[0, 0], np.array([150, 50, 50], dtype=np.uint8)
        )

    def test_comparar_excluye_pixeles_sin_dato_en_una_fecha(self):
        from rasterio.transform import from_origin

        ndwi_antes = np.zeros((4, 4), dtype="float32")
        ndwi_despues = np.zeros((4, 4), dtype="float32")
        ndwi_antes[0, :] = np.nan
        antes = np.ones((4, 4), dtype=bool)
        despues = np.ones((4, 4), dtype=bool)
        despues[1, :] = False
        transform = from_origin(0.0, 40.0, 10.0, 10.0)
        mascaras, stats = s2.comparar(ndwi_antes, ndwi_despues, antes, despues, transform)
        # Fila 0 sin dato en antes: no cuenta; fila 1 pierde agua (4 px) y
        # filas 2-3 quedan estables. Validos en ambas = 3 * 4 = 12 px.
        self.assertEqual(int(mascaras["perdida"].sum()), 4)
        self.assertEqual(stats["conteos_px"]["validos_ambos"], 12)


@unittest.skipIf(planear is None, "la API necesita las dependencias del venv de la app")
class RecetaS2(unittest.TestCase):
    def _base(self) -> dict:
        return {
            "producto": "s2_agua",
            "s2_nivel": "L2A",
            "s2_antes": ANTES,
            "s2_despues": DESPUES,
            "s2_antes_fecha": "2026-12-11T14:09:43+00:00",
            "s2_despues_fecha": "2026-12-13T13:59:45+00:00",
            "bbox": CAJA,
            "px": 1600,
            "s2_umbral": "auto",
            "s2_min_px": 100,
        }

    def test_s2_no_necesita_granulo_ni_descarga(self):
        with tempfile.TemporaryDirectory() as carpeta:
            plan = planear("nisar_render", self._base(), Path(carpeta))
        self.assertEqual([paso.script for paso in plan.pasos], ["prototipos/s2_agua.py"])
        args = plan.pasos[0].args
        self.assertEqual(args[args.index("--nivel") + 1], "L2A")
        self.assertEqual(args[args.index("--antes") + 1], ANTES)
        self.assertEqual(args[args.index("--despues") + 1], DESPUES)
        self.assertEqual(args[args.index("--umbral") + 1], "auto")
        self.assertEqual(args[args.index("--min-px") + 1], "100")

    def test_s2_l1c_y_umbral_manual_y_px_acotado(self):
        params = {**self._base(), "s2_nivel": "L1C", "s2_umbral": 0.15, "px": 9999}
        with tempfile.TemporaryDirectory() as carpeta:
            plan = planear("nisar_render", params, Path(carpeta))
        args = plan.pasos[0].args
        self.assertEqual(args[args.index("--nivel") + 1], "L1C")
        self.assertEqual(args[args.index("--umbral") + 1], "0.15")
        self.assertEqual(args[args.index("--px") + 1], "2400")

    def test_s2_rechaza_la_misma_fecha(self):
        params = {**self._base(), "s2_antes": DESPUES, "s2_despues": DESPUES}
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "misma"):
                planear("nisar_render", params, Path(carpeta))

    def test_s2_rechaza_el_orden_invertido(self):
        params = {
            **self._base(),
            "s2_antes_fecha": "2026-12-13T13:59:45+00:00",
            "s2_despues_fecha": "2026-12-11T14:09:43+00:00",
        }
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "mas vieja"):
                planear("nisar_render", params, Path(carpeta))

    def test_s2_exige_las_dos_fechas(self):
        params = {k: v for k, v in self._base().items() if k != "s2_antes"}
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "s2_antes"):
                planear("nisar_render", params, Path(carpeta))

    def test_s2_rechaza_umbral_fuera_de_rango(self):
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "entre -1 y 1"):
                planear("nisar_render", {**self._base(), "s2_umbral": 2.0}, Path(carpeta))

    def test_s2_rechaza_nivel_desconocido(self):
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "Nivel Sentinel-2"):
                planear("nisar_render", {**self._base(), "s2_nivel": "L3"}, Path(carpeta))

    def test_s2_instante_ordena_por_fecha_e_id(self):
        self.assertEqual(_s2_instante("S2C_21JVM_20261213_0_L2A"),
                         "20261213000000")
        self.assertEqual(
            _s2_instante("S2C_21JVM_20261213_0_L2A", "2026-12-13T13:59:45+00:00"),
            "20261213135945",
        )

    def test_s2_color_real_pasa_la_bandera(self):
        with tempfile.TemporaryDirectory() as carpeta:
            con = planear(
                "nisar_render", {**self._base(), "s2_color_real": True}, Path(carpeta)
            )
            sin = planear("nisar_render", self._base(), Path(carpeta))
        self.assertIn("--color-real", con.pasos[0].args)
        self.assertNotIn("--color-real", sin.pasos[0].args)


@unittest.skipIf(s2_agua_proto is None, "s2_agua necesita el venv del pipeline")
class ColorRealS2(unittest.TestCase):
    """Salidas del solape de la máscara sobre color real, sin red."""

    def _datos(self):
        from rasterio.transform import from_origin

        alto, ancho = 12, 16
        ndwi_antes = np.full((alto, ancho), -0.4, dtype="float32")
        ndwi_despues = np.full((alto, ancho), -0.4, dtype="float32")
        ndwi_antes[2:5, 2:6] = 0.5      # 12 px de agua antes
        ndwi_despues[2:5, 2:8] = 0.5    # 18 px después: 6 nuevos

        def color(valor):
            return {
                "R": np.full((alto, ancho), valor, dtype="float32"),
                "G": np.full((alto, ancho), valor * 0.8, dtype="float32"),
                "B": np.full((alto, ancho), valor * 0.5, dtype="float32"),
            }

        return {
            "antes": ndwi_antes,
            "despues": ndwi_despues,
            "transform": from_origin(0.0, 120.0, 10.0, 10.0),
            "crs": "EPSG:32721",
            "shape": (alto, ancho),
            "mpp": 10.0,
            "meta": {
                "fuente": "test",
                "nivel": "L2A",
                "coleccion_stac": "sentinel-2-l2a",
                "antes": {"id": "A", "ids": ["A"], "datetime": "", "fecha": "2026-09-16", "tiles": 1, "nube": 0.0},
                "despues": {"id": "B", "ids": ["B"], "datetime": "", "fecha": "2026-12-13", "tiles": 1, "nube": 0.0},
            },
            "color_antes": color(0.25),
            "color_despues": color(0.3),
        }

    def _args(self, salida: Path, color_real: bool):
        return SimpleNamespace(
            nivel="L2A",
            antes="A",
            despues="B",
            bbox="-57.7,-25.4,-57.6,-25.2",
            px=800,
            umbral="auto",
            min_px=1,
            out=str(salida),
            json=None,
            color_real=color_real,
        )

    def test_color_real_genera_png_solapados_y_metadatos(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            with patch.object(
                s2_agua_proto.s2, "leer_par", return_value=self._datos()
            ):
                manifiesto = s2_agua_proto.analizar(
                    self._args(tmp / "s2_agua.png", color_real=True)
                )
            for nombre in ("s2_agua_color_antes.png", "s2_agua_color_despues.png",
                           "s2_agua_color_cambio.png"):
                self.assertTrue((tmp / nombre).is_file(), nombre)
            color = manifiesto["color_real"]
            self.assertTrue(color["habilitado"])
            self.assertEqual(
                set(color["archivos"]), {"antes", "despues", "cambio"}
            )
            self.assertIn("estire", color)
            self.assertGreater(color["estire"][1], color["estire"][0])

    def test_sin_color_real_no_cambia_las_salidas(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            with patch.object(
                s2_agua_proto.s2, "leer_par", return_value=self._datos()
            ):
                manifiesto = s2_agua_proto.analizar(
                    self._args(tmp / "s2_agua.png", color_real=False)
                )
            self.assertEqual(list(tmp.glob("s2_agua_color_*.png")), [])
            self.assertNotIn("color_real", manifiesto)


@unittest.skipIf(TestClient is None, "la API necesita las dependencias del venv")
class ApiSentinel2(unittest.TestCase):
    FILA_A = {
        "id": "S2C_21JVM_20261213_0_L2A",
        "datetime": "2026-12-13T13:59:45+00:00",
        "fecha": "2026-12-13",
        "plataforma": "sentinel-2c",
        "nube": 1.0,
        "tile": "MGRS-21JVM",
        "pasada": "GS2C_20261213T134731",
        "footprint": [[-58.0, -26.3], [-56.9, -26.3], [-56.9, -25.3], [-58.0, -25.3], [-58.0, -26.3]],
    }
    FILA_B = {
        **FILA_A,
        "id": "S2C_21JVN_20261213_0_L2A",
        "tile": "MGRS-21JVN",
        "nube": 2.0,
    }

    def setUp(self) -> None:
        self.cliente = TestClient(app)

    def test_timeline_agrupa_tiles_y_devuelve_huellas(self):
        with patch.object(sentinel2.sentinel2_agua, "disponible", return_value=(True, "")), \
                patch.object(sentinel2.sentinel2_agua, "buscar",
                             return_value=[self.FILA_A, self.FILA_B]):
            respuesta = self.cliente.get(
                "/api/sentinel2/timeline",
                params={"bbox": CAJA, "start": "2026-11-01", "end": "2026-12-14",
                        "nivel": "L2A"},
            )
        self.assertEqual(respuesta.status_code, 200)
        cuerpo = respuesta.json()
        self.assertEqual(cuerpo["nivel"], "L2A")
        self.assertEqual(cuerpo["total"], 1)
        escena = cuerpo["escenas"][0]
        self.assertEqual(escena["ids"], [self.FILA_A["id"], self.FILA_B["id"]])
        self.assertEqual(len(escena["tiles"]), 2)
        self.assertEqual(len(escena["tiles"][0]["footprint"]), 5)
        self.assertEqual(escena["nube"], 2.0)

    def test_timeline_acepta_l1c(self):
        with patch.object(sentinel2.sentinel2_agua, "disponible", return_value=(True, "")), \
                patch.object(sentinel2.sentinel2_agua, "buscar", return_value=[]) as buscar:
            respuesta = self.cliente.get(
                "/api/sentinel2/timeline",
                params={"bbox": CAJA, "start": "2026-11-01", "end": "2026-12-14",
                        "nivel": "L1C"},
            )
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json()["nivel"], "L1C")
        self.assertEqual(buscar.call_args[0][3], "L1C")

    def test_timeline_acepta_ventanas_de_varios_anios(self):
        with patch.object(sentinel2.sentinel2_agua, "disponible", return_value=(True, "")), \
                patch.object(sentinel2.sentinel2_agua, "buscar", return_value=[]):
            respuesta = self.cliente.get(
                "/api/sentinel2/timeline",
                params={"bbox": CAJA, "start": "2019-01-01", "end": "2026-12-14",
                        "nivel": "L2A"},
            )
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json()["start"], "2019-01-01")

    def test_scene_devuelve_la_pasada_mas_cercana_a_la_fecha(self):
        fila_lejos = {
            **self.FILA_A,
            "id": "S2B_21JVM_20200104_0_L2A",
            "datetime": "2020-01-04T13:59:45+00:00",
            "fecha": "2020-01-04",
            "pasada": "p1",
        }
        fila_cerca = {
            **self.FILA_A,
            "id": "S2B_21JVM_20200108_0_L2A",
            "datetime": "2020-01-08T13:59:45+00:00",
            "fecha": "2020-01-08",
            "pasada": "p2",
        }
        with patch.object(sentinel2.sentinel2_agua, "disponible", return_value=(True, "")), \
                patch.object(sentinel2.sentinel2_agua, "buscar",
                             return_value=[fila_lejos, fila_cerca]):
            respuesta = self.cliente.get(
                "/api/sentinel2/scene",
                params={"bbox": CAJA, "date": "2020-01-09", "nivel": "L1C",
                        "radio_dias": 20},
            )
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json()["fecha"], "2020-01-08")

    def test_scene_404_si_no_hay_pasada_cerca(self):
        with patch.object(sentinel2.sentinel2_agua, "disponible", return_value=(True, "")), \
                patch.object(sentinel2.sentinel2_agua, "buscar", return_value=[]):
            respuesta = self.cliente.get(
                "/api/sentinel2/scene",
                params={"bbox": CAJA, "date": "2020-01-09"},
            )
        self.assertEqual(respuesta.status_code, 404)

    def test_timeline_valida_caja_y_nivel(self):
        respuesta = self.cliente.get(
            "/api/sentinel2/timeline", params={"bbox": "1,2,3", "nivel": "L2A"}
        )
        self.assertEqual(respuesta.status_code, 400)
        respuesta = self.cliente.get(
            "/api/sentinel2/timeline", params={"bbox": CAJA, "nivel": "L3"}
        )
        self.assertEqual(respuesta.status_code, 400)

    def test_timeline_sin_dependencia_lo_declara(self):
        with patch.object(sentinel2.sentinel2_agua, "disponible",
                          return_value=(False, "falta rasterio")):
            respuesta = self.cliente.get(
                "/api/sentinel2/timeline", params={"bbox": CAJA}
            )
        self.assertEqual(respuesta.status_code, 200)
        cuerpo = respuesta.json()
        self.assertFalse(cuerpo["disponible"])
        self.assertIn("rasterio", cuerpo["motivo"])

    def test_timeline_informa_error_sin_inventar_fechas(self):
        with patch.object(sentinel2.sentinel2_agua, "disponible", return_value=(True, "")), \
                patch.object(sentinel2.sentinel2_agua, "buscar",
                             side_effect=RuntimeError("STAC caido")):
            respuesta = self.cliente.get(
                "/api/sentinel2/timeline", params={"bbox": CAJA}
            )
        self.assertEqual(respuesta.status_code, 200)
        cuerpo = respuesta.json()
        self.assertEqual(cuerpo["total"], 0)
        self.assertIn("STAC caido", cuerpo["motivo"])


if __name__ == "__main__":
    unittest.main()
