"""Render NISAR con un GCOV sintetico de estructura real.

El dataset real pesa ~1.9 GB y exige Earthdata, asi que la suite arma un HDF5
chico con los mismos grupos, coordenadas, proyeccion y polarizaciones. Asi se
prueba el recorte, la conversion a dB y el PNG sin red ni credenciales.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_render -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

RAIZ = Path(__file__).resolve().parents[2]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

try:
    from app.api.recipes import python_repo
except ImportError:  # pragma: no cover
    python_repo = None

FIXTURE = r'''
from __future__ import annotations

import sys
from pathlib import Path

import h5py
import numpy as np
from pyproj import Transformer

salida = Path(sys.argv[1])
modo = sys.argv[2] if len(sys.argv) > 2 else "base"
epsg = 32721  # UTM 21S, Paraguay
tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
cx, cy = tr.transform(-58.4, -23.4)

alto, ancho = 400, 600
paso = 20.0
x = cx + (np.arange(ancho) - ancho / 2) * paso
y = cy + (alto / 2 - np.arange(alto)) * paso
yy, xx = np.meshgrid(np.arange(alto), np.arange(ancho), indexing="ij")
hh = (10 ** (-1.2 + 0.35 * np.sin(xx / 37.0) * np.cos(yy / 29.0))).astype("float32")
hv = (hh * (0.28 + 0.08 * np.cos(xx / 19.0))).astype("float32")
hh[10:20, 30:50] = 0.0
if modo == "perdida":
    # Parche de perdida de dosel: HV cae ~7 dB en el centro de la caja.
    hv[150:250, 250:350] *= 0.2
if modo == "agua":
    # Parche de agua abierta: HH y HV muy bajos en el centro de la caja.
    hh[150:230, 250:330] = 1e-5
    hv[150:230, 250:330] = 1e-6
if modo == "parpadeo":
    # Parche que solo brilla en una fecha: la escena suelta miente; la
    # mediana de la pila, no.
    hv[150:250, 250:350] *= 9.0
if modo == "mixto":
    # Dos procesos distintos en la misma escena: un desmonte (HV cae, HH
    # igual) y una inundacion bajo dosel (HV cae, HH sube por doble rebote).
    hv[150:250, 240:300] *= 0.2
    hh[130:210, 310:370] *= 4.0
    hv[130:210, 310:370] *= 0.35
if modo in ("oscuro", "perdida_oscuro"):
    # La escena entera 3 dB mas oscura: corrimiento del par, no cambio de suelo.
    hh *= 0.5
    hv *= 0.5
if modo == "perdida_oscuro":
    hv[150:250, 250:350] *= 0.2

salida.parent.mkdir(parents=True, exist_ok=True)
escribe_hh = modo != "solo_hv"
with h5py.File(salida, "w") as f:
    g = f.create_group("/science/LSAR/GCOV/grids/frequencyA")
    if escribe_hh:
        g.create_dataset("HHHH", data=hh, compression="gzip")
    g.create_dataset("HVHV", data=hv, compression="gzip")
    g.create_dataset("xCoordinates", data=x)
    g.create_dataset("yCoordinates", data=y)
    g.create_dataset("xCoordinateSpacing", data=paso)
    g.create_dataset("yCoordinateSpacing", data=paso)
    proj = g.create_dataset("projection", data=np.int32(epsg))
    proj.attrs["epsg_code"] = np.int32(epsg)
    proj.attrs["grid_mapping_name"] = "universal_transverse_mercator"
    dt = h5py.special_dtype(vlen=str)
    pols = g.create_dataset("listOfPolarizations", (2 if escribe_hh else 1,), dtype=dt)
    pols[:] = ["HH", "HV"] if escribe_hh else ["HV"]

inverso = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
oeste, sur = inverso.transform(cx - 2000, cy - 1500)
este, norte = inverso.transform(cx + 2000, cy + 1500)
print(f"{oeste:.6f},{sur:.6f},{este:.6f},{norte:.6f}")
'''


@unittest.skipIf(
    python_repo is None or not python_repo().is_file(),
    "hace falta el Python del repo para el render",
)
class RenderNisar(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Los scripts del pipeline corren con el Python del repo (encoding local)
        # y este test los lee con text=True. Un interprete 3.15+ decodifica en
        # UTF-8 por defecto, asi que un `·` en cp1252 rompe el hilo lector. La
        # app ya exporta estas dos variables al hijo (api/jobs.py); aca se hace
        # lo mismo para que el test mida el render y no el encoding.
        os.environ.setdefault("PYTHONUTF8", "1")
        os.environ.setdefault("PYTHONIOENCODING", "utf-8")
        chequeo = subprocess.run(
            [str(python_repo()), "-c", "import h5py, pyproj, matplotlib, PIL, tifffile"],
            capture_output=True,
        )
        if chequeo.returncode != 0:
            raise unittest.SkipTest("al Python del repo le faltan h5py/pyproj/matplotlib")

    def test_render_color_y_gris_recortan_la_caja(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            h5 = tmp / "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_20261029T214921_20261029T214955_P05036_N_F_J_001.h5"

            creado = subprocess.run(
                [str(python_repo()), str(fixture), str(h5), "base"],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(creado.returncode, 0, creado.stderr)
            bbox = creado.stdout.strip().splitlines()[-1]

            for modo in ("color", "gris"):
                png = tmp / f"{modo}.png"
                corrida = subprocess.run(
                    [
                        str(python_repo()),
                        "prototipos/poster_nisar.py",
                        "--h5",
                        str(h5),
                        "--bbox",
                        bbox,
                        "--pol",
                        "auto",
                        "--modo",
                        modo,
                        "--px",
                        "1000",
                        "--out",
                        str(png),
                        "--geojson",
                        "datos/paraguay_gadm.json",
                    ],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
                self.assertTrue(png.is_file(), corrida.stdout)
                self.assertGreater(png.stat().st_size, 10_000)
                with Image.open(png) as imagen:
                    self.assertEqual(imagen.mode, "RGB")
                    self.assertLessEqual(max(imagen.size), 1000)
                self.assertTrue(png.with_suffix(".json").is_file())

            # Una caja fuera de la escena tiene que fallar claro, no renderizar vacio.
            fuera = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/poster_nisar.py",
                    "--h5",
                    str(h5),
                    "--bbox",
                    "-10,-10,-9,-9",
                    "--out",
                    str(tmp / "fuera.png"),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertNotEqual(fuera.returncode, 0)
            self.assertIn("no intersecta", fuera.stderr + fuera.stdout)

    def test_rvi_y_cambio_con_par_sintetico(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            antes = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            despues = tmp / (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001.h5"
            )
            for ruta, modo in ((antes, "base"), (despues, "perdida")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            rvi = tmp / "rvi.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_rvi.py",
                    "--h5",
                    str(antes),
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--out",
                    str(rvi),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertTrue(rvi.is_file())
            meta_rvi = json.loads(rvi.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(meta_rvi["producto"], "rvi")
            self.assertGreater(meta_rvi["rvi_medio"], 0.0)
            self.assertLessEqual(meta_rvi["rvi_medio"], 1.5)

            cambio = tmp / "cambio.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_cambio.py",
                    "--antes",
                    str(antes),
                    "--despues",
                    str(despues),
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--modo",
                    "mascara",
                    "--umbral",
                    "3",
                    "--hv-min",
                    "-30",
                    "--bosque",
                    "hv",
                    "--out",
                    str(cambio),
                    "--geojson",
                    "datos/paraguay_gadm.json",
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertTrue(cambio.is_file())
            meta = json.loads(cambio.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(meta["producto"], "cambio")
            self.assertGreater(meta["perdida_ha"], 0.0)
            self.assertGreater(meta["area_ha"], meta["perdida_ha"])
            with Image.open(cambio) as imagen:
                self.assertEqual(imagen.mode, "RGB")

    def test_el_cambio_deja_la_mascara_de_perdida_para_el_catastro(self):
        """S1: el poligono de la perdida es lo que el visor cruza con el catastro.

        Se vectoriza la misma grilla que se dibujo, en EPSG:4326 y simplificada a
        medio pixel: el area del GeoJSON tiene que dar la perdida del JSON, y sin
        perdida no se escribe el archivo.
        """
        from pyproj import Geod
        from shapely.geometry import shape

        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            antes = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            despues = tmp / (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001.h5"
            )
            for ruta, modo in ((antes, "base"), (despues, "perdida")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            salida = tmp / "cambio.png"
            mascara = tmp / "cambio_perdida.geojson"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_cambio.py",
                    "--antes", str(antes),
                    "--despues", str(despues),
                    "--bbox", bbox,
                    "--px", "900",
                    "--modo", "comparar",
                    "--umbral", "3",
                    "--hv-min", "-30",
                    "--bosque", "hv",
                    "--mmu-ha", "0.5",
                    "--out", str(salida),
                    "--geojson", "datos/paraguay_gadm.json",
                    "--mascara-out", str(mascara),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            meta = json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertGreater(meta["perdida_ha"], 0.0)
            self.assertEqual(meta["mascara"]["archivo"], mascara.name)
            self.assertGreater(meta["mascara"]["poligonos"], 0)

            datos = json.loads(mascara.read_text(encoding="utf-8"))
            self.assertEqual(datos["type"], "FeatureCollection")
            # Las coordenadas se escriben en grados (el area se mide con Geod):
            # `epsg_origen` declara el CRS de la geometria y el del raster queda
            # aparte, en `epsg_raster`.
            self.assertEqual(datos["epsg_origen"], 4326)
            self.assertEqual(datos["epsg_raster"], meta["epsg"])
            self.assertEqual(len(datos["features"]), 1)
            feature = datos["features"][0]
            self.assertEqual(feature["properties"]["clase"], "perdida")
            geometria = shape(feature["geometry"])
            self.assertEqual(geometria.geom_type, "MultiPolygon")
            area_m2, _ = Geod(ellps="WGS84").geometry_area_perimeter(geometria)
            self.assertAlmostEqual(
                area_m2 / 10_000.0,
                meta["perdida_ha"],
                delta=max(2.0, meta["perdida_ha"] * 0.02),
            )
            # En grados, no en UTM: el visor y el catastro hablan 4326.
            lon, lat = geometria.bounds[0], geometria.bounds[1]
            self.assertTrue(-63 < lon < -54, f"longitud fuera de Paraguay: {lon}")
            self.assertTrue(-28 < lat < -19, f"latitud fuera de Paraguay: {lat}")

            # Sin perdida no hay archivo ni mascara que cruzar.
            sin = tmp / "sin_perdida.geojson"
            sin_salida = tmp / "sin.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_cambio.py",
                    "--antes", str(antes),
                    "--despues", str(despues),
                    "--bbox", bbox,
                    "--px", "900",
                    "--modo", "mascara",
                    "--umbral", "20",
                    "--hv-min", "-40",
                    "--bosque", "hv",
                    "--mmu-ha", "0.5",
                    "--out", str(sin_salida),
                    "--mascara-out", str(sin),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertFalse(sin.is_file())
            meta_sin = json.loads(sin_salida.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(meta_sin["perdida_ha"], 0.0)
            self.assertIsNone(meta_sin["mascara"]["archivo"])

    def test_el_cambio_dibuja_las_parcelas_del_catastro(self):
        """S2: con --catastro, el mapa lleva el contorno y el numero de la parcela.

        Se arma un indice real (mismo esquema que el del SNC) con una sola parcela
        que cubre la caja del fixture y se corre el producto: el PNG tiene que
        salir con el color de parcela afectada y el JSON con el conteo.
        """
        import numpy as np

        from pyproj import Transformer

        from app.api import catastro
        from app.tests.test_catastro import _cuadrado, _escribir_dbf, _escribir_shp, _fila

        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            antes = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            despues = tmp / (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001.h5"
            )
            for ruta, modo in ((antes, "base"), (despues, "perdida")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            # Indice con una parcela que cubre los 4 x 3 km del fixture.
            proyeccion = Transformer.from_crs("EPSG:4326", "EPSG:32721", always_xy=True)
            cx, cy = proyeccion.transform(-58.4, -23.4)
            registros = [
                (
                    _cuadrado(cx - 2000, cy - 1500, 4000),
                    _fila("B01171346022", padron=823, finca="9033"),
                )
            ]
            base = tmp / "snc"
            _escribir_shp(base, registros)
            _escribir_dbf(base, [fila for _, fila in registros])
            indice = tmp / "catastro.sqlite3"
            catastro.construir_indice(base.with_suffix(".shp"), indice)

            salida = tmp / "cambio.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_cambio.py",
                    "--antes", str(antes),
                    "--despues", str(despues),
                    "--bbox", bbox,
                    "--px", "900",
                    "--modo", "mascara",
                    "--umbral", "3",
                    "--hv-min", "-30",
                    "--bosque", "hv",
                    "--mmu-ha", "0.5",
                    "--out", str(salida),
                    "--catastro",
                    "--catastro-indice", str(indice),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertIn("catastro: 1 parcelas en la caja, 1 con perdida adentro", corrida.stdout)
            meta = json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertTrue(meta["catastro"]["activo"])
            self.assertEqual(meta["catastro"]["parcelas"], 1)
            self.assertEqual(meta["catastro"]["con_perdida"], 1)

            with Image.open(salida) as imagen:
                pixeles = np.asarray(imagen.convert("RGB"))
            # 200 ha de perdida sobre 1.600 ha de predio: 12,5 % -> naranja.
            naranja = ((pixeles == (251, 146, 60)).all(axis=2)).sum()
            self.assertGreater(naranja, 0, "no se dibujo el contorno de la parcela")

            # Sin la bandera el mapa queda como antes: sin parcelas.
            limpio = tmp / "limpio.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_cambio.py",
                    "--antes", str(antes),
                    "--despues", str(despues),
                    "--bbox", bbox,
                    "--px", "900",
                    "--modo", "mascara",
                    "--umbral", "3",
                    "--hv-min", "-30",
                    "--bosque", "hv",
                    "--mmu-ha", "0.5",
                    "--out", str(limpio),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertNotIn("catastro:", corrida.stdout)
            meta_limpio = json.loads(
                limpio.with_suffix(".json").read_text(encoding="utf-8")
            )
            self.assertEqual(meta_limpio["catastro"]["parcelas"], 0)

    def test_el_minimo_de_perdida_filtra_las_parcelas_del_render(self):
        """El check "Solo parcelas con perdida" tiene que llegar al render.

        El visor manda `catastro_min_ha`; antes nadie lo leia y el control no
        hacia nada. La parcela del fixture pierde 200 ha sobre 1.600 ha, asi que
        un minimo de 100 la deja pasar y uno de 1.000 la descarta.
        """
        from pyproj import Transformer

        from app.api import catastro
        from app.tests.test_catastro import _cuadrado, _escribir_dbf, _escribir_shp, _fila

        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            antes = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            despues = tmp / (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001.h5"
            )
            for ruta, modo in ((antes, "base"), (despues, "perdida")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            proyeccion = Transformer.from_crs("EPSG:4326", "EPSG:32721", always_xy=True)
            cx, cy = proyeccion.transform(-58.4, -23.4)
            registros = [
                (
                    _cuadrado(cx - 2000, cy - 1500, 4000),
                    _fila("B01171346022", padron=823, finca="9033"),
                )
            ]
            base = tmp / "snc"
            _escribir_shp(base, registros)
            _escribir_dbf(base, [fila for _, fila in registros])
            indice = tmp / "catastro.sqlite3"
            catastro.construir_indice(base.with_suffix(".shp"), indice)

            def correr(nombre: str, *extra: str) -> tuple[str, dict]:
                salida = tmp / nombre
                corrida = subprocess.run(
                    [
                        str(python_repo()),
                        "prototipos/nisar_cambio.py",
                        "--antes", str(antes),
                        "--despues", str(despues),
                        "--bbox", bbox,
                        "--px", "900",
                        "--modo", "mascara",
                        "--umbral", "3",
                        "--hv-min", "-30",
                        "--bosque", "hv",
                        "--mmu-ha", "0.5",
                        "--out", str(salida),
                        "--catastro",
                        "--catastro-indice", str(indice),
                        *extra,
                    ],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
                meta = json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))
                return corrida.stdout, meta

            _, debajo = correr("debajo.png", "--catastro-min-ha", "100")
            self.assertEqual(debajo["catastro"]["parcelas"], 1)

            salida, arriba = correr("arriba.png", "--catastro-min-ha", "1000")
            self.assertEqual(arriba["catastro"]["parcelas"], 0)
            self.assertIn("catastro: 0 parcelas en la caja", salida)

    def test_cambio_normaliza_el_corrimiento_del_par(self):
        """Una segunda escena 3 dB mas oscura, sin deforestacion, no es perdida.

        Es el defecto que se veia en el visor: el 2026-06-28 al 2026-08-27 venia
        3,7 dB mas oscuro y el detector pintaba el 37 % de la caja. La mediana de
        ΔHV es el corrimiento y hay que restarlo antes de umbralar.
        """
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            antes = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            despues = tmp / (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001.h5"
            )
            for ruta, modo in ((antes, "base"), (despues, "oscuro")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            comunes = [
                str(python_repo()),
                "prototipos/nisar_cambio.py",
                "--antes",
                str(antes),
                "--despues",
                str(despues),
                "--bbox",
                bbox,
                "--px",
                "900",
                "--modo",
                "mascara",
                "--hv-min",
                "-30",
                "--bosque",
                "hv",
                "--mmu-ha",
                "0.5",
            ]
            areas = {}
            for nombre, extra in (
                ("normalizado", ["--umbral", "2"]),
                ("crudo", ["--sin-normalizar", "--ml", "1", "--umbral", "3"]),
            ):
                salida = tmp / f"{nombre}.png"
                corrida = subprocess.run(
                    [*comunes, *extra, "--out", str(salida)],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
                areas[nombre] = json.loads(
                    salida.with_suffix(".json").read_text(encoding="utf-8")
                )

            normalizado, crudo = areas["normalizado"], areas["crudo"]
            self.assertAlmostEqual(normalizado["offset_db"], -3.01, delta=0.2)
            self.assertLessEqual(
                normalizado["perdida_ha"], normalizado["area_ha"] * 0.01
            )
            self.assertGreater(crudo["perdida_ha"], normalizado["perdida_ha"] + 100.0)
            self.assertGreater(crudo["perdida_ha"], crudo["area_ha"] * 0.5)

    def test_confirmacion_temporal_descarta_lo_que_revierte(self):
        """Un cambio que no sigue en la fecha posterior no es deforestacion.

        La confirmacion usa los .h5 que ya estan en la carpeta de la fecha
        "despues": no descarga nada. Si no hay fecha posterior, el producto
        tiene que seguir funcionando y avisarlo.
        """
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")

            def crear(carpeta_escena: Path, orbit: str, fecha: str, modo: str):
                carpeta_escena.mkdir(parents=True, exist_ok=True)
                ruta = carpeta_escena / (
                    f"NISAR_L2_PR_GCOV_{orbit}_082_D_101_2005_DHDH_A_"
                    f"{fecha}_P05023_N_F_J_001.h5"
                )
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                return ruta, creado.stdout.strip().splitlines()[-1]

            def correr(carpeta_escena: Path, antes, despues, bbox, extra):
                salida = carpeta_escena / "cambio.png"
                corrida = subprocess.run(
                    [
                        str(python_repo()),
                        "prototipos/nisar_cambio.py",
                        "--antes", str(antes),
                        "--despues", str(despues),
                        "--bbox", bbox,
                        "--px", "900",
                        "--modo", "mascara",
                        "--umbral", "3",
                        "--hv-min", "-30",
                        "--mmu-ha", "0.5",
                        *extra,
                        "--out", str(salida),
                    ],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
                return json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))

            # Escenario 1: la perdida revierte en la fecha siguiente.
            revierte = tmp / "revierte"
            antes, bbox = crear(revierte, "033", "20261017T214920_20261017T214955", "base")
            despues, _ = crear(revierte, "034", "20261029T214921_20261029T214955", "perdida")
            crear(revierte, "035", "20261110T214921_20261110T214955", "base")
            sin_temporal = correr(revierte, antes, despues, bbox, [])
            con_temporal = correr(revierte, antes, despues, bbox, ["--confirmar-temporal", "1"])
            self.assertTrue(con_temporal["temporal"]["disponible"])
            self.assertEqual(len(con_temporal["temporal"]["fechas"]), 1)
            self.assertGreater(con_temporal["temporal"]["recuperados_ha"], 300.0)
            self.assertLess(con_temporal["perdida_ha"], sin_temporal["perdida_ha"] * 0.05)

            # Escenario 2: la perdida persiste -> se mantiene.
            persiste = tmp / "persiste"
            antes2, bbox2 = crear(persiste, "033", "20261017T214920_20261017T214955", "base")
            despues2, _ = crear(persiste, "034", "20261029T214921_20261029T214955", "perdida")
            crear(persiste, "035", "20261110T214921_20261110T214955", "perdida")
            quedo = correr(persiste, antes2, despues2, bbox2, ["--confirmar-temporal", "1"])
            self.assertTrue(quedo["temporal"]["disponible"])
            self.assertGreater(quedo["perdida_ha"], 300.0)

            # Escenario 3: no hay fecha posterior -> avisa y no rompe.
            sola = tmp / "sola"
            antes3, bbox3 = crear(sola, "033", "20261017T214920_20261017T214955", "base")
            despues3, _ = crear(sola, "034", "20261029T214921_20261029T214955", "perdida")
            huerfana = correr(sola, antes3, despues3, bbox3, ["--confirmar-temporal", "1"])
            self.assertFalse(huerfana["temporal"]["disponible"])
            self.assertIn("posterior", huerfana["temporal"]["motivo"])
            self.assertGreater(huerfana["perdida_ha"], 300.0)

    def test_baseline_temporal_y_guard_cov(self):
        """La mediana de varias fechas estabiliza la referencia; el CoV aparta lo inestable.

        El defecto del par: si la escena "antes" trae un parche anomalo, la caida
        contra esa unica escena pinta un desmonte que no existe. Con --baseline 3
        la mediana en potencia de tres fechas entierra la anomalia; con --baseline
        2 la mediana no alcanza, pero --cov-max aparta el parche por inestable.
        """
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            coleccion = tmp / "NISAR_L2_GCOV_V1"
            coleccion.mkdir()
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")

            def crear(orbit: str, fecha: str, modo: str):
                ruta = coleccion / (
                    f"NISAR_L2_PR_GCOV_{orbit}_082_D_101_2005_DHDH_A_"
                    f"{fecha}_P05023_N_F_J_001.h5"
                )
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                return ruta, creado.stdout.strip().splitlines()[-1]

            # Dos fechas normales, una escena base anomala y un despues igual al bosque.
            crear("031", "20260913T214921_20260913T214955", "base")
            crear("032", "20260925T214921_20260925T214955", "base")
            antes, bbox = crear("033", "20261007T214920_20261007T214955", "parpadeo")
            despues, _ = crear("034", "20261019T214921_20261019T214955", "base")

            comunes = [
                str(python_repo()),
                "prototipos/nisar_cambio.py",
                "--antes", str(antes),
                "--despues", str(despues),
                "--bbox", bbox,
                "--px", "900",
                "--modo", "mascara",
                "--umbral", "3",
                "--hv-min", "-30",
                "--bosque", "hv",
                "--mmu-ha", "0.5",
            ]

            def correr(nombre: str, extra: list[str]):
                salida = tmp / f"{nombre}.png"
                corrida = subprocess.run(
                    [*comunes, *extra, "--out", str(salida)],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
                return json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))

            # Par actual: la escena base anomala pinta un desmonte que no existe.
            sin_baseline = correr("par", [])
            self.assertGreater(sin_baseline["perdida_ha"], 300.0)
            self.assertEqual(sin_baseline["baseline"]["usadas"], 1)

            # Baseline de 3 fechas: la mediana entierra la anomalia de la escena base.
            con_base3 = correr("base3", ["--baseline", "3"])
            self.assertEqual(con_base3["baseline"]["usadas"], 3)
            self.assertEqual(len(con_base3["baseline"]["fechas"]), 3)
            self.assertLess(con_base3["perdida_ha"], sin_baseline["perdida_ha"] * 0.05)

            # Baseline de 2: la mediana no alcanza, pero el CoV aparta el parche.
            con_cov = correr("cov", ["--baseline", "2", "--cov-max", "0.3"])
            self.assertEqual(con_cov["baseline"]["usadas"], 2)
            self.assertGreater(con_cov["baseline"]["descartados_cov_ha"], 0.0)
            self.assertLess(con_cov["perdida_ha"], sin_baseline["perdida_ha"] * 0.05)

    def test_guardia_hh_aparta_la_inundacion(self):
        """La caida de HV con subida de HH es doble rebote, no deforestacion.

        El error #1 que el paper de L-band admite: el bosque inundado sube HH
        por doble rebote y se disfraza de cambio. --guardia-hh aparta esa firma
        como clase propia (celeste en el mapa); sin HH disponible el producto
        degrada con aviso y sigue funcionando.
        """
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            antes = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            despues = tmp / (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001.h5"
            )
            for ruta, modo in ((antes, "base"), (despues, "mixto")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            def correr(nombre: str, antes_arg, despues_arg, extra):
                salida = tmp / f"{nombre}.png"
                corrida = subprocess.run(
                    [
                        str(python_repo()),
                        "prototipos/nisar_cambio.py",
                        "--antes", str(antes_arg),
                        "--despues", str(despues_arg),
                        "--bbox", bbox,
                        "--px", "900",
                        "--modo", "mascara",
                        "--umbral", "3",
                        "--hv-min", "-30",
                        "--bosque", "hv",
                        "--mmu-ha", "0.5",
                        *extra,
                        "--out", str(salida),
                    ],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
                return json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))

            sin_guardia = correr("sin_guardia", antes, despues, [])
            con_guardia = correr("con_guardia", antes, despues, ["--guardia-hh", "3"])
            self.assertGreater(con_guardia["guardia_hh"]["inundacion_ha"], 50.0)
            self.assertLess(con_guardia["perdida_ha"], sin_guardia["perdida_ha"] * 0.7)
            self.assertGreater(con_guardia["perdida_ha"], 100.0)

            # Sin HH en la escena posterior: el guard se apaga con aviso y no rompe.
            sin_hh = tmp / (
                "NISAR_L2_PR_GCOV_035_082_D_101_2005_DHDH_A_"
                "20261110T214921_20261110T214955_P05036_N_F_J_001.h5"
            )
            creado = subprocess.run(
                [str(python_repo()), str(fixture), str(sin_hh), "solo_hv"],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(creado.returncode, 0, creado.stderr)
            degradado = correr("degradado", antes, sin_hh, ["--guardia-hh", "3"])
            self.assertFalse(degradado["guardia_hh"]["disponible"])
            self.assertIn("HH", degradado["guardia_hh"]["motivo"])

    def test_serie_temporal_y_geotiff(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            coleccion = tmp / "NISAR_L2_GCOV_V1"
            coleccion.mkdir()
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            nombres = [
                (
                    "NISAR_L2_PR_GCOV_032_082_D_101_2005_DHDH_A_"
                    "20261005T214920_20261005T214955_P05023_N_F_J_001",
                    "base",
                ),
                (
                    "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                    "20261017T214920_20261017T214955_P05023_N_F_J_001",
                    "base",
                ),
                (
                    "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                    "20261029T214921_20261029T214955_P05036_N_F_J_001",
                    "perdida",
                ),
            ]
            rutas = []
            for nombre, modo in nombres:
                ruta = coleccion / f"{nombre}.h5"
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]
                rutas.append(ruta)

            prefijo = tmp / "serie"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_serie.py",
                    "--h5",
                    str(rutas[-1]),
                    "--coleccion-dir",
                    str(coleccion),
                    "--track",
                    "82",
                    "--frame",
                    "101",
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--umbral",
                    "3",
                    "--hv-min",
                    "-30",
                    "--bosque",
                    "hv",
                    "--out",
                    str(prefijo),
                    "--geojson",
                    "datos/paraguay_gadm.json",
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            for sufijo in ("_serie.png", "_mediana.png", "_cusum.png"):
                self.assertTrue(prefijo.with_name(f"serie{sufijo}").is_file())
            meta = json.loads((tmp / "serie.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["producto"], "serie")
            self.assertEqual(len(meta["fechas"]), 3)
            self.assertGreater(meta["cusum"]["cambio_ha"], 0)
            self.assertTrue(
                any(fecha.startswith("2026-10-29") for fecha in meta["cusum"]["por_fecha"])
            )

            prefijo2 = tmp / "serie2"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_serie.py",
                    "--h5",
                    str(rutas[-1]),
                    "--coleccion-dir",
                    str(coleccion),
                    "--track",
                    "82",
                    "--frame",
                    "101",
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--umbral",
                    "3",
                    "--hv-min",
                    "-30",
                    "--bosque",
                    "hv",
                    "--fechas",
                    f"{rutas[0].stem},{rutas[2].stem}",
                    "--out",
                    str(prefijo2),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            meta2 = json.loads((tmp / "serie2.json").read_text(encoding="utf-8"))
            self.assertEqual(len(meta2["fechas"]), 2)

            # --fechas filtra sobre TODAS las escenas del track/frame, no sobre las
            # ultimas --max: una fecha vieja elegida a mano tambien tiene que entrar.
            prefijo3 = tmp / "serie3"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_serie.py",
                    "--h5",
                    str(rutas[-1]),
                    "--coleccion-dir",
                    str(coleccion),
                    "--track",
                    "82",
                    "--frame",
                    "101",
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--umbral",
                    "3",
                    "--hv-min",
                    "-30",
                    "--bosque",
                    "hv",
                    "--max",
                    "2",
                    "--fechas",
                    f"{rutas[0].stem},{rutas[2].stem}",
                    "--out",
                    str(prefijo3),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            meta3 = json.loads((tmp / "serie3.json").read_text(encoding="utf-8"))
            self.assertEqual(len(meta3["fechas"]), 2)
            self.assertTrue(meta3["fechas"][0].startswith("2026-10-05"))

            tif = tmp / "corte.tif"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_geotiff.py",
                    "--h5",
                    str(rutas[0]),
                    "--bbox",
                    bbox,
                    "--pol",
                    "hv",
                    "--px",
                    "900",
                    "--out",
                    str(tif),
                    "--geojson",
                    "datos/paraguay_gadm.json",
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertTrue(tif.is_file())
            self.assertTrue(tif.with_name("corte_preview.png").is_file())

            codigo = (
                "import tifffile; "
                f"t=tifffile.TiffFile({str(tif)!r}); p=t.pages[0]; "
                "print(p.shape); print(p.tags['GeoKeyDirectoryTag'].value)"
            )
            chequeo = subprocess.run(
                [str(python_repo()), "-c", codigo],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(chequeo.returncode, 0, chequeo.stderr)
            self.assertIn("32721", chequeo.stdout)

    def test_agua_e_incendio(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            base = tmp / (
                "NISAR_L2_PR_GCOV_032_082_D_101_2005_DHDH_A_"
                "20261005T214920_20261005T214955_P05023_N_F_J_001.h5"
            )
            perdida = tmp / (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001.h5"
            )
            agua = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            for ruta, modo in ((base, "base"), (perdida, "perdida"), (agua, "agua")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            png_agua = tmp / "agua.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_agua.py",
                    "--h5",
                    str(agua),
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--out",
                    str(png_agua),
                    "--geojson",
                    "datos/paraguay_gadm.json",
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertTrue(png_agua.is_file())
            meta_agua = json.loads(png_agua.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertGreater(meta_agua["agua_ha"], 0.0)

            png_fuego = tmp / "incendio.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_incendio.py",
                    "--antes",
                    str(base),
                    "--despues",
                    str(perdida),
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--umbral",
                    "3",
                    "--hv-min",
                    "-30",
                    "--bosque",
                    "hv",
                    "--out",
                    str(png_fuego),
                    "--geojson",
                    "datos/paraguay_gadm.json",
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertTrue(png_fuego.is_file())
            meta_fuego = json.loads(png_fuego.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertGreater(meta_fuego["cicatriz_ha"], 0.0)
            self.assertFalse(meta_fuego["firms"])
            self.assertEqual(meta_fuego["focos"], 0)


    def test_agua_compara_dos_fechas_y_devuelve_el_delta(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            fixture = tmp / "fixture.py"
            fixture.write_text(FIXTURE, encoding="utf-8")
            antes = tmp / (
                "NISAR_L2_PR_GCOV_032_082_D_101_2005_DHDH_A_"
                "20261005T214920_20261005T214955_P05023_N_F_J_001.h5"
            )
            despues = tmp / (
                "NISAR_L2_PR_GCOV_033_082_D_101_2005_DHDH_A_"
                "20261017T214920_20261017T214955_P05023_N_F_J_001.h5"
            )
            for ruta, modo in ((antes, "base"), (despues, "agua")):
                creado = subprocess.run(
                    [str(python_repo()), str(fixture), str(ruta), modo],
                    capture_output=True,
                    text=True,
                    cwd=str(RAIZ),
                )
                self.assertEqual(creado.returncode, 0, creado.stderr)
                bbox = creado.stdout.strip().splitlines()[-1]

            salida = tmp / "comparar.png"
            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "prototipos/nisar_agua.py",
                    "--modo",
                    "comparar",
                    "--antes",
                    str(antes),
                    "--h5",
                    str(despues),
                    "--bbox",
                    bbox,
                    "--px",
                    "900",
                    "--hh-max",
                    "-20",
                    "--hv-max",
                    "-25",
                    "--out",
                    str(salida),
                    "--geojson",
                    "datos/paraguay_gadm.json",
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )
            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertTrue(salida.is_file())
            with Image.open(salida) as imagen:
                self.assertEqual(imagen.mode, "RGB")
                self.assertLessEqual(max(imagen.size), 900)

            meta = json.loads(salida.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(meta["modo"], "comparar")
            self.assertEqual(meta["producto"], "agua")
            self.assertTrue(meta["fecha_antes"])
            self.assertTrue(meta["fecha_despues"])
            self.assertNotEqual(meta["fecha_antes"], meta["fecha_despues"])
            # La fecha base no tiene agua y la posterior tiene un parche abierto.
            self.assertEqual(meta["agua_antes_ha"], 0.0)
            self.assertGreater(meta["agua_despues_ha"], 0.0)
            self.assertGreater(meta["agua_nueva_ha"], 0.0)
            self.assertEqual(meta["agua_perdida_ha"], 0.0)
            self.assertAlmostEqual(
                meta["agua_delta_ha"],
                meta["agua_despues_ha"] - meta["agua_antes_ha"],
                places=1,
            )
            self.assertIsNone(meta["agua_delta_pct"])
            # Capas sueltas para el comparador de barrido del visor.
            self.assertIn("antes", meta["paneles"])
            self.assertIn("despues", meta["paneles"])
            # Ya no se duplica el mapa "agua nueva": el cambio principal ya
            # destaca el amarillo y es la única imagen del delta.
            self.assertNotIn("nueva", meta["paneles"])
            self.assertFalse((tmp / "comparar_nueva.png").exists())
            for nombre in meta["paneles"].values():
                self.assertTrue((tmp / nombre).is_file(), nombre)
            self.assertNotIn("color_real", meta)

    def test_descarga_con_sello_no_baja_si_ya_esta(self):
        with tempfile.TemporaryDirectory() as carpeta:
            tmp = Path(carpeta)
            coleccion = tmp / "NISAR_L2_GCOV_V1"
            coleccion.mkdir()
            granulo = (
                "NISAR_L2_PR_GCOV_034_082_D_101_2005_DHDH_A_"
                "20261029T214921_20261029T214955_P05036_N_F_J_001"
            )
            destino = coleccion / f"{granulo}.h5"
            with destino.open("wb") as fh:
                fh.truncate(10_000_001)  # >= MIN_BYTES: el script no baja nada
            sello = tmp / "nisar_descarga.json"

            corrida = subprocess.run(
                [
                    str(python_repo()),
                    "descargar/nisar.py",
                    "--url",
                    "https://example.com/no-se-usa.h5",
                    "--granulo",
                    granulo,
                    "--destino",
                    str(tmp),
                    "--coleccion",
                    "NISAR_L2_GCOV_V1",
                    "--sello",
                    str(sello),
                ],
                capture_output=True,
                text=True,
                cwd=str(RAIZ),
            )

            self.assertEqual(corrida.returncode, 0, corrida.stdout + corrida.stderr)
            self.assertIn("ya esta", corrida.stdout)
            datos = json.loads(sello.read_text(encoding="utf-8"))
            self.assertTrue(datos["ya_estaba"])
            self.assertEqual(datos["granulo"], granulo)
            self.assertEqual(datos["bytes"], 10_000_001)
            self.assertEqual(Path(datos["ruta"]), destino)


class ElPlanDelRender(unittest.TestCase):
    """El visor manda el umbral; la receta tiene que convertirlo en banderas.

    El defecto real: `catastro_min_ha` viajaba en `params` y `_nisar_render` lo
    tiraba, así que el check "Solo parcelas con pérdida" no filtraba nada.
    """

    def setUp(self) -> None:
        from app.api import recipes

        self.recipes = recipes

    def test_sin_capa_no_manda_nada(self) -> None:
        self.assertEqual(self.recipes._args_catastro({}), [])
        # Un umbral sin la capa encendida no tiene a qué aplicarse.
        self.assertEqual(self.recipes._args_catastro({"catastro_min_ha": 2.5}), [])

    def test_la_capa_sola_activa_las_parcelas(self) -> None:
        self.assertEqual(self.recipes._args_catastro({"catastro": True}), ["--catastro"])

    def test_el_minimo_viaja_como_bandera(self) -> None:
        self.assertEqual(
            self.recipes._args_catastro({"catastro": True, "catastro_min_ha": 2.5}),
            ["--catastro", "--catastro-min-ha", "2.5"],
        )
        # Cero y vacío dibujan todas: no se agrega la bandera.
        for valor in (0, "0", "", None):
            with self.subTest(valor=valor):
                self.assertEqual(
                    self.recipes._args_catastro({"catastro": True, "catastro_min_ha": valor}),
                    ["--catastro"],
                )

    def test_un_valor_basura_no_rompe_el_plan(self) -> None:
        self.assertEqual(
            self.recipes._args_catastro({"catastro": True, "catastro_min_ha": "dos"}),
            ["--catastro"],
        )

    def test_la_receta_usa_esas_banderas(self) -> None:
        # El defecto original fue justamente el cableado: el valor existía y la
        # receta no lo usaba. Sin esto, borrar la llamada no rompe nada más.
        import inspect

        fuente = inspect.getsource(self.recipes._nisar_render)
        self.assertIn("_args_catastro(params)", fuente)


if __name__ == "__main__":
    unittest.main()
