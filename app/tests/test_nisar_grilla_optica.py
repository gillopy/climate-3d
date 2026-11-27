"""La capa optica cae donde corresponde sobre la grilla del radar.

Una caja grande cruza varias tiles de Sentinel-2. En la tile que cubre solo una
parte, la ventana de la caja arranca con offset negativo: leerla sin recortar
corre (y estira) el contenido, y esa era la causa de que el color real
"perdiera las coordenadas" contra el NISAR. Estas pruebas fijan los tres
contratos del arreglo: ventana recortada, color del mismo tamano que su panel y
composicion con todas las tiles de la misma orbita.

    .venv\\Scripts\\python.exe -m unittest app.tests.test_nisar_grilla_optica -q
"""
from __future__ import annotations

import sys
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[2]
for candidato in (RAIZ, RAIZ / "comun", RAIZ / "prototipos"):
    if str(candidato) not in sys.path:
        sys.path.insert(0, str(candidato))

try:
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    HAY_RASTERIO = True
except ImportError:  # pragma: no cover - depende del venv de los scripts
    HAY_RASTERIO = False

import nisar  # noqa: E402
import nisar_cambio  # noqa: E402
import optico  # noqa: E402

if HAY_RASTERIO:
    import sentinel2


@unittest.skipUnless(HAY_RASTERIO, "faltan rasterio/pystac-client")
class VentanaRecortada(unittest.TestCase):
    """`_dentro` recorta la ventana a la tile: transform y pixeles describen lo mismo."""

    def _abrir(self, lado=100, mpp=20.0, oeste=700000.0, norte=7700000.0):
        memoria = MemoryFile()
        dataset = memoria.open(
            driver="GTiff",
            width=lado,
            height=lado,
            count=1,
            dtype="uint8",
            crs="EPSG:32720",
            transform=from_origin(oeste, norte, mpp, mpp),
        )
        return memoria, dataset

    def test_el_lado_que_cae_fuera_se_recorta_a_cero(self):
        memoria, dataset = self._abrir()
        try:
            b = dataset.bounds
            bbox = transform_bounds(
                "EPSG:32720",
                "EPSG:4326",
                b.left - 30000,
                b.bottom - 30000,
                b.right + 30000,
                b.top + 30000,
            )
            completa = sentinel2._ventana(dataset, bbox)
            recortada = sentinel2._dentro(dataset, bbox)
            ancho_tile = dataset.width
        finally:
            dataset.close()
            memoria.close()

        # Sin recortar la ventana arranca fuera del raster: leerla es lo que
        # corria la capa.
        self.assertLess(completa.col_off, 0)
        self.assertIsNotNone(recortada)
        self.assertEqual(recortada.col_off, 0)
        self.assertEqual(recortada.row_off, 0)
        self.assertLessEqual(recortada.width, ancho_tile)

    def test_la_tile_que_no_toca_la_caja_devuelve_none(self):
        memoria, dataset = self._abrir()
        try:
            b = dataset.bounds
            bbox = transform_bounds(
                "EPSG:32720",
                "EPSG:4326",
                b.right + 100000,
                b.bottom,
                b.right + 160000,
                b.top,
            )
            self.assertIsNone(sentinel2._dentro(dataset, bbox))
        finally:
            dataset.close()
            memoria.close()


