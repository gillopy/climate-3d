"""NISAR: unir dos frames en el borde de la caja, fechas antiguas y vecinos.

Los HDF5 son sinteticos (dos frames contiguos con grilla UTM comun) para no
bajar 1.9 GB por escena. La consulta a ASF se mockea; el recorte real de dos
frames contiguos se prueba con los fixtures.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_mosaico -q
"""
from __future__ import annotations

import json
import os
import subprocess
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

    from app.api import nisar
    from app.api import recipes
    from app.api.main import app
    from app.api.recipes import planear, python_repo
    import rutas
except ImportError:  # pragma: no cover - faltan dependencias del venv de la app
    TestClient = None
    nisar = None
    recipes = None
    app = None
    planear = None
    python_repo = None
    rutas = None

GRANULO = (
    "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
    "20261029T214921_20261029T214955_P05036_N_F_J_001"
)
ANTES = (
    "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
    "20261017T214920_20261017T214955_P05023_N_F_J_001"
)
VECINO = GRANULO.replace("_101_", "_100_")
VECINO_ANTES = ANTES.replace("_101_", "_100_")
COLECCION = "NISAR_L2_GCOV_V1"
CAJA = "-55.6,-24.5,-55.2,-23.9"

FIXTURE = r'''
from __future__ import annotations

import sys
from pathlib import Path

import h5py
import numpy as np
from pyproj import Transformer

carpeta = Path(sys.argv[1])
epsg = 32721
tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
inv = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
cx, cy = tr.transform(-58.4, -23.4)
paso = 20.0
nrows, ncols = 500, 300
x = cx + (np.arange(ncols) - ncols / 2) * paso
y = cy + (nrows / 2 - np.arange(nrows)) * paso

# A (norte, frame 100) y B (sur, frame 101) comparten la grilla de 20 m y se
# solapan en las filas 150..349. Valores distintos para verificar la union.
for nombre, frame, r0, r1, valor in (
    ("A", 100, 0, 350, 0.2),
    ("B", 101, 150, 500, 0.5),
):
    alto = r1 - r0
    hv = np.full((alto, ncols), valor, dtype="float32")
    hh = np.full((alto, ncols), 0.1, dtype="float32")
    ruta = carpeta / (
        f"NISAR_L2_PR_GCOV_033_082_D_{frame}_2005_DHDH_A_"
        "20261017T214847_20261017T214921_P05023_N_F_J_001.h5"
    )
    with h5py.File(ruta, "w") as f:
        g = f.create_group("/science/LSAR/GCOV/grids/frequencyA")
        g.create_dataset("HHHH", data=hh, compression="gzip")
        g.create_dataset("HVHV", data=hv, compression="gzip")
        g.create_dataset("xCoordinates", data=x)
        g.create_dataset("yCoordinates", data=y[r0:r1])
        g.create_dataset("mask", data=np.ones(hv.shape, dtype="uint8"))
        g.create_dataset(
            "numberOfLooks", data=np.full(hv.shape, 4.0, dtype="float32")
        )
        g.create_dataset(
            "inputDataExceptionMask", data=np.zeros(hv.shape, dtype="uint32")
        )
        g.create_dataset("xCoordinateSpacing", data=paso)
        g.create_dataset("yCoordinateSpacing", data=paso)
        proj = g.create_dataset("projection", data=np.int32(epsg))
        proj.attrs["epsg_code"] = np.int32(epsg)
        proj.attrs["grid_mapping_name"] = "universal_transverse_mercator"
        dt = h5py.special_dtype(vlen=str)
        pols = g.create_dataset("listOfPolarizations", (2,), dtype=dt)
        pols[:] = ["HH", "HV"]
    print("H5", nombre, ruta)

# Caja que cruza el borde: el norte solo esta en A y el sur solo en B.
x0, x1 = cx - 1500, cx + 1500
y0, y1 = cy - 3000, cy + 3000
lon0, lat0 = inv.transform(x0, y0)
lon1, lat1 = inv.transform(x1, y1)
print("BBOX", f"{lon0:.6f},{lat0:.6f},{lon1:.6f},{lat1:.6f}")
print("CENTRO", cx, cy)
'''

