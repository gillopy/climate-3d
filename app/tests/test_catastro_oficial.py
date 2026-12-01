"""Contrato de la consulta oficial del SNC (titulares y expedientes).

La red se simula: se fija la normalización, la caché en disco, el refresco y la
degradación cuando el SNC no responde. No se toca el servicio real.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_catastro_oficial -q
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[2]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

try:
    import requests
    from fastapi.testclient import TestClient

    from app.api import catastro_oficial
    from app.api.main import app
except ImportError:  # pragma: no cover - faltan dependencias del venv de la app
    TestClient = None
    catastro_oficial = None
    app = None
    requests = None


RURAL = {
    "departamento": "BOQUERON",
    "distrito": "MCAL.ESTIGARRIBIA",
    "padron": 8440,
    "finca": 0,
    "fechaInscripcion": 1759719600000,
    "situacion": "A",
    "hectareas": 4005,
    "metrosCuadrados": 1200.0,
    "valorOficial": 673909501,
    "propietariosList": [
        {"propNombre": "TITULAR UNO", "propNroDocumento": "123456"},
        {"propNombre": "TITULAR DOS", "propNroDocumento": "0"},
    ],
    "expeList": [
        {
            "anho": 2010,
            "numeroExpediente": "163516",
            "claseContrato": "COMPRA/VENTA",
            "numeroCertificado": "88728",
            "fechaIngreso": 1288753200000,
            "fechaEgreso": None,
            "situacion": None,
        }
    ],
    "numeroMatricula": "0",
}

URBANA = {
    "departamento": "CAPITAL",
    "distrito": "STA. MARIA DE LA ASUNCION",
    "zona": 13,
    "manzana": 1298,
    "lote": 4,
    "finca": 13862,
    "numeroMatricula": "U-A04-1686",
    "situacionCuentaCorriente": "A",
    "superficieM2": 300.0,
    "valorFiscal": 1200000.0,
    "propietariosList": None,
    "expeList": None,
}

EXPEDIENTE = {
    "numeroExpediente": "163516",
    "anho": 2010,
    "claseContrato": "COMPRA/VENTA",
    "numeroCertificado": "88728",
    "fechaIngreso": 1288753200000,
    "fechaEgreso": 1291310209000,
    "situacion": "A",
    "recurrente": "RASMUSSEN , CANUTO",
    "departamento": "BOQUERON",
    "distrito": "MCAL.ESTIGARRIBIA",
    "cuentaCorrientePadron": "1",
}

MOVIMIENTOS = [
    {
        "fechaString": "03-11-2010",
        "hora": "09:28:18",
        "dependenciaProceso": "MESA DE ENTRADA",
        "actividad": "EN PROCESO",
        "observaciones": "INGRESO ",
        "observacion": None,
        "faltantes": None,
        "motivo_movimiento": "INGRESO ",
    }
]


def _falso_pedir(ruta: str, _filtros: dict) -> object:
    if ruta.endswith("cuenta-rural"):
        return dict(RURAL)
    if ruta.endswith("cuenta-corriente"):
        return dict(URBANA)
    if ruta.endswith("movimiento-expediente"):
        return list(MOVIMIENTOS)
    if ruta.endswith("expediente"):
        return dict(EXPEDIENTE)
    raise AssertionError(f"ruta inesperada: {ruta}")


@unittest.skipIf(TestClient is None, "la API necesita las dependencias del venv de la app")
class CatastroOficial(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.media = self.base / "media"
        self.parches = [patch.object(catastro_oficial, "raiz_media", return_value=self.media)]
        for parche in self.parches:
            parche.start()
        self.cliente = TestClient(app)

    def tearDown(self) -> None:
        for parche in self.parches:
            parche.stop()
        self._tmp.cleanup()

    def _con_red(self, efecto=_falso_pedir):
        return patch.object(catastro_oficial, "_pedir", side_effect=efecto)

    # --- cuenta rural ----------------------------------------------------
    def test_rural_devuelve_titular_y_expedientes(self):
        with self._con_red() as pedir:
            respuesta = self.cliente.get(
                "/api/catastro/cuenta", params={"dpto": "q", "dist": 1, "padron": 8440}
            )
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.json()
        self.assertTrue(datos["disponible"])
        self.assertEqual(datos["tipo"], "rural")
        self.assertEqual(datos["padron"], "8440")
        self.assertEqual(datos["hectareas"], 4005.0)
        self.assertIsNone(datos["finca"])
        self.assertIsNone(datos["matricula"])
        self.assertEqual(len(datos["titulares"]), 2)
        self.assertEqual(datos["titulares"][0]["nombre"], "TITULAR UNO")
        # El documento "0" no se publica como si fuera un número.
        self.assertEqual(datos["titulares"][1]["documento"], "")
        self.assertEqual(datos["expedientes"][0]["numero"], "163516")
        self.assertEqual(datos["expedientes"][0]["anho"], 2010)
        self.assertEqual(datos["expedientes"][0]["fecha_ingreso"], "2010-11-03")
        self.assertIn("SNC", datos["fuente"])
        self.assertEqual(pedir.call_count, 1)

    def test_cuenta_inactiva_avisa_por_que_no_hay_titular(self):
        inactiva = dict(RURAL, situacion="I", propietariosList=None, hectareas=0)
        with self._con_red(lambda ruta, filtros: dict(inactiva)):
            datos = self.cliente.get(
                "/api/catastro/cuenta", params={"dpto": "Q", "dist": 1, "padron": 1}
            ).json()
        self.assertEqual(datos["titulares"], [])
        self.assertEqual(datos["situacion"], "I")
        self.assertIn("no publica titulares", datos["aviso"])

    # --- cuenta urbana ---------------------------------------------------
    def test_urbana_devuelve_cuenta_pero_avisa_que_no_hay_titulares(self):
        with self._con_red():
            respuesta = self.cliente.get(
                "/api/catastro/cuenta",
                params={"dpto": "A", "dist": 4, "zona": 13, "mz": 1298, "lote": 4},
            )
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.json()
        self.assertEqual(datos["tipo"], "urbana")
        self.assertEqual(datos["finca"], "13862")
        self.assertEqual(datos["matricula"], "U-A04-1686")
        self.assertEqual(datos["titulares"], [])
        self.assertIn("no publica titulares", datos["aviso"])

    # --- caché -----------------------------------------------------------
    def test_segunda_consulta_usa_cache_y_no_repite_la_red(self):
        params = {"dpto": "Q", "dist": 1, "padron": 8440}
        with self._con_red() as pedir:
            self.cliente.get("/api/catastro/cuenta", params=params)
            segunda = self.cliente.get("/api/catastro/cuenta", params=params)
        self.assertEqual(pedir.call_count, 1)
        self.assertEqual(segunda.json()["cache"], "hit")
        self.assertTrue(catastro_oficial.ruta_cache().is_file())

    def test_refrescar_ignora_la_cache(self):
        params = {"dpto": "Q", "dist": 1, "padron": 8440, "refrescar": True}
        with self._con_red() as pedir:
            self.cliente.get("/api/catastro/cuenta", params=params)
            self.cliente.get("/api/catastro/cuenta", params=params)
        self.assertEqual(pedir.call_count, 2)

    # --- expediente ------------------------------------------------------
    def test_expediente_incluye_detalle_y_movimientos(self):
        with self._con_red() as pedir:
            respuesta = self.cliente.get(
                "/api/catastro/expediente", params={"numero": "163516", "anho": 2010}
            )
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.json()
        self.assertEqual(datos["recurrente"], "RASMUSSEN , CANUTO")
        self.assertEqual(datos["certificado"], "88728")
        self.assertEqual(datos["fecha_ingreso"], "2010-11-03")
        self.assertEqual(datos["fecha_egreso"], "2010-12-02")
        self.assertEqual(len(datos["movimientos"]), 1)
        self.assertEqual(datos["movimientos"][0]["dependencia"], "MESA DE ENTRADA")
        self.assertEqual(pedir.call_count, 2)

    def test_expediente_sin_movimientos_no_tira_el_detalle(self):
        def solo_detalle(ruta, filtros):
            if ruta.endswith("movimiento-expediente"):
                raise requests.ConnectionError("cortado")
            return dict(EXPEDIENTE)

        with self._con_red(solo_detalle):
            datos = self.cliente.get(
                "/api/catastro/expediente", params={"numero": "163516", "anho": 2010}
            ).json()
        self.assertTrue(datos["disponible"])
        self.assertEqual(datos["movimientos"], [])
        self.assertIn("no sus movimientos", datos["aviso"])

    # --- sin red ---------------------------------------------------------
    def test_sin_red_responde_200_y_explica(self):
        def caida(_ruta, _filtros):
            raise requests.ConnectionError("sin ruta al host")

        with self._con_red(caida):
            respuesta = self.cliente.get(
                "/api/catastro/cuenta", params={"dpto": "Q", "dist": 1, "padron": 8440}
            )
        self.assertEqual(respuesta.status_code, 200)
        datos = respuesta.json()
        self.assertFalse(datos["disponible"])
        self.assertIn("No se pudo consultar el SNC", datos["error"])
        self.assertEqual(datos["titulares"], [])

    # --- validación ------------------------------------------------------
    def test_sin_padron_ni_manzana_es_400(self):
        respuesta = self.cliente.get(
            "/api/catastro/cuenta", params={"dpto": "Q", "dist": 1}
        )
        self.assertEqual(respuesta.status_code, 400)

    def test_departamento_invalido_es_422(self):
        respuesta = self.cliente.get(
            "/api/catastro/cuenta",
            params={"dpto": "QQ", "dist": 1, "padron": 8440},
        )
        self.assertEqual(respuesta.status_code, 422)


if __name__ == "__main__":
    unittest.main()
