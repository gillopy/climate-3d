"""Kit compartido para escenas NISAR GCOV.

Abre el HDF5, recorta una caja en la grilla nativa de la escena, aplica la mascara
de la escena y deja los datos en potencia lineal (que es como vienen). Los
productos (`nisar_rvi.py`, `nisar_cambio.py`, `poster_nisar.py`) solo eligen la
cuenta y la paleta: leer, recortar, orientar y guardar vive aca.

Nada de esto reproyecta a lat/lon: el recorte se queda en la UTM de la escena,
que es la grilla que tiene el dato y la que mantiene el pixel cuadrado.
"""
from __future__ import annotations

import json
import math
import re
import warnings
from dataclasses import dataclass
from pathlib import Path

import h5py
import matplotlib
import numpy as np
from matplotlib import font_manager
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

#: Nombres de dataset por polarizacion. El spec usa HHHH/HVHV; algunos productos
#: de ejemplo usan HH/HV. Se aceptan las dos formas.
CAPAS = {
    "HH": ("HHHH", "HH"),
    "HV": ("HVHV", "HV"),
    "VV": ("VVVV", "VV"),
    "VH": ("VHVH", "VH"),
}

FONDO = (11, 12, 13)
TINTA = (208, 214, 224)
TENUE = (124, 129, 138)


@dataclass
class Recorte:
    """Una ventana de una capa, ya recortada, en potencia lineal."""

    datos: np.ndarray
    xs: np.ndarray
    ys: np.ndarray
    epsg: int
    escena: str
    paso: int
    filas: int
    columnas: int
    validez: np.ndarray | None = None
    looks_mediana: float = float("nan")

    @property
    def x0(self) -> float:
        return float(min(self.xs[0], self.xs[-1]))

    @property
    def x1(self) -> float:
        return float(max(self.xs[0], self.xs[-1]))

    @property
    def y0(self) -> float:
        return float(min(self.ys[0], self.ys[-1]))

    @property
    def y1(self) -> float:
        return float(max(self.ys[0], self.ys[-1]))

    @property
    def metros_por_px(self) -> float:
        return abs(self.x1 - self.x0) / max(1, self.columnas - 1)


def caja(texto: str) -> tuple[float, float, float, float]:
    try:
        oeste, sur, este, norte = [float(v) for v in str(texto).split(",")]
    except (AttributeError, ValueError) as exc:
        raise SystemExit("La caja debe ser oeste,sur,este,norte") from exc
    if not (-180 <= oeste < este <= 180 and -90 <= sur < norte <= 90):
        raise SystemExit("La caja esta fuera de rango o invertida")
    return oeste, sur, este, norte


def fecha_granulo(nombre: str) -> str:
    """``..._20261029T214921_...`` -> ``2026-10-29 21:49 UTC``."""
    encontrado = re.search(r"(\d{8})T(\d{6})", nombre)
    if not encontrado:
        return ""
    dia, hora = encontrado.groups()
    return f"{dia[:4]}-{dia[4:6]}-{dia[6:]} {hora[:2]}:{hora[2:4]} UTC"


def fecha_orden(nombre: str) -> str:
    """``..._20261029T214921_...`` -> ``20261029T214921`` (para ordenar)."""
    encontrado = re.search(r"(\d{8})T(\d{6})", nombre)
    return "".join(encontrado.groups()) if encontrado else ""


#: Niveles de madurez que publica la mision. El nombre de la coleccion BETA o
#: PROVISIONAL lo dice; la VALIDATED no lleva etiqueta (`NISAR_L2_GCOV_V1`).
MADURECES = ("BETA", "PROVISIONAL", "VALIDATED", "DESCONOCIDA")


def madurez(coleccion: str | Path) -> str:
    """Madurez de una coleccion NISAR, leida del nombre de la carpeta.

    Mezclar madureces en un mismo par o serie puede producir un salto de
    procesamiento que se ve igual que un cambio en el terreno: la guia de
    usuario lo advierte y por eso el producto lo mide y lo informa.
    """
    nombre = str(coleccion).upper()
    if "PROVISIONAL" in nombre:
        return "PROVISIONAL"
    if "BETA" in nombre:
        return "BETA"
    if re.search(r"_V\d+$", nombre):
        return "VALIDATED"
    return "DESCONOCIDA"


#: Version de procesamiento (CRID) en el nombre del granulo: `_P05036_`.
_PATRON_CRID = re.compile(r"_P(\d{5})_")


def crid(nombre: str | Path) -> str:
    """Version de procesamiento del granulo: ``..._P05036_...`` -> ``P05036``.

    Mezclar CRID en un par o serie cambia la calibracion radiometrica: el par
    P05023 -> P05036 viene ~3,3 dB mas oscuro en HH y HV, parejo en toda la
    caja, y se ve igual que un cambio de terreno. Un umbral fijo de perdida
    terminaria midiendo el reprocesamiento, por eso el producto lo mide y lo
    informa. Sin el sufijo devuelve cadena vacia, nunca una version inventada.
    """
    encontrado = _PATRON_CRID.search(Path(str(nombre)).stem)
    return f"P{encontrado.group(1)}" if encontrado else ""


#: Bits de "enfocado" de `inputDataExceptionMask`, por polarización.
BITS_FOCO = {
    "HH": 256,
    "HV": 512,
    "VH": 1024,
    "VV": 2048,
    "LH": 4096,
    "LV": 8192,
    "RH": 16384,
    "RV": 32768,
}

#: Bit de anomalía: sample slip de qFSP-H1.
BIT_SAMPLE_SLIP = 2


def mascara_valida(
    mascara: np.ndarray,
    excepcion: np.ndarray | None = None,
    looks: np.ndarray | None = None,
    looks_min: float = 0.0,
    pols: list[str] | tuple[str, ...] | None = None,
) -> np.ndarray:
    """Validez de un recorte GCOV a partir de las capas de control.

    - `mask`: numero de subswath; 255 es relleno y 0 no es un subswath valido,
      asi que solo 1..254 cuenta (la descripcion del dataset lo dice).
    - `inputDataExceptionMask`: es un OR de bits, no un contador. El bit 2 es
      sample slip (defecto) y los bits 256/512/1024/... son **indicadores de
      foco**: encendidos significan datos completamente enfocados, o sea
      buenos. Los productos viejos (P05023) solo traen 0/2; los nuevos
      (P05036) traen 768 = HH+HV enfocados para casi todo el cuadro. Tratar
      cualquier valor distinto de cero como defecto descartaba el 100 % de esas
      escenas. Si `pols` viene, se exigen los bits de esas polarizaciones.
    - `numberOfLooks`: miradas promediadas por pixe. Bajo `looks_min` el valor es
      interpolacion, no medicion. NaN se descarta.
    """
    valida = (np.asarray(mascara) > 0) & (np.asarray(mascara) < 255)
    if excepcion is not None:
        excepcion = np.asarray(excepcion).astype(np.uint32, copy=False)
        valida &= (excepcion & BIT_SAMPLE_SLIP) == 0
        # El relleno es 65535 (todos los bits), que ya cae por sample slip; se
        # deja explícito por si cambia el código del fill.
        valida &= excepcion != np.uint32(65535)
        bits = [BITS_FOCO[pol.upper()] for pol in (pols or []) if pol.upper() in BITS_FOCO]
        if bits:
            requerido = np.uint32(0)
            for bit in bits:
                requerido |= np.uint32(bit)
            con_foco = excepcion >= np.uint32(256)
            if bool(con_foco.any()):
                valida &= (~con_foco) | ((excepcion & requerido) == requerido)
    if looks is not None:
        looks = np.asarray(looks, dtype=np.float32)
        with np.errstate(invalid="ignore"):
            valida &= np.isfinite(looks) & (looks >= float(looks_min))
    return valida