VERIFICAR = r'''
import sys
import numpy as np

sys.path.insert(0, sys.argv[1])
from comun import nisar as kit

a, b = sys.argv[2], sys.argv[3]
bbox, cx, cy = sys.argv[4], float(sys.argv[5]), float(sys.argv[6])

with kit.abrir([a, b]) as mosaico:
    assert isinstance(mosaico, kit.Mosaico), type(mosaico).__name__
    assert len(mosaico.escenas_ids) == 2
    rec = mosaico.recortar("HV", bbox, 800)
    datos, xs, ys = kit.orientar(rec)
    assert datos.shape == (len(ys), len(xs)), datos.shape
    assert np.isfinite(datos).all(), "la union de dos frames dejo huecos"
    col = int(np.argmin(np.abs(xs - cx)))
    norte = int(np.argmin(np.abs(ys - (cy + 2500.0))))
    sur = int(np.argmin(np.abs(ys - (cy - 2500.0))))
    medio = int(np.argmin(np.abs(ys - cy)))
    assert abs(float(datos[norte, col]) - 0.2) < 1e-4, datos[norte, col]
    assert abs(float(datos[sur, col]) - 0.5) < 1e-4, datos[sur, col]
    assert abs(float(datos[medio, col]) - 0.35) < 1e-4, datos[medio, col]
    assert abs(float(rec.looks_mediana) - 4.0) < 1e-3, rec.looks_mediana
    assert bool(rec.validez.all())

with kit.abrir([a]) as sola:
    assert isinstance(sola, kit.Escena), type(sola).__name__
    print("OK")
'''