class PanelYColorAlMismoTamano(unittest.TestCase):
    """El color real es la capa hermana del panel: mismo tamano, sin reescalar."""

    def test_el_color_usa_el_ancho_del_panel_del_barrido(self):
        for forma in ((1209, 1293), (2415, 2585), (400, 400)):
            alto, ancho = forma
            separacion = max(6, ancho // 150)
            px_compuesto = min(4096, 2 * ancho + separacion)
            panel = nisar.dimensiones(ancho, alto, max(1, px_compuesto // 2))
            color = nisar.dimensiones(ancho, alto, nisar_cambio._px_panel(forma))
            self.assertEqual(panel, color, f"forma {forma}")


class PasadaCompleta(unittest.TestCase):
    """El color se compone con todas las tiles de la misma orbita."""

    def _item(self, hora):
        item = type("_Item", (), {})()
        item.id = f"T{hora:%H%M}"
        item.datetime = hora
        return item

    def test_junta_tiles_de_la_misma_orbita(self):
        base = datetime(2026, 11, 9, 14, 7, 51)
        self.assertTrue(nisar_cambio._misma_pasada(self._item(base), self._item(base)))
        otro_dia = self._item(datetime(2026, 11, 14, 14, 7, 51))
        self.assertFalse(nisar_cambio._misma_pasada(self._item(base), otro_dia))

    def test_sin_fecha_compara_identidad(self):
        sin_fecha = type("_Item", (), {"datetime": None})()
        self.assertTrue(nisar_cambio._misma_pasada(sin_fecha, sin_fecha))
        self.assertFalse(nisar_cambio._misma_pasada(sin_fecha, type("_Item", (), {"datetime": None})()))


class EleccionDelProveedor(unittest.TestCase):
    """`auto` compara fecha, resolucion y nubes en la misma escala."""

    def test_los_10m_ganan_a_dos_dias_de_diferencia(self):
        # Sentinel-2 (10 m) a 2 dias contra HLS (30 m) del mismo dia.
        self.assertLess(
            nisar_cambio._puntaje(2, 0, 10),
            nisar_cambio._puntaje(0, 0, 30),
        )

    def test_los_30m_ganan_pasados_tres_dias(self):
        self.assertGreater(
            nisar_cambio._puntaje(3, 0, 10),
            nisar_cambio._puntaje(0, 0, 30),
        )

    def test_la_nubosidad_desempata_a_igual_resolucion(self):
        self.assertLess(
            nisar_cambio._puntaje(0, 5, 10),
            nisar_cambio._puntaje(0, 35, 10),
        )

    def test_dias_de_una_escena(self):
        item = type("_Item", (), {"datetime": datetime(2026, 11, 9, 14, 7)})()
        self.assertEqual(
            nisar_cambio._dias_de(item, datetime(2026, 11, 12).date()), 3.0
        )

    def test_sin_fecha_cuesta_infinito(self):
        sin_fecha = type("_Item", (), {"datetime": None})()
        self.assertEqual(
            nisar_cambio._dias_de(sin_fecha, datetime(2026, 11, 12).date()),
            float("inf"),
        )


class PasadaMasCompleta(unittest.TestCase):
    """El compuesto usa un solo dia: el que trae mas tiles de la caja."""

    def _item(self, dia, tile, nubes=0.0, segundo=0):
        item = type("_Item", (), {})()
        item.id = f"T20K{tile}"
        item.datetime = datetime.strptime(dia, "%Y-%m-%d") + timedelta(seconds=segundo)
        item.properties = {"eo:cloud_cover": nubes}
        return item

    def test_elige_la_pasada_con_mas_tiles_aunque_tenga_mas_nubes(self):
        # Caso real: 3 tiles del 09/11 + 1 del 04/11 con menos nubes, con los
        # desfasajes de adquisicion reales (decenas de segundos, no identicos).
        items = [
            self._item("2026-11-09", "QC", 0.0, segundo=0),
            self._item("2026-11-09", "QB", 0.0, segundo=37),
            self._item("2026-11-04", "PC", 1.1),
            self._item("2026-11-09", "PC", 1.2, segundo=81),
            self._item("2026-11-09", "PB", 3.6, segundo=112),
        ]
        elegidos = nisar_cambio._pasada_mas_completa(
            items, datetime(2026, 11, 16).date()
        )
        self.assertEqual(len(elegidos), 4)
        self.assertEqual({str(i.datetime)[:10] for i in elegidos}, {"2026-11-09"})
        self.assertEqual(
            sorted(i.id[-3:] for i in elegidos), ["KPB", "KPC", "KQB", "KQC"]
        )

    def test_a_igual_cantidad_prefiere_la_fecha_pedida(self):
        items = [
            self._item("2026-11-04", "PC", 0.5),
            self._item("2026-11-09", "QC", 2.0),
        ]
        elegidos = nisar_cambio._pasada_mas_completa(
            items, datetime(2026, 11, 9).date()
        )
        self.assertEqual(str(elegidos[0].datetime)[:10], "2026-11-09")

    def test_sin_items_devuelve_lo_recibido(self):
        self.assertEqual(nisar_cambio._pasada_mas_completa([], datetime(2026, 11, 9).date()), [])

    def test_item_sin_fecha_no_le_gana_a_la_fecha_pedida(self):
        sin_fecha = type("_Item", (), {})()
        sin_fecha.id = "SIN_FECHA"
        sin_fecha.datetime = None
        sin_fecha.properties = {"eo:cloud_cover": 0.0}
        con_fecha = self._item("2026-11-16", "QC", 5.0)
        elegidos = nisar_cambio._pasada_mas_completa(
            [sin_fecha, con_fecha], datetime(2026, 11, 16).date()
        )
        self.assertEqual([i.id for i in elegidos], ["T20KQC"])

    def test_misma_pasada_tolera_los_segundos_de_la_adquisicion(self):
        a = self._item("2026-11-09", "QC", segundo=0)
        b = self._item("2026-11-09", "QB", segundo=74)
        otro_dia = self._item("2026-11-14", "PC", segundo=0)
        self.assertTrue(nisar_cambio._misma_pasada(a, b))
        self.assertFalse(nisar_cambio._misma_pasada(a, otro_dia))

    def test_el_png_del_color_y_el_panel_salen_del_mismo_ancho(self):
        # Contrato real: las dos funciones de guardado, con el mismo px, tienen
        # que producir el mismo PNG. Si divergen, el barrido desalinea.
        import tempfile

        from PIL import Image

        rgb = np.zeros((1209, 1293, 3), dtype=np.uint8)
        px = nisar_cambio._px_panel(rgb.shape)
        with tempfile.TemporaryDirectory() as carpeta:
            panel = nisar_cambio._guardar_panel(Path(carpeta) / "panel.png", rgb, px)
            ancho_color, alto_color = nisar.guardar(
                rgb, Path(carpeta) / "color.png", ["linea"], 20.0, px, pie=False
            )
            with Image.open(panel) as imagen:
                ancho_panel, alto_panel = imagen.size
        self.assertEqual((ancho_panel, alto_panel), (ancho_color, alto_color))

    def test_px_panel_es_la_mitad_del_compuesto(self):
        for forma in ((1209, 1293), (2415, 2585), (400, 400)):
            self.assertEqual(
                nisar_cambio._px_panel(forma),
                max(1, nisar_cambio._px_compuesto(forma) // 2),
            )


class CoberturaDelPar(unittest.TestCase):
    """El proveedor se elige para el par: tiene que cubrir las dos fechas.

    En la corrida 2026-06-25 -> 2026-11-16 el "antes" elegia HLS L30 (a 1 dia y
    sin nubes) y el "despues" no tenia HLS: caia a Sentinel-2 y el par mezclaba
    30 m con 10 m, que es justo lo que el cambio quiere evitar.
    """

    ANTES = datetime(2026, 6, 25).date()
    ANTES_TXT = "2026-06-25"
    DESPUES_TXT = "2026-11-16"

    def _item(self, dia, nombre):
        item = type("_Item", (), {})()
        item.id = nombre
        item.datetime = datetime.strptime(dia, "%Y-%m-%d").replace(hour=14)
        item.properties = {"eo:cloud_cover": 0.0}
        return item

    def _proveedor(self, nombre, mpp, disponible=True):
        return (nombre, types.SimpleNamespace(DISPONIBLE=disponible), None, mpp)

    def _buscar(self, catalogo, llamadas):
        """`buscar` falso: el catalogo dice que fechas cubre cada proveedor."""

        def buscar(nombre, modulo, fecha, kwargs, maximo):
            llamadas.append((nombre, fecha.isoformat()))
            return list(catalogo.get((nombre, fecha.isoformat()), []))

        return buscar

    def test_el_que_no_cubre_la_pareja_se_descarta(self):
        # HLS gana el "antes" por puntaje, pero no tiene escena del "despues".
        catalogo = {
            ("hls_l30", self.ANTES_TXT): [self._item(self.ANTES_TXT, "hls-antes")],
            ("sentinel2", self.ANTES_TXT): [self._item("2026-06-30", "s2-antes")],
            ("sentinel2", self.DESPUES_TXT): [self._item("2026-11-20", "s2-despues")],
        }
        candidatos, motivos = nisar_cambio._candidatos_opticos(
            self.ANTES,
            [self._proveedor("sentinel2", 10.0), self._proveedor("hls_l30", 30.0)],
            self._buscar(catalogo, []),
            8,
            pareja=self.DESPUES_TXT,
        )
        self.assertEqual([c[1] for c in candidatos], ["sentinel2"])
        self.assertIn("hls_l30: no cubre 2026-11-16", motivos)
        # El compuesto sigue saliendo de la fecha pedida, no de la pareja.
        self.assertEqual([i.id for i in candidatos[0][4]], ["s2-antes"])

    def test_el_puntaje_suma_la_pareja(self):
        # HLS esta a 0 dias del "antes" y a 60 del "despues"; S2 a 3 en las dos.
        # Mirando solo el "antes", HLS gana; sumando la pareja, pierde.
        catalogo = {
            ("hls_l30", self.ANTES_TXT): [self._item(self.ANTES_TXT, "hls-antes")],
            ("hls_l30", self.DESPUES_TXT): [self._item("2026-08-24", "hls-despues")],
            ("sentinel2", self.ANTES_TXT): [self._item("2026-06-28", "s2-antes")],
            ("sentinel2", self.DESPUES_TXT): [self._item("2026-11-19", "s2-despues")],
        }
        candidatos, _ = nisar_cambio._candidatos_opticos(
            self.ANTES,
            [self._proveedor("hls_l30", 30.0), self._proveedor("sentinel2", 10.0)],
            self._buscar(catalogo, []),
            8,
            pareja=self.DESPUES_TXT,
        )
        self.assertEqual([c[1] for c in candidatos], ["sentinel2", "hls_l30"])
        self.assertAlmostEqual(
            candidatos[0][0],
            nisar_cambio._puntaje(3, 0, 10) + nisar_cambio._puntaje(3, 0, 10),
        )

    def test_sin_pareja_consulta_una_sola_fecha_y_respeta_el_puntaje(self):
        # Comportamiento anterior: el proveedor se elige solo por la fecha pedida.
        catalogo = {
            ("hls_l30", self.ANTES_TXT): [self._item(self.ANTES_TXT, "hls-antes")],
            ("sentinel2", self.ANTES_TXT): [self._item("2026-06-28", "s2-antes")],
            ("sentinel2", self.DESPUES_TXT): [self._item("2026-11-19", "s2-despues")],
        }
        llamadas = []
        candidatos, motivos = nisar_cambio._candidatos_opticos(
            self.ANTES,
            [self._proveedor("hls_l30", 30.0), self._proveedor("sentinel2", 10.0)],
            self._buscar(catalogo, llamadas),
            8,
        )
        self.assertEqual([c[1] for c in candidatos], ["hls_l30", "sentinel2"])
        self.assertEqual(
            sorted(llamadas),
            [("hls_l30", self.ANTES_TXT), ("sentinel2", self.ANTES_TXT)],
        )
        self.assertEqual(motivos, [])

    def test_reporta_dependencias_y_fechas_sin_items(self):
        # Los motivos que ya se imprimian siguen igual al extraer la seleccion.
        candidatos, motivos = nisar_cambio._candidatos_opticos(
            self.ANTES,
            [self._proveedor("sentinel2", 10.0, disponible=False), self._proveedor("hls_l30", 30.0)],
            self._buscar({}, []),
            8,
        )
        self.assertEqual(candidatos, [])
        self.assertEqual(
            motivos,
            ["sentinel2: faltan dependencias", "sin hls_l30 cerca de 2026-06-25"],
        )


@unittest.skipUnless(HAY_RASTERIO, "faltan rasterio/pystac-client")
class CacheVersionada(unittest.TestCase):
    """El arreglo de ventana cambio los pixeles: la cache vieja no se puede reusar."""

    def test_cambiar_la_version_cambia_la_clave(self):
        from affine import Affine

        argumentos = (
            (0.0, 0.0, 1.0, 1.0),
            (10, 10),
            Affine.identity(),
            "EPSG:32720",
            100,
            ("B04",),
            [],
        )
        clave = sentinel2._clave_cache(*argumentos)
        original = sentinel2.CACHE_VERSION
        try:
            sentinel2.CACHE_VERSION = original + 1
            otra = sentinel2._clave_cache(*argumentos)
        finally:
            sentinel2.CACHE_VERSION = original
        # La version entra en el hash: subirla es lo que invalida la cache en
        # disco de un compuesto calculado con la ventana sin recortar.
        self.assertNotEqual(clave, otra)
        self.assertGreaterEqual(original, 3)


class PerdidaNdviConBosque(unittest.TestCase):
    """La caida optica solo es perdida donde el radar declaro bosque.

    Caso real del par 2026-01-08 -> 2026-11-16 en el Este: soja con NDVI 0.7 y
    HV bajo en enero que en noviembre esta cosechada. El NDVI cae igual que un
    desmonte, pero el radar nunca vio bosque ahi.
    """

    def _marca(self, pre, post, bosque, ndvi_bosque=0.5, dndvi=0.3):
        return bool(
            nisar_cambio._perdida_ndvi(
                np.array([[pre]], dtype=float),
                np.array([[post]], dtype=float),
                np.array([[bosque]], dtype=bool),
                ndvi_bosque,
                dndvi,
            )[0, 0]
        )

    def test_un_cultivo_cosechado_no_es_perdida(self):
        self.assertFalse(self._marca(0.7, 0.3, False))

    def test_un_bosque_que_cae_si_es_perdida(self):
        self.assertTrue(self._marca(0.7, 0.3, True))

    def test_sin_caida_no_es_perdida(self):
        self.assertFalse(self._marca(0.7, 0.65, True))

    def test_nan_no_es_perdida(self):
        self.assertFalse(self._marca(float("nan"), 0.3, True))
        self.assertFalse(self._marca(0.7, float("nan"), True))


class PerdidaNdviLimites(unittest.TestCase):
    """Los bordes de `_perdida_ndvi` son inclusivos: `<=` y `>=`."""

    def _marca(self, pre, post, bosque, ndvi_bosque=0.5, dndvi=0.3):
        return bool(
            nisar_cambio._perdida_ndvi(
                np.array([[pre]], dtype=float),
                np.array([[post]], dtype=float),
                np.array([[bosque]], dtype=bool),
                ndvi_bosque,
                dndvi,
            )[0, 0]
        )

    def test_limite_dndvi_inclusivo(self):
        # El umbral se escribe como la misma resta del test: 0.5 - 0.7 no es
        # exacto en binario (-0.19999999999999996), y escribirlo como 0.2
        # perderia el borde por representacion, no por criterio.
        umbral = 0.7 - 0.5
        self.assertTrue(self._marca(0.7, 0.5, True, dndvi=umbral))
        self.assertFalse(self._marca(0.7, 0.5001, True, dndvi=umbral))

    def test_limite_ndvi_bosque_inclusivo(self):
        self.assertTrue(self._marca(0.5, 0.2, True))
        self.assertFalse(self._marca(0.4999, 0.2, True))


class UmbralCandidata(unittest.TestCase):
    """La candidata es una interseccion de mascaras: optica, sin radar, caida mayor."""

    def _candidata(self, pre, post, radar=False, perdida=True, umbral=0.30):
        return bool(
            nisar_cambio._es_candidata(
                np.array([[perdida]], dtype=bool),
                np.array([[radar]], dtype=bool),
                np.array([[pre]], dtype=float),
                np.array([[post]], dtype=float),
                umbral,
            )[0, 0]
        )

    def test_una_caida_menor_que_el_umbral_no_pinta(self):
        # 0.5 - 0.75 = -0.25 exacto en binario: cae por criterio, no por float.
        self.assertFalse(self._candidata(0.75, 0.5))

    def test_una_caida_mayor_sin_radar_pinta(self):
        self.assertTrue(self._candidata(0.75, 0.4))

    def test_con_radar_es_confirmada_no_candidata(self):
        self.assertFalse(self._candidata(0.75, 0.4, radar=True))

    def test_sin_perdida_optica_no_es_candidata(self):
        self.assertFalse(self._candidata(0.75, 0.4, perdida=False))


@unittest.skipUnless(HAY_RASTERIO, "faltan rasterio/pystac-client")
class OffsetReflectancia(unittest.TestCase):
    """El DN de L2A 04.00+ lleva +1000: sin restarlo el NDVI se comprime a 0."""

    def _item(self, properties):
        return types.SimpleNamespace(properties=properties)

    def test_baseline_04_lleva_offset(self):
        item = self._item({"s2:processing_baseline": "04.00"})
        self.assertEqual(sentinel2._offset_reflectancia(item), 1000.0)

    def test_baseline_vieja_no_lleva_offset(self):
        item = self._item({"s2:processing_baseline": "03.01"})
        self.assertEqual(sentinel2._offset_reflectancia(item), 0.0)

    def test_sin_baseline_asume_offset(self):
        # Sin el campo no se puede afirmar que sea vieja: L2A actual publica
        # 04.00, y asumir 0 dejaria la reflectancia corrida +0,1 sin aviso.
        self.assertEqual(sentinel2._offset_reflectancia(self._item({})), 1000.0)

    def test_el_ndvi_de_bosque_con_offset_da_lo_esperado(self):
        # Par de bosque denso en la escala L2A: rojo 0,02 y NIR 0,30, o sea
        # DN 1200 y 4000 con el offset de 1000. Sobre DN crudo el NDVI sale
        # 0,538; restando el offset sale 0,875. Ese corrimiento es el que hacia
        # que --ndvi-bosque 0.5 y --dndvi 0.2 no significaran lo que dice su ayuda.
        rojo = np.array([[1200.0]], dtype=np.float32)
        nir = np.array([[4000.0]], dtype=np.float32)
        crudo = float(optico.ndvi(rojo, nir)[0, 0])
        con_offset = float(optico.ndvi(rojo - 1000.0, nir - 1000.0)[0, 0])
        self.assertAlmostEqual(crudo, 0.538, places=3)
        self.assertAlmostEqual(con_offset, 0.875, places=3)
        self.assertGreater(con_offset, crudo)


if __name__ == "__main__":
    unittest.main()