_PATRON_PAR = re.compile(r"_\d{3}_(\d{3})_([AD])_(\d{3})_")


def par_track_frame(nombre: str) -> tuple[int, int] | None:
    """Track/frame desde el nombre del granulo: ``_029_031_A_165_`` -> (31, 165).

    Se lee del nombre y no del HDF5 para poder recorrer una carpeta sin abrir
    escenas de varios GB. Es el mismo patron que usa ``nisar_serie.py``.
    """
    encontrado = _PATRON_PAR.search(nombre)
    if not encontrado:
        return None
    return int(encontrado.group(1)), int(encontrado.group(3))


def escenas_posteriores(despues: str | Path, maximo: int = 1) -> list[Path]:
    """Escenas del mismo track/frame posteriores a ``despues``, en orden.

    Solo mira la carpeta de ``despues`` (la coleccion): una confirmacion
    temporal tiene que ser de la misma version de procesamiento. Devuelve como
    mucho ``maximo``; la lista vacia significa que no hay con que confirmar.
    """
    ruta = Path(despues)
    if maximo <= 0:
        return []
    par = par_track_frame(ruta.stem)
    limite = fecha_orden(ruta.stem)
    if par is None or not limite:
        return []
    posteriores = [
        candidata
        for candidata in ruta.parent.glob("*.h5")
        if candidata.is_file()
        and candidata != ruta
        and par_track_frame(candidata.stem) == par
        and fecha_orden(candidata.stem) > limite
    ]
    posteriores.sort(key=lambda candidata: fecha_orden(candidata.stem))
    return posteriores[:maximo]


def escenas_anteriores(antes: str | Path, maximo: int = 1) -> list[Path]:
    """Escenas del mismo track/frame anteriores a ``antes``, la mas reciente primero.

    Es el espejo de ``escenas_posteriores`` para armar un baseline temporal: solo
    mira la carpeta de ``antes`` (la coleccion), porque un baseline tiene que ser
    de la misma version de procesamiento. Devuelve como mucho ``maximo``; la
    lista vacia significa que no hay con que extender el par.
    """
    ruta = Path(antes)
    if maximo <= 0:
        return []
    par = par_track_frame(ruta.stem)
    limite = fecha_orden(ruta.stem)
    if par is None or not limite:
        return []
    anteriores = [
        candidata
        for candidata in ruta.parent.glob("*.h5")
        if candidata.is_file()
        and candidata != ruta
        and par_track_frame(candidata.stem) == par
        and fecha_orden(candidata.stem) < limite
    ]
    anteriores.sort(key=lambda candidata: fecha_orden(candidata.stem), reverse=True)
    return anteriores[:maximo]


def _epsg(grupo: h5py.Group) -> int:
    if "projection" not in grupo:
        raise SystemExit("El GCOV no trae el dataset projection.")
    proyeccion = grupo["projection"]
    epsg = proyeccion.attrs.get("epsg_code")
    if epsg is None:
        epsg = proyeccion[()]
    if isinstance(epsg, bytes):
        epsg = epsg.decode()
    if isinstance(epsg, str):
        epsg = epsg.split(":")[-1]
    try:
        return int(np.ravel(epsg)[0])
    except (TypeError, ValueError) as exc:
        raise SystemExit(f"No pude leer el EPSG de la escena: {epsg!r}") from exc


def _polarizaciones(grupo: h5py.Group) -> list[str]:
    salida: list[str] = []
    if "listOfPolarizations" in grupo:
        crudo = grupo["listOfPolarizations"][()]
        for valor in np.ravel(crudo):
            texto = valor.decode() if isinstance(valor, bytes) else str(valor)
            texto = texto.strip().upper()
            if texto in CAPAS and texto not in salida:
                salida.append(texto)
        if salida:
            return salida
    claves = set(grupo.keys())
    for pol, candidatos in CAPAS.items():
        if any(nombre in claves for nombre in candidatos):
            salida.append(pol)
    return salida


def _ventana(coords: np.ndarray, bajo: float, alto: float) -> tuple[int, int] | None:
    dentro = (coords >= bajo) & (coords <= alto)
    indices = np.flatnonzero(dentro)
    if indices.size == 0:
        return None
    return int(indices[0]), int(indices[-1]) + 1