@unittest.skipIf(
    python_repo is None or not python_repo().is_file(),
    "hace falta el Python del repo para el render",
)
class MosaicoNisar(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("PYTHONUTF8", "1")
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        fixture = cls.tmp / "fixture_mosaico.py"
        fixture.write_text(FIXTURE, encoding="utf-8")
        creado = subprocess.run(
            [str(python_repo()), str(fixture), str(cls.tmp)],
            capture_output=True,
            text=True,
            cwd=str(RAIZ),
        )
        if creado.returncode != 0:
            raise RuntimeError(creado.stderr + creado.stdout)
        cls.rutas: dict[str, Path] = {}
        for linea in creado.stdout.splitlines():
            if linea.startswith("H5 "):
                _, nombre, ruta = linea.split(" ", 2)
                cls.rutas[nombre] = Path(ruta)
            elif linea.startswith("BBOX "):
                cls.bbox = linea.split(" ", 1)[1].strip()
            elif linea.startswith("CENTRO "):
                _, cx, cy = linea.split()
                cls.cx, cls.cy = float(cx), float(cy)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_mosaico_une_dos_frames_y_promedia_el_solape(self):
        corrida = subprocess.run(
            [
                str(python_repo()),
                "-c",
                VERIFICAR,
                str(RAIZ),
                str(self.rutas["A"]),
                str(self.rutas["B"]),
                self.bbox,
                str(self.cx),
                str(self.cy),
            ],
            capture_output=True,
            text=True,
            cwd=str(RAIZ),
        )
        self.assertEqual(corrida.returncode, 0, corrida.stderr + corrida.stdout)
        self.assertIn("OK", corrida.stdout)

    def test_recorte_y_agua_aceptan_h5_extra(self):
        salida = self.tmp / "recorte.png"
        corrida = subprocess.run(
            [
                str(python_repo()),
                "prototipos/poster_nisar.py",
                "--h5",
                str(self.rutas["A"]),
                "--h5-extra",
                str(self.rutas["B"]),
                "--bbox",
                self.bbox,
                "--px",
                "800",
                "--modo",
                "gris",
                "--out",
                str(salida),
            ],
            capture_output=True,
            text=True,
            cwd=str(RAIZ),
        )
        self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
        self.assertTrue(salida.is_file())
        meta = json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(len(meta["escenas"]), 2)
        self.assertIn("mosaico de 2 escenas", corrida.stdout)

        agua = self.tmp / "agua.png"
        corrida = subprocess.run(
            [
                str(python_repo()),
                "prototipos/nisar_agua.py",
                "--h5",
                str(self.rutas["A"]),
                "--h5-extra",
                str(self.rutas["B"]),
                "--bbox",
                self.bbox,
                "--px",
                "800",
                "--out",
                str(agua),
            ],
            capture_output=True,
            text=True,
            cwd=str(RAIZ),
        )
        self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
        self.assertTrue(agua.is_file())
        self.assertIn("mosaico de 2 escenas", corrida.stdout)

        cambio = self.tmp / "cambio.png"
        corrida = subprocess.run(
            [
                str(python_repo()),
                "prototipos/nisar_cambio.py",
                "--antes",
                str(self.rutas["A"]),
                "--antes-extra",
                str(self.rutas["B"]),
                "--despues",
                str(self.rutas["A"]),
                "--despues-extra",
                str(self.rutas["B"]),
                "--bbox",
                self.bbox,
                "--px",
                "800",
                "--modo",
                "mascara",
                "--umbral",
                "3",
                "--hv-min",
                "-30",
                "--out",
                str(cambio),
            ],
            capture_output=True,
            text=True,
            cwd=str(RAIZ),
        )
        self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
        self.assertTrue(cambio.is_file())
        meta_cambio = json.loads(
            cambio.with_suffix(".json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(meta_cambio["escenas_antes"]), 2)
        self.assertEqual(len(meta_cambio["escenas_despues"]), 2)

        fuera = subprocess.run(
            [
                str(python_repo()),
                "prototipos/poster_nisar.py",
                "--h5",
                str(self.rutas["A"]),
                "--h5-extra",
                str(self.rutas["B"]),
                "--bbox",
                "-10,-10,-9,-9",
                "--out",
                str(self.tmp / "fuera.png"),
            ],
            capture_output=True,
            text=True,
            cwd=str(RAIZ),
        )
        self.assertNotEqual(fuera.returncode, 0)
        self.assertIn("no intersecta", fuera.stderr + fuera.stdout)


@unittest.skipIf(TestClient is None, "la API necesita las dependencias del venv de la app")
class RecetaMosaico(unittest.TestCase):
    def test_rvi_con_unir_vecinos_descarga_y_pasa_h5_extra(self):
        vecino = {
            "id": VECINO,
            "url": f"https://example.test/NISAR/{COLECCION}/{VECINO}/{VECINO}.h5",
            "coleccion": COLECCION,
        }
        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(rutas, "raiz_nisar", return_value=Path(carpeta)),
                patch.object(
                    nisar, "vecinos_granulo", return_value=[vecino]
                ) as buscar,
            ):
                plan = planear(
                    "nisar_render",
                    {
                        "producto": "rvi",
                        "nivel": "GCOV",
                        "granulo": GRANULO,
                        "url": f"https://example.test/{GRANULO}.h5",
                        "coleccion": COLECCION,
                        "bbox": CAJA,
                        "px": 1200,
                        "unir_vecinos": True,
                    },
                    Path(carpeta) / "trabajo",
                )
        buscar.assert_called_once()
        self.assertEqual(
            [paso.script for paso in plan.pasos],
            ["descargar/nisar.py", "descargar/nisar.py", "prototipos/nisar_rvi.py"],
        )
        self.assertEqual(plan.pasos[1].args[plan.pasos[1].args.index("--granulo") + 1], VECINO)
        render = plan.pasos[-1].args
        self.assertIn("--h5-extra", render)
        extra = render[render.index("--h5-extra") + 1]
        self.assertEqual(Path(extra).name, f"{VECINO}.h5")

    def test_sin_unir_vecinos_no_consulta_ni_agrega_extra(self):
        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(rutas, "raiz_nisar", return_value=Path(carpeta)),
                patch.object(nisar, "vecinos_granulo") as buscar,
            ):
                plan = planear(
                    "nisar_render",
                    {
                        "producto": "rvi",
                        "nivel": "GCOV",
                        "granulo": GRANULO,
                        "url": f"https://example.test/{GRANULO}.h5",
                        "coleccion": COLECCION,
                        "bbox": CAJA,
                        "px": 1200,
                    },
                    Path(carpeta) / "trabajo",
                )
        buscar.assert_not_called()
        self.assertNotIn("--h5-extra", plan.pasos[-1].args)

    def test_vecino_local_no_se_descarga_pero_se_une(self):
        vecino = {"id": VECINO, "url": "", "coleccion": COLECCION}
        with tempfile.TemporaryDirectory() as carpeta:
            raiz = Path(carpeta)
            (raiz / COLECCION).mkdir()
            (raiz / COLECCION / f"{GRANULO}.h5").touch()
            (raiz / COLECCION / f"{VECINO}.h5").touch()
            with (
                patch.object(rutas, "raiz_nisar", return_value=raiz),
                patch.object(nisar, "vecinos_granulo", return_value=[vecino]),
            ):
                plan = planear(
                    "nisar_render",
                    {
                        "producto": "agua",
                        "nivel": "GCOV",
                        "granulo": GRANULO,
                        "url": f"https://example.test/{GRANULO}.h5",
                        "coleccion": COLECCION,
                        "bbox": CAJA,
                        "px": 1200,
                        "unir_vecinos": True,
                    },
                    raiz / "trabajo",
                )
        self.assertEqual(
            [paso.script for paso in plan.pasos], ["prototipos/nisar_agua.py"]
        )
        render = plan.pasos[0].args
        self.assertIn("--h5-extra", render)
        self.assertEqual(
            Path(render[render.index("--h5-extra") + 1]).name, f"{VECINO}.h5"
        )

    def test_inundacion_une_vecinos_del_antes_y_del_despues(self):
        vecino_antes = {
            "id": VECINO_ANTES,
            "url": f"https://example.test/{VECINO_ANTES}.h5",
            "coleccion": COLECCION,
        }
        vecino_despues = {
            "id": VECINO,
            "url": f"https://example.test/{VECINO}.h5",
            "coleccion": COLECCION,
        }

        def por_granulo(granulo, bbox, coleccion=""):
            return [vecino_antes] if granulo == ANTES else [vecino_despues]

        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(rutas, "raiz_nisar", return_value=Path(carpeta)),
                patch.object(
                    nisar, "vecinos_granulo", side_effect=por_granulo
                ),
            ):
                plan = planear(
                    "nisar_render",
                    {
                        "producto": "inundacion",
                        "fuente": "nisar",
                        "nivel": "GCOV",
                        "granulo": GRANULO,
                        "url": f"https://example.test/{GRANULO}.h5",
                        "coleccion": COLECCION,
                        "antes_granulo": ANTES,
                        "antes_url": f"https://example.test/{ANTES}.h5",
                        "antes_coleccion": COLECCION,
                        "bbox": CAJA,
                        "px": 1200,
                        "unir_vecinos": True,
                    },
                    Path(carpeta) / "trabajo",
                )
        descargas = [p for p in plan.pasos if p.kind == "download"]
        self.assertEqual(len(descargas), 4)
        render = plan.pasos[-1]
        self.assertEqual(render.script, "prototipos/nisar_inundacion.py")
        self.assertIn("--antes-extra", render.args)
        self.assertIn("--despues-extra", render.args)
        self.assertEqual(
            Path(render.args[render.args.index("--antes-extra") + 1]).name,
            f"{VECINO_ANTES}.h5",
        )
        self.assertEqual(
            Path(render.args[render.args.index("--despues-extra") + 1]).name,
            f"{VECINO}.h5",
        )

    def test_serie_no_une_vecinos(self):
        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(rutas, "raiz_nisar", return_value=Path(carpeta)),
                patch.object(nisar, "vecinos_granulo") as buscar,
            ):
                plan = planear(
                    "nisar_render",
                    {
                        "producto": "serie",
                        "nivel": "GCOV",
                        "granulo": GRANULO,
                        "url": f"https://example.test/{GRANULO}.h5",
                        "coleccion": COLECCION,
                        "bbox": CAJA,
                        "px": 1200,
                        "track": 82,
                        "frame": 101,
                        "umbral": 3,
                        "hv_min": -15.5,
                        "fechas": "A,B",
                        "unir_vecinos": True,
                    },
                    Path(carpeta) / "trabajo",
                )
        buscar.assert_not_called()
        self.assertEqual(plan.pasos[-1].script, "prototipos/nisar_serie.py")


