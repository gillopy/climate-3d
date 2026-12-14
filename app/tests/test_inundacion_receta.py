"""Producto de inundación: plan de la receta y fechas de Sentinel-1 RTC.

Sin red: el plan se fija con granulos falsos y la API con el catálogo mockeado.
La descarga real de Sentinel-1 y el cálculo se comprueban a mano.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_inundacion_receta -q
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    from fastapi.testclient import TestClient

    from app.api import sentinel1
    from app.api.main import app
    from app.api.recipes import planear
    import rutas
except ImportError:  # pragma: no cover - faltan dependencias del venv de la app
    TestClient = None
    sentinel1 = None
    app = None
    rutas = None
    planear = None

GRANULO = "NISAR_L2_PR_GCOV_038_010_D_101_2005_DHDH_A_20261211T215742_20261211T215817_P05036_N_F_J_001"
ANTES = "NISAR_L2_PR_GCOV_035_010_D_101_2005_DHDH_A_20261105T215741_20261105T215815_P05036_N_F_J_001"
URL = "https://nisar.asf.earthdatacloud.nasa.gov/NISAR/NISAR_L2_GCOV_V1/{}/{}.h5"
S1_ANTES = "S1C_IW_GRDH_1SDV_20261118T092001_20261118T092026_010389_014C2C_rtc"
S1_DESPUES = "S1C_IW_GRDH_1SDV_20261212T092000_20261212T092025_010739_0157E5_rtc"
CAJA = "-57.739334,-25.427772,-57.575912,-25.233827"


def _base() -> dict:
    return {
        "producto": "inundacion",
        "granulo": GRANULO,
        "url": URL.format(GRANULO, GRANULO),
        "coleccion": "NISAR_L2_GCOV_V1",
        "antes_granulo": ANTES,
        "antes_url": URL.format(ANTES, ANTES),
        "antes_coleccion": "NISAR_L2_GCOV_V1",
        "bbox": CAJA,
        "px": 1600,
        "subida": 4.6,
        "umbral": 2.5,
        "edificios": True,
    }


@unittest.skipIf(planear is None, "la API necesita las dependencias del venv de la app")
class RecetaInundacion(unittest.TestCase):
    def _plan(self, params: dict, carpeta: str):
        with patch.object(rutas, "raiz_nisar", return_value=Path(carpeta)):
            return planear("nisar_render", params, Path(carpeta))

    def test_nisar_descarga_las_dos_fechas_y_corre_el_producto(self):
        with tempfile.TemporaryDirectory() as carpeta:
            plan = self._plan(_base(), carpeta)
        self.assertEqual(
            [paso.script for paso in plan.pasos],
            ["descargar/nisar.py", "descargar/nisar.py", "prototipos/nisar_inundacion.py"],
        )
        args = plan.pasos[-1].args
        self.assertIn("--fuente", args)
        self.assertIn("nisar", args)
        self.assertIn("--antes", args)
        self.assertIn("--despues", args)
        self.assertIn("--edificios", args)
        self.assertGreaterEqual(plan.pasos[-1].expected, 10)

    def test_nisar_no_rebaja_la_anterior_que_esta_en_disco(self):
        with tempfile.TemporaryDirectory() as carpeta:
            (Path(carpeta) / "NISAR_L2_GCOV_V1").mkdir()
            (Path(carpeta) / "NISAR_L2_GCOV_V1" / f"{ANTES}.h5").write_bytes(b"x" * 10)
            (Path(carpeta) / "NISAR_L2_GCOV_V1" / f"{GRANULO}.h5").write_bytes(b"x" * 10)
            plan = self._plan(_base(), carpeta)
        self.assertEqual([paso.script for paso in plan.pasos],
                         ["prototipos/nisar_inundacion.py"])

    def test_nisar_rechaza_la_misma_escena(self):
        params = _base()
        params["antes_granulo"] = GRANULO
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "mas vieja"):
                self._plan(params, carpeta)

    def test_sentinel1_no_pide_granulo_ni_descarga(self):
        params = {
            "producto": "inundacion",
            "fuente": "sentinel1",
            "s1_antes": S1_ANTES,
            "s1_despues": S1_DESPUES,
            "bbox": CAJA,
            "px": 1600,
            "subida": 5.0,
            "edificios": False,
        }
        with tempfile.TemporaryDirectory() as carpeta:
            plan = planear("nisar_render", params, Path(carpeta))
        self.assertEqual([paso.script for paso in plan.pasos],
                         ["prototipos/nisar_inundacion.py"])
        args = plan.pasos[0].args
        self.assertEqual(args[args.index("--fuente") + 1], "sentinel1")
        self.assertEqual(args[args.index("--antes-id") + 1], S1_ANTES)
        self.assertEqual(args[args.index("--despues-id") + 1], S1_DESPUES)
        self.assertEqual(args[args.index("--edificios") + 1], "no")

    def test_sentinel1_exige_las_dos_fechas(self):
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "s1_antes"):
                planear("nisar_render", {"producto": "inundacion", "fuente": "sentinel1",
                                         "s1_despues": S1_DESPUES, "bbox": CAJA},
                        Path(carpeta))

    def test_sentinel1_rechaza_la_misma_fecha(self):
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "misma"):
                planear("nisar_render", {"producto": "inundacion", "fuente": "sentinel1",
                                         "s1_antes": S1_DESPUES, "s1_despues": S1_DESPUES,
                                         "bbox": CAJA}, Path(carpeta))

    def test_sentinel1_rechaza_el_orden_invertido(self):
        with tempfile.TemporaryDirectory() as carpeta:
            with self.assertRaisesRegex(ValueError, "mas vieja"):
                planear("nisar_render", {"producto": "inundacion", "fuente": "sentinel1",
                                         "s1_antes": S1_DESPUES, "s1_despues": S1_ANTES,
                                         "bbox": CAJA}, Path(carpeta))

    def test_sin_dem_se_pasa_al_script(self):
        with tempfile.TemporaryDirectory() as carpeta:
            plan = self._plan({**_base(), "sin_dem": True}, carpeta)
        self.assertIn("--sin-dem", plan.pasos[-1].args)

    def test_px_se_acota_al_tope_del_producto(self):
        with tempfile.TemporaryDirectory() as carpeta:
            plan = self._plan({**_base(), "px": 4096}, carpeta)
        args = plan.pasos[-1].args
        self.assertEqual(args[args.index("--px") + 1], "2400")


@unittest.skipIf(TestClient is None, "la API necesita las dependencias del venv de la app")
class ApiSentinel1(unittest.TestCase):
    FILA = {
        "id": S1_DESPUES,
        "datetime": "2026-12-12T09:20:13Z",
        "fecha": "2026-12-12",
        "plataforma": "sentinel-1c",
        "orbita": "descending",
        "direccion": ["VV", "VH"],
        "angulo_incidencia": 38.4,
    }

    def setUp(self) -> None:
        self.cliente = TestClient(app)

    def test_timeline_lista_las_fechas_del_catalogo(self):
        with patch.object(sentinel1.sentinel1_rtc, "disponible", return_value=(True, "")), \
                patch.object(sentinel1.sentinel1_rtc, "buscar",
                             return_value=[self.FILA]):
            respuesta = self.cliente.get(
                "/api/sentinel1/timeline",
                params={"bbox": CAJA, "start": "2026-11-01", "end": "2026-12-14"},
            )
        self.assertEqual(respuesta.status_code, 200)
        cuerpo = respuesta.json()
        self.assertTrue(cuerpo["disponible"])
        self.assertEqual(cuerpo["total"], 1)
        self.assertEqual(cuerpo["escenas"][0]["id"], S1_DESPUES)
        self.assertEqual(cuerpo["escenas"][0]["fecha"], "2026-12-12")

    def test_timeline_devuelve_la_huella_de_cada_escena(self):
        fila = {
            **self.FILA,
            "footprint": [[-58.1, -25.8], [-57.5, -25.8], [-57.5, -25.2], [-58.1, -25.2], [-58.1, -25.8]],
        }
        with patch.object(sentinel1.sentinel1_rtc, "disponible", return_value=(True, "")), \
                patch.object(sentinel1.sentinel1_rtc, "buscar", return_value=[fila]):
            respuesta = self.cliente.get(
                "/api/sentinel1/timeline",
                params={"bbox": CAJA, "start": "2026-11-01", "end": "2026-12-14"},
            )
        self.assertEqual(respuesta.status_code, 200)
        huella = respuesta.json()["escenas"][0]["footprint"]
        self.assertEqual(len(huella), 5)
        self.assertEqual(huella[0], [-58.1, -25.8])

    def test_huella_elige_el_poligono_mas_grande_del_multipoligono(self):
        geometria = {
            "type": "MultiPolygon",
            "coordinates": [
                [[[-58.0, -26.0], [-57.9, -26.0], [-57.9, -25.9], [-58.0, -26.0]]],
                [[[-58.0, -27.0], [-56.0, -27.0], [-56.0, -25.0], [-58.0, -25.0], [-58.0, -27.0]]],
            ],
        }
        anillo = sentinel1.sentinel1_rtc._anillo_exterior(geometria)
        self.assertEqual(len(anillo), 5)
        self.assertEqual(anillo[0], [-58.0, -27.0])

    def test_agrupar_junta_los_cortes_de_una_misma_pasada(self):
        fila_a = {
            **self.FILA,
            "id": "S1C_IW_GRDH_1SDV_20261207T091135_20261207T091200_010666_015558_rtc",
            "datetime": "2026-12-07T09:11:48+00:00",
            "fecha": "2026-12-07",
            "pasada": "sentinel-1c:87384",
            "slice_number": 5,
            "slice_total": 16,
            "footprint": [[-58.0, -25.7], [-55.2, -25.7], [-55.2, -23.6], [-58.0, -23.6], [-58.0, -25.7]],
            "direccion": ["VV"],
        }
        fila_b = {
            **fila_a,
            "id": "S1C_IW_GRDH_1SDV_20261207T091200_20261207T091225_010666_015558_rtc",
            "datetime": "2026-12-07T09:12:13+00:00",
            "slice_number": 6,
            "footprint": [[-58.4, -27.2], [-55.6, -27.2], [-55.6, -25.1], [-58.4, -25.1], [-58.4, -27.2]],
            "direccion": ["VV", "VH"],
        }
        escenas = sentinel1.sentinel1_rtc.agrupar([fila_b, fila_a])
        self.assertEqual(len(escenas), 1)
        escena = escenas[0]
        self.assertEqual(escena["id"], fila_a["id"])
        self.assertEqual(escena["ids"], [fila_a["id"], fila_b["id"]])
        self.assertEqual([s["slice_number"] for s in escena["slices"]], [5, 6])
        self.assertEqual(len(escena["slices"][0]["footprint"]), 5)
        self.assertEqual(escena["direccion"], ["VV", "VH"])

    def test_agrupar_separa_dos_pasadas_del_mismo_dia(self):
        fila_a = {**self.FILA, "id": "A", "pasada": "p1", "datetime": "2026-12-07T09:00:00+00:00"}
        fila_b = {**self.FILA, "id": "B", "pasada": "p2", "datetime": "2026-12-07T21:00:00+00:00"}
        escenas = sentinel1.sentinel1_rtc.agrupar([fila_b, fila_a])
        self.assertEqual([e["id"] for e in escenas], ["A", "B"])

    def test_combinar_promedia_solapes_y_rellena_huecos(self):
        import numpy as np

        a = np.array([[1.0, np.nan], [2.0, np.nan]], dtype="float32")
        b = np.array([[np.nan, 3.0], [4.0, np.nan]], dtype="float32")
        salida = sentinel1.sentinel1_rtc._combinar([a, b])
        self.assertAlmostEqual(float(salida[0, 0]), 1.0, places=5)
        self.assertAlmostEqual(float(salida[1, 0]), 3.0, places=5)
        self.assertAlmostEqual(float(salida[0, 1]), 3.0, places=5)
        self.assertTrue(np.isnan(salida[1, 1]))

    def test_timeline_valida_la_caja(self):
        respuesta = self.cliente.get(
            "/api/sentinel1/timeline", params={"bbox": "1,2,3"}
        )
        self.assertEqual(respuesta.status_code, 400)
        respuesta = self.cliente.get(
            "/api/sentinel1/timeline", params={"bbox": "10,10,20,20"}
        )
        self.assertEqual(respuesta.status_code, 400)

    def test_timeline_sin_dependencia_lo_declara(self):
        with patch.object(sentinel1.sentinel1_rtc, "disponible",
                          return_value=(False, "falta planetary-computer")):
            respuesta = self.cliente.get(
                "/api/sentinel1/timeline", params={"bbox": CAJA}
            )
        self.assertEqual(respuesta.status_code, 200)
        cuerpo = respuesta.json()
        self.assertFalse(cuerpo["disponible"])
        self.assertIn("planetary", cuerpo["motivo"])
        self.assertEqual(cuerpo["escenas"], [])

    def test_timeline_informa_el_error_sin_inventar_fechas(self):
        with patch.object(sentinel1.sentinel1_rtc, "disponible", return_value=(True, "")), \
                patch.object(sentinel1.sentinel1_rtc, "buscar",
                             side_effect=RuntimeError("STAC caido")):
            respuesta = self.cliente.get(
                "/api/sentinel1/timeline", params={"bbox": CAJA}
            )
        self.assertEqual(respuesta.status_code, 200)
        cuerpo = respuesta.json()
        self.assertEqual(cuerpo["total"], 0)
        self.assertIn("STAC caido", cuerpo["motivo"])

    def test_scene_404_cuando_no_hay_fecha(self):
        with patch.object(sentinel1.sentinel1_rtc, "disponible", return_value=(True, "")), \
                patch.object(sentinel1.sentinel1_rtc, "buscar", return_value=[]):
            respuesta = self.cliente.get(
                "/api/sentinel1/scene",
                params={"bbox": CAJA, "date": "2026-12-12"},
            )
        self.assertEqual(respuesta.status_code, 404)

    def test_scene_503_si_falta_la_dependencia(self):
        with patch.object(sentinel1.sentinel1_rtc, "disponible",
                          return_value=(False, "falta planetary-computer")):
            respuesta = self.cliente.get(
                "/api/sentinel1/scene",
                params={"bbox": CAJA, "date": "2026-12-12"},
            )
        self.assertEqual(respuesta.status_code, 503)


if __name__ == "__main__":
    unittest.main()