class Escena:
    """Una escena GCOV abierta. Usar como context manager."""

    def __init__(self, ruta: str | Path) -> None:
        self.ruta = Path(ruta)
        if not self.ruta.is_file():
            raise SystemExit(f"No existe la escena: {self.ruta}")
        self._f = h5py.File(self.ruta, "r")
        base = self._f.get("/science/LSAR/GCOV/grids")
        if base is None:
            self._f.close()
            raise SystemExit("El HDF5 no tiene /science/LSAR/GCOV/grids; no es un GCOV.")
        bandas = [nombre for nombre in base if nombre.startswith("frequency")]
        if not bandas:
            self._f.close()
            raise SystemExit("El GCOV no declara frequencyA/frequencyB.")
        self.banda = "frequencyA" if "frequencyA" in bandas else sorted(bandas)[0]
        self.grupo = base[self.banda]
        self.epsg = _epsg(self.grupo)
        self.pols = _polarizaciones(self.grupo)
        self.x = np.asarray(self.grupo["xCoordinates"][()], dtype=np.float64).ravel()
        self.y = np.asarray(self.grupo["yCoordinates"][()], dtype=np.float64).ravel()
        if self.x.size < 2 or self.y.size < 2:
            self._f.close()
            raise SystemExit("Las coordenadas de la grilla estan vacias.")
        self.fecha = fecha_granulo(self.ruta.stem)
        self.track = self._ident("trackNumber")
        self.frame = self._ident("frameNumber")

    def _ident(self, clave: str) -> int | None:
        ruta = f"/science/LSAR/identification/{clave}"
        if ruta not in self._f:
            return None
        valor = self._f[ruta][()]
        if isinstance(valor, bytes):
            valor = valor.decode()
        try:
            return int(valor)
        except (TypeError, ValueError):
            return None

    @property
    def madurez(self) -> str:
        """Madurez de la coleccion (BETA / PROVISIONAL / VALIDATED)."""
        return madurez(self.ruta.parent.name)

    @property
    def crid(self) -> str:
        """Version de procesamiento (CRID) del granulo abierto."""
        return crid(self.ruta.stem)

    def __enter__(self) -> "Escena":
        return self

    def __exit__(self, *_) -> None:
        self.cerrar()

    def cerrar(self) -> None:
        """Cierra el archivo; llamarlo dos veces no rompe nada."""
        archivo = getattr(self, "_f", None)
        if archivo is not None:
            archivo.close()

    def capa(self, pol: str) -> h5py.Dataset:
        for nombre in CAPAS.get(pol, ()):
            if nombre in self.grupo:
                return self.grupo[nombre]
        raise SystemExit(
            f"La escena no tiene {pol}; tiene {', '.join(self.pols) or 'ninguna'}."
        )

    def recortar(self, pol: str, bbox: str, px: int = 2400, looks_min: float = 0.0) -> Recorte:
        """Recorta `bbox` (lon/lat) en la grilla de la escena, con mascara."""
        oeste, sur, este, norte = caja(bbox)
        transformador = Transformer.from_crs("EPSG:4326", f"EPSG:{self.epsg}", always_xy=True)
        try:
            x_min, y_min, x_max, y_max = transformador.transform_bounds(
                oeste, sur, este, norte, densify_pts=21
            )
        except Exception as exc:  # noqa: BLE001 - pyproj cambia el tipo
            raise SystemExit(f"No pude proyectar la caja a EPSG:{self.epsg}: {exc}") from exc

        ventana_x = _ventana(self.x, x_min, x_max)
        ventana_y = _ventana(self.y, y_min, y_max)
        if ventana_x is None or ventana_y is None:
            raise SystemExit("La caja no intersecta esta escena.")
        c0, c1 = ventana_x
        r0, r1 = ventana_y

        # La caja se recorta a lo que cae dentro. Si queda mucho afuera, el
        # resultado sale vacio y el error aparece lejos, asi que se avisa aca.
        pedido = max(1e-9, (x_max - x_min) * (y_max - y_min))
        cubierto = abs(float(self.x[c1 - 1] - self.x[c0])) * abs(
            float(self.y[r0] - self.y[r1 - 1])
        )
        fraccion = cubierto / pedido
        if fraccion < 0.95:
            print(
                f"aviso: la caja cae {100.0 * fraccion:.0f}% dentro de esta escena; "
                "el resto queda afuera y se descarta."
            )

        alto, ancho = r1 - r0, c1 - c0
        tope = max(1, int(px * 1.5))
        paso = max(1, int(math.ceil(max(alto, ancho) / tope)))
        datos = np.asarray(self.capa(pol)[r0:r1:paso, c0:c1:paso], dtype=np.float32)

        ventana = (slice(r0, r1, paso), slice(c0, c1, paso))
        mascara = (
            np.asarray(self.grupo["mask"][ventana])
            if "mask" in self.grupo
            else np.ones(datos.shape, dtype=np.uint8)
        )
        excepcion = (
            np.asarray(self.grupo["inputDataExceptionMask"][ventana])
            if "inputDataExceptionMask" in self.grupo
            else None
        )
        looks = (
            np.asarray(self.grupo["numberOfLooks"][ventana], dtype=np.float32)
            if "numberOfLooks" in self.grupo
            else None
        )
        validez = mascara_valida(mascara, excepcion, looks, looks_min, self.pols)
        datos = np.where(validez, datos, np.nan)

        xs = self.x[c0:c1:paso]
        ys = self.y[r0:r1:paso]
        looks_mediana = (
            float(np.nanmedian(looks[validez])) if looks is not None and validez.any()
            else float("nan")
        )
        return Recorte(
            datos=datos,
            xs=xs,
            ys=ys,
            epsg=self.epsg,
            escena=self.ruta.stem,
            paso=paso,
            filas=int(datos.shape[0]),
            columnas=int(datos.shape[1]),
            validez=validez,
            looks_mediana=looks_mediana,
        )


def _paso_grilla(coords: np.ndarray) -> float:
    """Espaciado nativo regular de una coordenada (mediana de diferencias)."""
    coords = np.asarray(coords, dtype=np.float64).ravel()
    if coords.size < 2:
        return 0.0
    muestra = coords[: min(coords.size, 2000)]
    return float(np.median(np.abs(np.diff(muestra))))


def _tramo_eje(
    lat0: int,
    signo: int,
    nativo: int,
    objetivo_inicio: int,
    objetivo_paso: int,
    objetivo_total: int,
) -> dict | None:
    """Índices del eje en una escena que caen en la grilla objetivo del mosaico.

    ``lat0`` es el índice de la grilla común del píxel 0 de la escena y
    ``signo`` (+1/-1) cómo avanza ese índice al avanzar el índice nativo.
    Devuelve el slice sobre el HDF5 (siempre con paso positivo), si hay que
    invertir el arreglo leído y el bloque que ocupa en la salida.
    """
    if signo > 0:
        base = objetivo_inicio - lat0
        kmin = max(0, int(math.ceil(-base / objetivo_paso)))
        kmax = min(
            objetivo_total - 1,
            int(math.floor((nativo - 1 - base) / objetivo_paso)),
        )
        if kmin > kmax:
            return None
        j0 = base + kmin * objetivo_paso
        cuenta = kmax - kmin + 1
        return {
            "slice": slice(j0, j0 + (cuenta - 1) * objetivo_paso + 1, objetivo_paso),
            "invertir": False,
            "out0": kmin,
            "cuenta": cuenta,
        }
    base = lat0 - objetivo_inicio
    kmin = max(0, int(math.ceil((base - (nativo - 1)) / objetivo_paso)))
    kmax = min(objetivo_total - 1, int(math.floor(base / objetivo_paso)))
    if kmin > kmax:
        return None
    jmin = base - kmax * objetivo_paso
    cuenta = kmax - kmin + 1
    return {
        "slice": slice(jmin, jmin + (cuenta - 1) * objetivo_paso + 1, objetivo_paso),
        "invertir": True,
        "out0": kmin,
        "cuenta": cuenta,
    }