def _feature(
    granulo: str,
    *,
    frame: int = 101,
    pista: int = 82,
    direccion: str = "DESCENDING",
    dia: str = "2026-10-29",
    coleccion: str = COLECCION,
    caja: tuple[float, float, float, float] = (-55.6, -24.5, -55.2, -23.9),
) -> dict:
    oeste, sur, este, norte = caja
    return {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [
                [
                    [oeste, sur],
                    [este, sur],
                    [este, norte],
                    [oeste, norte],
                    [oeste, sur],
                ]
            ],
        },
        "properties": {
            "fileID": granulo,
            "processingLevel": "GCOV",
            "startTime": f"{dia}T21:49:21Z",
            "stopTime": f"{dia}T21:49:55Z",
            "flightDirection": direccion,
            "pathNumber": pista,
            "frameNumber": frame,
            "collectionName": coleccion,
            "url": f"https://example.test/NISAR/{coleccion}/{granulo}/{granulo}.h5",
        },
    }


@unittest.skipIf(TestClient is None, "la API necesita las dependencias del venv de la app")
class VecinosYFechas(unittest.TestCase):
    def test_vecino_completa_la_caja_cuando_el_elegido_no_alcanza(self):
        elegido = _feature(GRANULO, caja=(-55.4, -24.5, -55.2, -23.9))
        vecino = _feature(
            VECINO, frame=100, caja=(-55.6, -24.5, -55.4, -23.9)
        )
        otro_track = _feature(
            VECINO.replace("_082_", "_083_"), frame=100, pista=83,
            caja=(-55.6, -24.5, -55.4, -23.9),
        )
        otra_fecha = _feature(
            VECINO, frame=100, dia="2026-10-30", caja=(-55.6, -24.5, -55.4, -23.9)
        )
        otra_col = _feature(
            VECINO, frame=100, coleccion="NISAR_L2_GCOV_PROVISIONAL_V1",
            caja=(-55.6, -24.5, -55.4, -23.9),
        )
        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(nisar, "_raiz_nisar", return_value=Path(carpeta)),
                patch.object(
                    nisar,
                    "_json_asf",
                    return_value={"features": [elegido, vecino, otro_track,
                                               otra_fecha, otra_col]},
                ),
            ):
                vecinos = nisar.vecinos_granulo(GRANULO, CAJA, COLECCION)
        self.assertEqual([v["id"] for v in vecinos], [VECINO])
        self.assertTrue(vecinos[0]["url"].startswith("https://"))

    def test_si_el_elegido_cubre_la_caja_no_une_nada(self):
        elegido = _feature(GRANULO)
        vecino = _feature(VECINO, frame=100)
        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(nisar, "_raiz_nisar", return_value=Path(carpeta)),
                patch.object(
                    nisar, "_json_asf", return_value={"features": [elegido, vecino]}
                ),
            ):
                vecinos = nisar.vecinos_granulo(GRANULO, CAJA, COLECCION)
        self.assertEqual(vecinos, [])

    def test_sin_asf_usa_el_vecino_local_de_la_misma_pasada(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        raiz = Path(carpeta.name)
        (raiz / COLECCION).mkdir()
        (raiz / COLECCION / f"{VECINO}.h5").touch()
        otro_track = VECINO.replace("_082_", "_083_")
        (raiz / COLECCION / f"{otro_track}.h5").touch()
        with (
            patch.object(nisar, "_raiz_nisar", return_value=raiz),
            patch.object(nisar, "_json_asf", side_effect=RuntimeError("sin red")),
        ):
            vecinos = nisar.vecinos_granulo(GRANULO, CAJA, COLECCION)
        self.assertEqual([v["id"] for v in vecinos], [VECINO])
        self.assertEqual(vecinos[0]["url"], "")

    def test_busqueda_y_timeline_aceptan_ventanas_de_varios_anios(self):
        cliente = TestClient(app)
        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(nisar, "_raiz_nisar", return_value=Path(carpeta)),
                patch.object(
                    nisar,
                    "_json_asf",
                    return_value={"type": "FeatureCollection", "features": []},
                ),
            ):
                busqueda = cliente.get(
                    "/api/nisar/search",
                    params={
                        "bbox": CAJA,
                        "start": "2023-01-01",
                        "end": "2026-12-15",
                        "level": "GCOV",
                    },
                )
                linea = cliente.get(
                    "/api/nisar/timeline",
                    params={
                        "track": 82,
                        "frame": 101,
                        "start": "2024-01-01",
                        "end": "2026-12-15",
                    },
                )
        self.assertEqual(busqueda.status_code, 200, busqueda.text)
        self.assertEqual(linea.status_code, 200, linea.text)

    def test_asf_recibe_el_dia_final_inclusive(self):
        cliente = TestClient(app)
        with tempfile.TemporaryDirectory() as carpeta:
            with (
                patch.object(nisar, "_raiz_nisar", return_value=Path(carpeta)),
                patch.object(
                    nisar,
                    "_json_asf",
                    return_value={"type": "FeatureCollection", "features": []},
                ) as consultar,
            ):
                respuesta = cliente.get(
                    "/api/nisar/timeline",
                    params={
                        "track": 82,
                        "frame": 101,
                        "start": "2025-11-02",
                        "end": "2025-11-02",
                    },
                )
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        params = consultar.call_args.args[0]
        self.assertEqual(params["start"], "2025-11-02")
        self.assertEqual(params["end"], "2025-11-03")


if __name__ == "__main__":
    unittest.main()