class Mosaico:
    """Varias escenas GCOV de la misma pasada como una sola grilla.

    NISAR parte cada pasada en frames a lo largo de la órbita. Cuando la caja
    cruza el borde de dos frames, este lector abre todas las escenas y devuelve
    un único ``Recorte`` en la grilla UTM común (donde se solapan promedia la
    potencia válida de cada escena). Usar como context manager, igual que
    ``Escena``: los productos llaman a ``recortar`` sin saber cuántas hay.
    """

    def __init__(self, rutas: list[str | Path]) -> None:
        self.escenas = [Escena(ruta) for ruta in rutas]
        if not self.escenas:
            raise SystemExit("No hay escenas NISAR para unir.")
        base = self.escenas[0]
        self.ruta = base.ruta
        self.epsg = base.epsg
        self.pols = list(base.pols)
        self.fecha = base.fecha
        self.track = base.track
        self.frame = base.frame
        self.banda = base.banda
        self.grupo = base.grupo
        self.x = base.x
        self.y = base.y
        self.escenas_ids = [escena.ruta.stem for escena in self.escenas]

    @property
    def madurez(self) -> str:
        return self.escenas[0].madurez

    @property
    def crid(self) -> str:
        return self.escenas[0].crid

    def __enter__(self) -> "Mosaico":
        return self

    def __exit__(self, *_) -> None:
        self.cerrar()

    def cerrar(self) -> None:
        for escena in self.escenas:
            escena.cerrar()

    def capa(self, pol: str):
        return self.escenas[0].capa(pol)

    def recortar(
        self, pol: str, bbox: str, px: int = 2400, looks_min: float = 0.0
    ) -> Recorte:
        """Recorta la caja en la unión de las escenas, sobre una grilla común."""
        oeste, sur, este, norte = caja(bbox)
        base = self.escenas[0]
        transformador = Transformer.from_crs(
            "EPSG:4326", f"EPSG:{self.epsg}", always_xy=True
        )
        try:
            bx0, by0, bx1, by1 = transformador.transform_bounds(
                oeste, sur, este, norte, densify_pts=21
            )
        except Exception as exc:  # noqa: BLE001 - pyproj cambia el tipo
            raise SystemExit(
                f"No pude proyectar la caja a EPSG:{self.epsg}: {exc}"
            ) from exc

        dx = _paso_grilla(base.x)
        dy = _paso_grilla(base.y)
        if dx <= 0 or dy <= 0:
            raise SystemExit("Las coordenadas de la grilla estan vacias.")
        ax = float(np.min(base.x))
        ay = float(np.max(base.y))

        cubiertas = []
        for escena in self.escenas:
            if escena.epsg != self.epsg:
                print(
                    f"aviso: {escena.ruta.name} esta en EPSG:{escena.epsg} y no se "
                    f"une al mosaico EPSG:{self.epsg}"
                )
                continue
            edx = _paso_grilla(escena.x)
            edy = _paso_grilla(escena.y)
            if (
                abs(edx - dx) > 0.05 * max(dx, 1e-9)
                or abs(edy - dy) > 0.05 * max(dy, 1e-9)
            ):
                print(
                    f"aviso: {escena.ruta.name} tiene otro espaciado "
                    f"({edx:g}/{edy:g} m) y no se une al mosaico ({dx:g}/{dy:g} m)"
                )
                continue
            ix0 = max(bx0, float(np.min(escena.x)))
            ix1 = min(bx1, float(np.max(escena.x)))
            iy0 = max(by0, float(np.min(escena.y)))
            iy1 = min(by1, float(np.max(escena.y)))
            if ix0 > ix1 or iy0 > iy1:
                continue
            cubiertas.append((escena, ix0, iy0, ix1, iy1))

        if not cubiertas:
            raise SystemExit("La caja no intersecta ninguna de las escenas.")

        ux0 = min(item[1] for item in cubiertas)
        uy0 = min(item[2] for item in cubiertas)
        ux1 = max(item[3] for item in cubiertas)
        uy1 = max(item[4] for item in cubiertas)
        c0 = int(math.ceil((ux0 - ax) / dx - 1e-6))
        c1 = int(math.floor((ux1 - ax) / dx + 1e-6))
        r0 = int(math.ceil((ay - uy1) / dy - 1e-6))
        r1 = int(math.floor((ay - uy0) / dy + 1e-6))
        if c1 < c0 or r1 < r0:
            raise SystemExit("La caja no intersecta ninguna de las escenas.")

        alto_full = r1 - r0 + 1
        ancho_full = c1 - c0 + 1
        tope = max(1, int(px * 1.5))
        paso = max(1, int(math.ceil(max(alto_full, ancho_full) / tope)))
        filas = np.arange(r0, r1 + 1, paso)
        cols = np.arange(c0, c1 + 1, paso)
        xs = ax + cols * dx
        ys = ay - filas * dy
        forma = (len(filas), len(cols))
        suma = np.zeros(forma, dtype=np.float64)
        cuenta = np.zeros(forma, dtype=np.float64)
        validez_total = np.zeros(forma, dtype=bool)
        looks_validos: list[float] = []

        usadas: list[str] = []
        for escena, *_ in cubiertas:
            if pol not in escena.pols:
                continue
            x_lat0 = round((float(escena.x[0]) - ax) / dx)
            signo_x = 1 if float(escena.x[-1]) >= float(escena.x[0]) else -1
            tramo_x = _tramo_eje(
                x_lat0, signo_x, len(escena.x), c0, paso, len(cols)
            )
            y_lat0 = round((ay - float(escena.y[0])) / dy)
            signo_y = 1 if float(escena.y[-1]) <= float(escena.y[0]) else -1
            tramo_y = _tramo_eje(
                y_lat0, signo_y, len(escena.y), r0, paso, len(filas)
            )
            if tramo_x is None or tramo_y is None:
                continue
            sy = tramo_y["slice"]
            sx = tramo_x["slice"]
            datos = np.asarray(escena.capa(pol)[sy, sx], dtype=np.float32)
            grupo = escena.grupo
            mascara = (
                np.asarray(grupo["mask"][sy, sx])
                if "mask" in grupo
                else np.ones(datos.shape, dtype=np.uint8)
            )
            excepcion = (
                np.asarray(grupo["inputDataExceptionMask"][sy, sx])
                if "inputDataExceptionMask" in grupo
                else None
            )
            looks = (
                np.asarray(grupo["numberOfLooks"][sy, sx], dtype=np.float32)
                if "numberOfLooks" in grupo
                else None
            )
            if tramo_y["invertir"]:
                datos = np.flip(datos, axis=0)
                mascara = np.flip(mascara, axis=0)
                if excepcion is not None:
                    excepcion = np.flip(excepcion, axis=0)
                if looks is not None:
                    looks = np.flip(looks, axis=0)
            if tramo_x["invertir"]:
                datos = np.flip(datos, axis=1)
                mascara = np.flip(mascara, axis=1)
                if excepcion is not None:
                    excepcion = np.flip(excepcion, axis=1)
                if looks is not None:
                    looks = np.flip(looks, axis=1)
            val = mascara_valida(
                mascara, excepcion, looks, looks_min, escena.pols
            )
            datos = np.where(val, datos, np.nan)
            oy0 = tramo_y["out0"]
            ox0 = tramo_x["out0"]
            sub = (slice(oy0, oy0 + tramo_y["cuenta"]),
                   slice(ox0, ox0 + tramo_x["cuenta"]))
            if datos.shape != (tramo_y["cuenta"], tramo_x["cuenta"]):
                print(
                    f"aviso: {escena.ruta.name} no alinea con la grilla del "
                    "mosaico y se omite en esta caja"
                )
                continue
            suma[sub] += np.where(val, datos, 0.0)
            cuenta[sub] += val
            validez_total[sub] |= val
            if looks is not None and val.any():
                mediana = float(np.nanmedian(looks[val]))
                if np.isfinite(mediana):
                    looks_validos.append(mediana)
            usadas.append(escena.ruta.stem)

        if not usadas:
            raise SystemExit(
                "Ninguna escena del mosaico tiene la polarizacion "
                f"{pol} sobre la caja."
            )
        datos = np.full(forma, np.nan, dtype=np.float32)
        with np.errstate(invalid="ignore", divide="ignore"):
            np.divide(suma, cuenta, out=datos, where=cuenta > 0)

        pedido = max(1e-9, (bx1 - bx0) * (by1 - by0))
        cubierto = max(0.0, float(xs[-1] - xs[0])) * max(0.0, float(ys[0] - ys[-1]))
        fraccion = cubierto / pedido
        if fraccion < 0.95:
            print(
                f"aviso: la caja cae {100.0 * fraccion:.0f}% dentro de las "
                "escenas unidas; el resto queda afuera y se descarta."
            )
        if len(usadas) > 1:
            print(f"mosaico de {len(usadas)} escenas: {', '.join(usadas)}")
        return Recorte(
            datos=datos,
            xs=xs,
            ys=ys,
            epsg=self.epsg,
            escena=f"{usadas[0]}+{len(usadas) - 1}" if len(usadas) > 1 else usadas[0],
            paso=paso,
            filas=forma[0],
            columnas=forma[1],
            validez=validez_total,
            looks_mediana=(
                float(np.nanmedian(looks_validos)) if looks_validos else float("nan")
            ),
        )


def abrir(rutas: str | Path | list[str | Path]) -> Escena | Mosaico:
    """Abre una escena (o varias unidas) con la misma interfaz de ``Escena``."""
    if isinstance(rutas, (str, Path)):
        lista = [Path(rutas)]
    else:
        lista = [Path(ruta) for ruta in rutas if ruta]
    if not lista:
        raise SystemExit("No hay escena NISAR para abrir.")
    if len(lista) == 1:
        return Escena(lista[0])
    return Mosaico(lista)


def compatibles(a: Recorte, b: Recorte) -> bool:
    """True si dos recortes comparten forma y extensión (misma grilla)."""
    if a.datos.shape != b.datos.shape:
        return False
    # Mismo track/frame = misma grilla exacta; 1/4 de píxel es margen de sobra.
    tolerancia = max(a.metros_por_px, b.metros_por_px, 1.0) * 0.25
    return all(
        abs(uno - otro) <= tolerancia
        for uno, otro in ((a.x0, b.x0), (a.x1, b.x1), (a.y0, b.y0), (a.y1, b.y1))
    )


def hectareas(pixeles: int, mpp_x: float, mpp_y: float) -> float:
    return pixeles * mpp_x * mpp_y / 10000.0


def orientar(recorte: Recorte) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Devuelve (datos, xs, ys) con oeste->este y norte->sur."""
    datos = recorte.datos
    xs = recorte.xs
    ys = recorte.ys
    if xs[0] > xs[-1]:
        datos = np.flip(datos, axis=1)
        xs = xs[::-1]
    if ys[0] < ys[-1]:
        datos = np.flip(datos, axis=0)
        ys = ys[::-1]
    return datos, xs, ys


def a_db(potencia: np.ndarray) -> np.ndarray:
    datos = np.asarray(potencia, dtype=np.float32)
    valido = np.isfinite(datos) & (datos > 0)
    salida = np.full(datos.shape, np.nan, dtype=np.float32)
    np.log10(datos, out=salida, where=valido)
    salida *= 10.0
    return salida


def corrimiento_db(delta: np.ndarray, valido: np.ndarray | None = None) -> float:
    """Corrimiento radiometrico global entre dos fechas, en dB.

    Dos pasadas del mismo track/frame no salen con el mismo nivel absoluto:
    calibracion, humedad del suelo y version de procesamiento mueven el
    histograma entero varios dB. Si eso no se resta, un umbral fijo de perdida
    termina midiendo el offset del par y no la deforestacion: en la caja del
    Este el par 2026-06-28 -> 2026-08-27 venia 3,7 dB mas oscuro y el detector
    pintaba el 37 % del area como perdida.

    La mediana sobre los pixeles validos es robusta mientras la mayor parte de
    la caja no cambie, que es el supuesto normal de una comparacion corta.
    """
    if delta.size == 0:
        return 0.0
    muestra = delta if valido is None else delta[valido & np.isfinite(delta)]
    muestra = np.asarray(muestra)
    muestra = muestra[np.isfinite(muestra)]
    if muestra.size == 0:
        return 0.0
    return float(np.median(muestra))


def mayoria3(mascara: np.ndarray) -> np.ndarray:
    """True si al menos 5 de los 9 pixeles del entorno son True.

    Sirve para no contar pixeles aislados de cambio como pérdida.
    """
    m = np.asarray(mascara).astype(np.uint8)
    if m.size == 0:
        return np.asarray(mascara, dtype=bool)
    relleno = np.pad(m, 1)
    suma = np.zeros_like(m, dtype=np.uint8)
    for dy in range(3):
        for dx in range(3):
            suma += relleno[dy : dy + m.shape[0], dx : dx + m.shape[1]]
    return suma >= 5


def dilatar(mascara: np.ndarray, radio: int = 1) -> np.ndarray:
    """True donde hay un pixel True a ``radio`` o menos (dilatacion cuadrada).

    Conecta detecciones de dos sensores cuya geolocalizacion difiere unos
    pixeles: una corroboracion no debe exigir coincidencia pixel-exacta.
    """
    m = np.asarray(mascara).astype(np.uint8)
    radio = max(0, int(radio))
    if m.size == 0 or radio == 0:
        return m > 0
    ventana = 2 * radio + 1
    relleno = np.pad(m, radio)
    suma = np.zeros(m.shape, dtype=np.int32)
    for dy in range(ventana):
        for dx in range(ventana):
            suma += relleno[dy : dy + m.shape[0], dx : dx + m.shape[1]]
    return suma > 0


def filtrar_mmu(mascara: np.ndarray, minimo: int) -> np.ndarray:
    """Deja solo las componentes conexas (8 vecinos) de al menos ``minimo`` px.

    Es la unidad minima de mapeo: un desmonte real es un bloque, no pixeles
    sueltos. Sin scipy: recorrido en profundidad iterativo sobre el array plano.
    """
    m = np.asarray(mascara, dtype=bool)
    if minimo <= 1 or not m.any():
        return m
    alto, ancho = m.shape
    plano = m.ravel()
    vistos = np.zeros(plano.shape, dtype=bool)
    salida = np.zeros(plano.shape, dtype=bool)
    for inicio in np.flatnonzero(plano):
        origen = int(inicio)
        if vistos[origen]:
            continue
        vistos[origen] = True
        pila = [origen]
        componentes: list[int] = []
        while pila:
            indice = pila.pop()
            componentes.append(indice)
            fila, columna = divmod(indice, ancho)
            for df in (-1, 0, 1):
                nueva_fila = fila + df
                if nueva_fila < 0 or nueva_fila >= alto:
                    continue
                base = nueva_fila * ancho
                for dc in (-1, 0, 1):
                    nueva_columna = columna + dc
                    if nueva_columna < 0 or nueva_columna >= ancho:
                        continue
                    vecino = base + nueva_columna
                    if plano[vecino] and not vistos[vecino]:
                        vistos[vecino] = True
                        pila.append(vecino)
        if len(componentes) >= minimo:
            salida[componentes] = True
    return salida.reshape(alto, ancho)


def rvi(hh: np.ndarray, hv: np.ndarray) -> np.ndarray:
    """RVI dual-pol (notebook de Sentinel-1) adaptado a HH/HV en potencia."""
    hh = np.asarray(hh, dtype=np.float32)
    hv = np.asarray(hv, dtype=np.float32)
    valido = np.isfinite(hh) & np.isfinite(hv) & (hh > 0) & (hv > 0)
    suma = np.where(valido, hh + hv, np.nan)
    dop = np.where(valido, hh / suma, np.nan)
    salida = np.sqrt(dop) * (4.0 * hv / suma)
    salida = np.where(valido, np.clip(salida, 0.0, 1.5), np.nan)
    return salida.astype(np.float32)


def _boxcar_eje(datos: np.ndarray, ventana: int, eje: int) -> np.ndarray:
    """Suma movil de ``ventana`` muestras a lo largo de ``eje`` (borde replicado)."""
    if ventana <= 1:
        return datos
    mitad = ventana // 2
    relleno = [(0, 0), (0, 0)]
    relleno[eje] = (mitad, ventana - 1 - mitad)
    ampliado = np.pad(datos, relleno, mode="edge")
    acumulado = np.cumsum(ampliado, axis=eje, dtype=np.float64)
    largo = acumulado.shape[eje]
    ceros = np.zeros_like(np.take(acumulado, [0], axis=eje))
    previo = np.concatenate(
        [ceros, np.take(acumulado, np.arange(largo - ventana), axis=eje)], axis=eje
    )
    return np.take(acumulado, np.arange(ventana - 1, largo), axis=eje) - previo


def multilook(potencia: np.ndarray, ventana: int) -> np.ndarray:
    """Promedio ``ventana``x``ventana`` sobre potencia lineal, ignorando NaN.

    Un indice por pixel calculado sobre dos canales con speckle es ruido puro:
    promediar la potencia (nunca el dB) antes de dividir deja ver la estructura
    del terreno a costa de resolucion (``ventana`` x metros por pixel).
    """
    if ventana <= 1:
        return np.asarray(potencia, dtype=np.float32)
    datos = np.asarray(potencia, dtype=np.float64)
    valido = np.isfinite(datos)
    numerador = np.where(valido, datos, 0.0)
    cuenta = valido.astype(np.float64)
    for eje in (0, 1):
        numerador = _boxcar_eje(numerador, ventana, eje)
        cuenta = _boxcar_eje(cuenta, ventana, eje)
    with np.errstate(invalid="ignore", divide="ignore"):
        salida = numerador / cuenta
    salida[cuenta <= 0] = np.nan
    return salida.astype(np.float32)


def ventana_para(mpp: float, metros: float = 90.0, tope: int = 9) -> int:
    """Ventana impar para que el multilook llegue a ~``metros`` de resolucion.

    Un indice de razon (RVI) calculado pixel a pixel es casi todo speckle: con
    ~90 m se ve la estructura del terreno y sigue siendo util para vegetacion.
    """
    if not np.isfinite(mpp) or mpp <= 0:
        return 1
    ventana = int(round(float(metros) / float(mpp)))
    ventana = max(1, min(tope, ventana))
    if ventana % 2 == 0:
        ventana = ventana + 1 if ventana < tope else ventana - 1
    return max(1, ventana)


def pila_mediana(pila: np.ndarray) -> np.ndarray:
    """Mediana por pixel sobre el eje 0 de una pila en potencia, NaN-aware.

    El baseline temporal se promedia en potencia (nunca en dB, ASF/CEOS): la
    mediana descarta a la vez el speckle y una escena anomala en humedad. Un
    pixel sin dato en ninguna fecha queda NaN.
    """
    datos = np.asarray(pila)
    if datos.ndim != 3 or datos.shape[0] == 0:
        raise ValueError("la pila tiene que ser (fechas, alto, ancho)")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)  # pixel todo-NaN
        return np.nanmedian(datos, axis=0).astype(np.float32)


def pila_cov(pila: np.ndarray) -> np.ndarray:
    """CoV temporal por pixel (sigma/mu, fraccion) sobre el eje 0, NaN-aware.

    Un CoV alto marca pixeles inestables entre fechas: pulsos de inundacion,
    rotacion agricola o speckle sobreviviente al multilook. Con menos de dos
    fechas, o media <= 0, el CoV no esta definido y queda NaN (quien llama
    decide; NaN nunca debe excluir un pixel solo).
    """
    datos = np.asarray(pila)
    if datos.ndim != 3:
        raise ValueError("la pila tiene que ser (fechas, alto, ancho)")
    if datos.shape[0] < 2:
        # CoV de una sola fecha no esta definido: NaN, nunca un pixel excluido.
        return np.full(datos.shape[1:], np.nan, dtype=np.float32)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)  # pixel todo-NaN
        mu = np.nanmean(datos, axis=0)
        sigma = np.nanstd(datos, axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        cov = np.where(mu > 0, sigma / np.where(mu > 0, mu, 1.0), np.nan)
    return cov.astype(np.float32)


def limites(datos: np.ndarray, vmin: float | None = None, vmax: float | None = None) -> tuple[float, float]:
    validos = datos[np.isfinite(datos)]
    if validos.size == 0:
        raise SystemExit("La ventana no tiene pixeles validos.")
    if vmin is None or vmax is None:
        muestra = validos
        if validos.size > 2_000_000:
            muestra = validos[:: validos.size // 2_000_000]
        p2, p98 = np.percentile(muestra, [2, 98])
        vmin = float(p2) if vmin is None else vmin
        vmax = float(p98) if vmax is None else vmax
    if not np.isfinite(vmin):
        vmin = -25.0
    if not np.isfinite(vmax):
        vmax = 5.0
    if vmax <= vmin:
        vmax = vmin + 1.0
    return float(vmin), float(vmax)


def normalizar(datos: np.ndarray, vmin: float, vmax: float) -> np.ndarray:
    return np.clip((datos - vmin) / (vmax - vmin), 0.0, 1.0)


def paleta(nombre: str, valores: np.ndarray) -> np.ndarray:
    rgba = matplotlib.colormaps[nombre](valores, bytes=True)
    return rgba[..., :3]


def dimensiones(ancho: int, alto: int, px: int) -> tuple[int, int]:
    """Tamano de salida: el pedido, pero nunca mayor que el recorte nativo.

    Agrandar por encima del nativo no agrega detalle (y el speckle se estira):
    el detalle real es el pixel de la escena. El visor ya escala el PNG al mapa.
    """
    objetivo = max(1, min(int(px), 4096))
    ancho = max(1, int(ancho))
    alto = max(1, int(alto))
    lado = min(objetivo, max(ancho, alto))
    if ancho >= alto:
        return lado, max(1, round(lado * alto / ancho))
    return max(1, round(lado * ancho / alto)), lado


def _fuente(tamano: int) -> ImageFont.FreeTypeFont:
    try:
        ruta = font_manager.findfont("DejaVu Sans", fallback_to_default=True)
        return ImageFont.truetype(ruta, tamano)
    except Exception:  # noqa: BLE001
        return ImageFont.load_default()


def _barra_escala(metros_por_px: float, ancho: int) -> tuple[int, str]:
    objetivo = ancho * 0.16
    crudo = max(1.0, objetivo * metros_por_px)
    potencia = 10 ** math.floor(math.log10(crudo))
    for factor in (1, 2, 5, 10):
        distancia = factor * potencia
        if distancia >= crudo:
            break
    else:
        distancia = 10 * potencia
    return max(1, round(distancia / metros_por_px)), (
        f"{distancia / 1000:g} km" if distancia >= 1000 else f"{distancia:g} m"
    )


def _dibujar_escala(img: Image.Image, metros_por_px: float) -> None:
    ancho, alto = img.size
    largo, texto = _barra_escala(metros_por_px, ancho)
    fuente = _fuente(max(11, ancho // 95))
    margen = max(12, ancho // 80)
    y = alto - margen - max(16, ancho // 80)
    x = margen
    dibujo = ImageDraw.Draw(img)
    caja_texto = dibujo.textbbox((0, 0), texto, font=fuente)
    alto_texto = caja_texto[3] - caja_texto[1]
    dibujo.rectangle([x - 6, y - 6, x + largo + 6, y + alto_texto + 14], fill=(8, 9, 10))
    dibujo.line([(x, y), (x + largo, y)], fill=(255, 255, 255), width=max(2, ancho // 700))
    dibujo.text((x, y + 4), texto, font=fuente, fill=(255, 255, 255))


def _dibujar_borde(
    img: Image.Image,
    geojson: Path,
    epsg: int,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
) -> None:
    try:
        datos = json.loads(geojson.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        print(f"aviso: no pude leer {geojson}; sigo sin borde")
        return
    ancho, alto = img.size
    if x1 <= x0 or y1 <= y0:
        return
    transformador = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    dibujo = ImageDraw.Draw(img)
    for feature in datos.get("features", []):
        geometria = feature.get("geometry") or {}
        tipo = geometria.get("type")
        if tipo == "Polygon":
            poligonos = [geometria.get("coordinates") or []]
        elif tipo == "MultiPolygon":
            poligonos = geometria.get("coordinates") or []
        else:
            continue
        for poligono in poligonos:
            for anillo in poligono:
                if len(anillo) < 2:
                    continue
                lons = np.array([p[0] for p in anillo], dtype=np.float64)
                lats = np.array([p[1] for p in anillo], dtype=np.float64)
                xs, ys = transformador.transform(lons, lats)
                px = (xs - x0) / (x1 - x0) * (ancho - 1)
                py = (y1 - ys) / (y1 - y0) * (alto - 1)
                puntos = [(float(a), float(b)) for a, b in zip(px, py) if np.isfinite(a) and np.isfinite(b)]
                if len(puntos) < 2:
                    continue
                grosor = max(1, ancho // 1100)
                dibujo.line(puntos, fill=(8, 9, 10), width=grosor + 2, joint="curve")
                dibujo.line(puntos, fill=(255, 255, 255), width=grosor, joint="curve")


def dibujar_parcelas(
    img: Image.Image,
    parcelas: list[dict],
    *,
    epsg: int,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    izquierda: int = 0,
    ancho_panel: int | None = None,
) -> None:
    """Contornos y etiquetas de parcelas del catastro sobre la imagen final.

    `parcelas` viene en grados (EPSG:4326) para que el dibujo no dependa del
    recorte: cada item trae `anillos` (listas de ``(lon, lat)``), `color`,
    `grosor`, `etiqueta` para el texto y `centro` ``(lon, lat)`` del texto.

    `izquierda`/`ancho_panel` permiten pintar sobre el panel derecho de la
    composicion ``comparar``: la grilla del recorte vale para los dos paneles,
    pero el ancho util es el de uno solo. Se dibuja en una capa aparte para que
    una parcela que se sale del panel no invada el otro.
    """
    ancho_img, alto_img = img.size
    if x1 <= x0 or y1 <= y0 or ancho_img <= 2 or alto_img <= 2:
        return
    util = ancho_img - izquierda
    if ancho_panel is not None:
        util = min(ancho_panel, util)
    if util <= 2:
        return
    transformador = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    capa = Image.new("RGBA", (util, alto_img), (0, 0, 0, 0))
    dibujo = ImageDraw.Draw(capa)
    fuente = _fuente(max(11, int(ancho_img * 0.0074)))
    ocupados: list[tuple[int, int, int, int]] = []

    def a_pixel(lons: np.ndarray, lats: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        xs, ys = transformador.transform(lons, lats)
        px = (xs - x0) / (x1 - x0) * (util - 1)
        py = (y1 - ys) / (y1 - y0) * (alto_img - 1)
        return px, py

    for parcela in sorted(
        parcelas, key=lambda item: 1 if item.get("etiqueta") else 0
    ):
        color = tuple(parcela.get("color") or (255, 255, 255))
        grosor = max(1, int(parcela.get("grosor") or 1))
        for anillo in parcela.get("anillos") or []:
            if len(anillo) < 3:
                continue
            lons = np.array([punto[0] for punto in anillo], dtype=np.float64)
            lats = np.array([punto[1] for punto in anillo], dtype=np.float64)
            px, py = a_pixel(lons, lats)
            puntos = [
                (float(a), float(b))
                for a, b in zip(px, py)
                if np.isfinite(a) and np.isfinite(b)
            ]
            if len(puntos) < 2:
                continue
            # Halo oscuro: el contorno tiene que leerse sobre bosque y sobre suelo.
            dibujo.line(puntos, fill=(8, 9, 10, 255), width=grosor + 2, joint="curve")
            dibujo.line(puntos, fill=(*color, 255), width=grosor, joint="curve")

    # La franja de arriba lleva el rótulo del panel: no se tapa con etiquetas.
    tope = int(alto_img * 0.038)
    for parcela in parcelas:
        etiqueta = str(parcela.get("etiqueta") or "").strip()
        centro = parcela.get("centro")
        if not etiqueta or not centro:
            continue
        px, py = a_pixel(
            np.array([float(centro[0])]), np.array([float(centro[1])])
        )
        if not (np.isfinite(px[0]) and np.isfinite(py[0])):
            continue
        caja_texto = dibujo.textbbox((0, 0), etiqueta, font=fuente)
        ancho_texto = caja_texto[2] - caja_texto[0]
        alto_texto = caja_texto[3] - caja_texto[1]
        x = int(px[0] - ancho_texto / 2)
        y = int(py[0] - alto_texto / 2)
        if x < 2 or x + ancho_texto > util - 2:
            continue
        if y < tope or y + alto_texto > alto_img - 2:
            continue
        caja = (x - 3, y - 2, x + ancho_texto + 3, y + alto_texto + 2)
        # Etiquetas sin encimarse: la primera (mayor perdida) gana el lugar.
        if any(_se_enciman(caja, otra) for otra in ocupados):
            continue
        ocupados.append(caja)
        dibujo.rectangle(caja, fill=(8, 9, 10, 255))
        dibujo.text(
            (x, y),
            etiqueta,
            font=fuente,
            fill=(*tuple(parcela.get("tinta") or (247, 248, 248)), 255),
        )

    img.paste(capa, (izquierda, 0), capa)


def _se_enciman(
    caja: tuple[int, int, int, int], otra: tuple[int, int, int, int], margen: int = 3
) -> bool:
    return not (
        caja[2] + margen < otra[0]
        or otra[2] + margen < caja[0]
        or caja[3] + margen < otra[1]
        or otra[3] + margen < caja[1]
    )


def _pie(img: Image.Image, lineas: list[str]) -> Image.Image:
    ancho, alto = img.size
    alto_pie = max(56, int(ancho * 0.068)) if len(lineas) >= 3 else max(44, int(ancho * 0.05))
    lienzo = Image.new("RGB", (ancho, alto + alto_pie), FONDO)
    lienzo.paste(img, (0, 0))
    dibujo = ImageDraw.Draw(lienzo)
    dibujo.line([(0, alto), (ancho, alto)], fill=(42, 44, 49), width=1)
    fuente1 = _fuente(max(12, int(ancho * 0.012)))
    fuente2 = _fuente(max(10, int(ancho * 0.009)))
    margen = max(10, int(ancho * 0.014))
    y = alto + max(8, int(ancho * 0.009))
    for indice, texto in enumerate(lineas[:3]):
        dibujo.text(
            (margen, y),
            texto,
            font=fuente1 if indice == 0 else fuente2,
            fill=TINTA if indice == 0 else TENUE,
        )
        y += max(16, int(ancho * 0.016))
    return lienzo


def _dibujar_focos(
    img: Image.Image,
    focos: list[tuple[float, float, tuple[int, int, int]]],
    epsg: int,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
) -> None:
    """Puntos FIRMS (lon, lat, color) sobre el mapa, con halo oscuro."""
    ancho, alto = img.size
    if x1 <= x0 or y1 <= y0:
        return
    transformador = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    dibujo = ImageDraw.Draw(img)
    radio = max(4, ancho // 220)
    for lon, lat, color in focos:
        x, y = transformador.transform(lon, lat)
        if not (np.isfinite(x) and np.isfinite(y)):
            continue
        px = (x - x0) / (x1 - x0) * (ancho - 1)
        py = (y1 - y) / (y1 - y0) * (alto - 1)
        if px < -radio or px > ancho + radio or py < -radio or py > alto + radio:
            continue
        dibujo.ellipse(
            [px - radio - 2, py - radio - 2, px + radio + 2, py + radio + 2],
            fill=(8, 9, 10),
        )
        dibujo.ellipse(
            [px - radio, py - radio, px + radio, py + radio],
            fill=tuple(int(c) for c in color),
        )


def _sello(img: Image.Image, texto: str) -> None:
    """Texto compacto arriba a la izquierda, sin cambiar el tamano del PNG.

    Es para las imagenes que se comparan pixel a pixel con otra (color real
    contra el radar): el pie agregaria filas y romperia la correspondencia.
    """
    dibujo = ImageDraw.Draw(img, "RGBA")
    fuente = _fuente(max(12, img.size[0] // 55))
    caja = dibujo.textbbox((0, 0), texto, font=fuente)
    ancho = caja[2] - caja[0]
    alto = caja[3] - caja[1]
    margen = max(4, img.size[0] // 200)
    dibujo.rectangle(
        [margen - 4, margen - 3, margen + ancho + 4, margen + alto + 3],
        fill=(8, 9, 10, 190),
    )
    dibujo.text((margen, margen), texto, fill=(235, 238, 240, 255), font=fuente)


def guardar(
    rgb: np.ndarray,
    salida: str | Path,
    lineas: list[str],
    metros_por_px: float,
    px: int,
    geojson: str | Path | None = None,
    epsg: int | None = None,
    x0: float | None = None,
    x1: float | None = None,
    y0: float | None = None,
    y1: float | None = None,
    focos: list[tuple[float, float, tuple[int, int, int]]] | None = None,
    parcelas: list[dict] | None = None,
    panel: tuple[int, int] | None = None,
    pie: bool = True,
    sello: str | None = None,
) -> tuple[int, int]:
    """Guarda un RGB (h,w,3) con escala, borde opcional y pie. Devuelve (W,H).

    `parcelas` pinta el catastro encima (ver `dibujar_parcelas`). `panel` es
    ``(ancho_panel_nativo, separacion_nativa)`` para el compuesto ``comparar``:
    las parcelas van solo sobre el panel derecho.

    `pie=False` evita agregar la banda de texto al final, que cambia el alto del
    PNG y rompe la correspondencia pixel a pixel con otra imagen (color real
    contra radar). `sello` deja la informacion compacta dentro de la imagen, sin
    cambiar el tamano.
    """
    salida = Path(salida)
    salida.parent.mkdir(parents=True, exist_ok=True)
    alto, ancho = rgb.shape[:2]
    ancho_salida, alto_salida = dimensiones(ancho, alto, px)
    img = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")
    img = img.resize((ancho_salida, alto_salida), Image.LANCZOS)
    # La escala se dibuja sobre el PNG final: si hubo resize, los metros por
    # pixel de salida no son los del recorte nativo.
    mpp_salida = metros_por_px * ancho / max(1, ancho_salida)
    if metros_por_px > 0:
        _dibujar_escala(img, mpp_salida)
    if geojson and epsg is not None and None not in (x0, x1, y0, y1):
        _dibujar_borde(img, Path(geojson), epsg, float(x0), float(x1), float(y0), float(y1))
    if focos and epsg is not None and None not in (x0, x1, y0, y1):
        _dibujar_focos(
            img, focos, epsg, float(x0), float(x1), float(y0), float(y1)
        )
    if parcelas and epsg is not None and None not in (x0, x1, y0, y1):
        izquierda = 0
        ancho_panel = None
        if panel is not None:
            ancho_panel_nativo, separacion = panel
            escala = ancho_salida / max(1, ancho)
            izquierda = round((ancho_panel_nativo + separacion) * escala)
            ancho_panel = round(ancho_panel_nativo * escala)
        dibujar_parcelas(
            img,
            parcelas,
            epsg=int(epsg),
            x0=float(x0),
            x1=float(x1),
            y0=float(y0),
            y1=float(y1),
            izquierda=izquierda,
            ancho_panel=ancho_panel,
        )
    if sello:
        _sello(img, sello)
    if pie:
        img = _pie(img, lineas)
    img.save(salida, "PNG", optimize=True)
    return img.size


def guardar_json(salida: str | Path, meta: dict) -> None:
    ruta = Path(salida).with_suffix(".json")
    ruta.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")


def guardar_geotiff(
    salida: str | Path,
    datos: np.ndarray,
    *,
    x0: float,
    y1: float,
    mpp_x: float,
    mpp_y: float,
    epsg: int,
    descripcion: str = "",
) -> None:
    """GeoTIFF de una banda float32 (norte arriba) con tags EPSG.

    Sin GDAL: `tifffile` escribe el raster y los tres tags que necesitan QGIS,
    ArcGIS y rasterio (pixel scale, tiepoint y GeoKeyDirectory). El tiepoint es
    la esquina superior izquierda del pixel (PixelIsArea).
    """
    import tifffile

    datos = np.asarray(datos, dtype=np.float32)
    claves = (
        1, 1, 0, 3,          # version, revision, minor, numero de claves
        1024, 0, 1, 1,       # GTModelTypeGeoKey = projected
        1025, 0, 1, 1,       # GTRasterTypeGeoKey = PixelIsArea
        3072, 0, 1, int(epsg),  # ProjectedCSTypeGeoKey
        3076, 0, 1, 9001,    # ProjLinearUnitsGeoKey = metro
    )
    extratags = [
        (33550, "d", 3, (float(mpp_x), float(mpp_y), 0.0), False),
        (33922, "d", 6, (0.0, 0.0, 0.0, float(x0), float(y1), 0.0), False),
        (34735, "H", len(claves), claves, False),
    ]
    ruta = Path(salida)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    # El tag TIFF solo acepta ASCII de 7 bits.
    descripcion = str(descripcion).encode("ascii", "replace").decode("ascii")
    tifffile.imwrite(
        ruta,
        datos,
        photometric="minisblack",
        compression="zlib",
        extratags=extratags,
        metadata=None,
        description=descripcion,
    )


def argv_bbox(argv: list[str], opcion: str = "--bbox") -> list[str]:
    """Une ``--bbox -55.5,-24.5,-55.2,-23.9`` en el token ``--bbox=...``.

    ``argparse`` lee como opcion cualquier token que empiece con ``-``, asi que
    una caja con longitud negativa (Paraguay entero) parece no traer valor y el
    parser muere con "argument --bbox: expected one argument". Pegar el valor
    con ``=`` es la forma que entiende, y deja funcionar las dos: ``--bbox
    -55,...`` y ``--bbox=-55,...``.
    """
    salida: list[str] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == opcion and i + 1 < len(argv) and argv[i + 1].startswith("-"):
            salida.append(f"{opcion}={argv[i + 1]}")
            i += 2
            continue
        salida.append(token)
        i += 1
    return salida
