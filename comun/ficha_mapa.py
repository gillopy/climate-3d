"""Vestuario cartográfico compartido: texto, marco, escala, ciudades y norte.

Lo usan el Snapshot de Paraguay y el resto de los productos con "Solo Paraguay".
Trabaja sobre un PNG ya renderizado, así no importa si el mapa lo dibujó Pillow,
cartopy o un póster de matplotlib.

Dos proyecciones alcanzan:

* `BBox`     — mapa plano equirectangular (lon/lat -> píxel lineal).
* `Ortho`    — globo Orthographic centrado en Paraguay (el encuadre de "Solo
  Paraguay" de GOES y de los modelos). La matemática es la misma que usan los
  renders: el borde del cuadro cae a `radio` grados del centro.

El texto va **sin caja**, como en los pósteres de la casa: título arriba a la
izquierda, firma abajo a la derecha y halo oscuro para que se lea sobre nube.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

#: Ciudades de referencia: nombre, longitud y latitud.
CIUDADES = (
    ("Asunción", -57.5759, -25.2637),
    ("Mcal. Estigarribia", -60.6167, -22.0333),
    ("Concepción", -57.4344, -23.4064),
    ("Pedro Juan Caballero", -55.7333, -22.5472),
    ("Coronel Oviedo", -56.4403, -25.4444),
    ("Ciudad del Este", -54.6111, -25.5097),
    ("Encarnación", -55.8667, -27.3306),
    ("Pilar", -58.3039, -26.8586),
)

#: Firma del pie. `--firma` o `CLIMATE3D_FIRMA` la reemplazan.
FIRMA = os.environ.get("CLIMATE3D_FIRMA", "Graphic by @Gillo97")

#: Versión del dibujo de la ficha. Subirla hace que `aplicar_ficha` vuelva a
#: dibujar sobre cuadros ya marcados, sin invalidar el render (RECETA_VERSION).
VERSION_FICHA = "v2"

TINTA = (247, 248, 248, 245)
TINTA_DIM = (208, 214, 224, 235)
AMARILLO = (255, 214, 64, 255)
ROJO = (248, 81, 73, 255)
HALO = (0, 0, 0, 205)
R_TIERRA_KM = 6371.0088

#: Aire entre el borde de la imagen y el filete interior, como fracción del lado.
MARGEN = 0.014

#: Paraguay es UTC-3 todo el año (sin horario de verano desde 2024). Las capturas
#: guardan el instante en UTC; la ficha lo muestra en hora local, como los pósteres.
DESFASE_PARAGUAY = timedelta(hours=-3)
MESES = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
         "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def a_local(t: datetime) -> datetime:
    """Hora de Paraguay (UTC-3) a partir de un instante UTC."""
    return t + DESFASE_PARAGUAY


def sello_tiempo(t: datetime, diario: bool = False) -> str:
    """Fecha y hora como en los pósteres: `11 DEC 2026 · 02:10 UTC-3`.

    En las capturas diarias el instante es una etiqueta de día, no una hora:
    se muestra tal cual, porque restarle el desfase correría la fecha.
    """
    if diario:
        return f"{t.day:02d} {MESES[t.month - 1]} {t.year}"
    local = a_local(t)
    return (f"{local.day:02d} {MESES[local.month - 1]} {local.year} "
            f"\u00b7 {local:%H:%M} UTC-3")


@lru_cache(maxsize=32)
def _fuente(tam: int, negrita: bool = False):
    """Fuente de la casa (Arial/Helvetica con DejaVu de respaldo)."""
    from estilo import ruta_fuente

    try:
        return ImageFont.truetype(ruta_fuente(negrita), max(8, int(tam)))
    except OSError:
        return ImageFont.load_default(size=max(8, int(tam)))


def _dentro(caja_txt, margen: float, ancho: int, alto: int) -> bool:
    x0, y0, x1, y1 = caja_txt
    return (x0 >= margen and y0 >= margen
            and x1 <= ancho - margen and y1 <= alto - margen)


def _solapa(a, b, pad: float = 0) -> bool:
    return not (a[2] + pad < b[0] or a[0] - pad > b[2]
                or a[3] + pad < b[1] or a[1] - pad > b[3])


def _paso_grados(span: float, maximo: int = 5) -> float:
    """Separación redonda entre etiquetas para que entren ~`maximo` por borde."""
    for paso in (0.25, 0.5, 1.0, 2.0, 5.0, 10.0):
        if span / paso <= maximo:
            return paso
    return 10.0


def anillos(ruta: Path | str) -> list[list[tuple[float, float]]]:
    """Anillos exteriores e interiores de un GeoJSON (Polygon o MultiPolygon)."""
    datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    salida: list[list[tuple[float, float]]] = []
    for feature in datos.get("features", []):
        geometria = feature.get("geometry", {})
        coordenadas = geometria.get("coordinates", [])
        poligonos = ([coordenadas] if geometria.get("type") == "Polygon"
                     else coordenadas)
        for poligono in poligonos:
            for anillo in poligono:
                salida.append([(float(p[0]), float(p[1])) for p in anillo])
    return salida


def contorno_union(ruta: Path | str) -> list[list[tuple[float, float]]]:
    """Contorno exterior de la unión de los polígonos del GeoJSON.

    En la ficha el borde nacional sale de **este** archivo (el de los
    departamentos), no del contorno limpio de NISAR: así los anillos exteriores
    de cada departamento caen exactamente sobre él y el borde no se dibuja dos
    veces. Devuelve un anillo por parte (normalmente uno).
    """
    try:
        from shapely.geometry import shape
        from shapely.ops import unary_union
        from shapely.validation import make_valid

        datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
        geometrias = [make_valid(shape(feature["geometry"]))
                      for feature in datos.get("features", [])
                      if feature.get("geometry")]
        if not geometrias:
            return []
        union = unary_union(geometrias)
        partes = ([union] if union.geom_type == "Polygon"
                  else list(getattr(union, "geoms", [])))
        salida = []
        for parte in partes:
            if getattr(parte, "geom_type", "") != "Polygon":
                continue
            exterior = list(parte.exterior.coords)
            if len(exterior) >= 2:
                salida.append(exterior)
        return salida
    except Exception:
        return []


def _texto_lon(valor: float) -> str:
    return f"{abs(valor):g}°{'E' if valor >= 0 else 'W'}"


def _texto_lat(valor: float) -> str:
    return f"{abs(valor):g}°{'N' if valor >= 0 else 'S'}"


@dataclass
class BBox:
    """Mapa plano equirectangular: la imagen ES la caja lon/lat."""

    oeste: float
    sur: float
    este: float
    norte: float

    def pixel(self, lon: float, lat: float, ancho: int,
              alto: int | None = None) -> tuple[float, float]:
        alto = alto or ancho
        x = (lon - self.oeste) / (self.este - self.oeste) * ancho
        y = (self.norte - lat) / (self.norte - self.sur) * alto
        return x, y

    def km_por_pixel(self, ancho: int, alto: int | None = None) -> float:
        lat = math.radians((self.sur + self.norte) / 2.0)
        return (self.este - self.oeste) * 111.32 * math.cos(lat) / ancho

    def etiquetas(self, ancho: int, alto: int | None = None
                  ) -> tuple[list[tuple[str, float, float]],
                             list[tuple[str, float, float]]]:
        alto = alto or ancho
        paso_lon = _paso_grados(self.este - self.oeste)
        paso_lat = _paso_grados(self.norte - self.sur)
        lons = []
        inicio = math.ceil(self.oeste / paso_lon) * paso_lon
        valor = inicio
        while valor <= self.este + 1e-9:
            if self.oeste + paso_lon * 0.02 < valor < self.este - paso_lon * 0.02:
                x, _ = self.pixel(valor, self.sur, ancho, alto)
                lons.append((_texto_lon(valor), x, 0.0))
            valor += paso_lon
        lats = []
        valor = math.ceil(self.sur / paso_lat) * paso_lat
        while valor <= self.norte + 1e-9:
            if self.sur + paso_lat * 0.02 < valor < self.norte - paso_lat * 0.02:
                _, y = self.pixel(self.oeste, valor, ancho, alto)
                lats.append((_texto_lat(valor), 0.0, y))
            valor += paso_lat
        return lons, lats


@dataclass
class Ortho:
    """Globo Orthographic: el borde del cuadro cae a `radio` grados del centro."""

    lon: float
    lat: float
    radio: float

    def __post_init__(self) -> None:
        self.lon0 = math.radians(self.lon)
        self.lat0 = math.radians(self.lat)
        self.s = max(1e-9, math.sin(math.radians(min(90.0, self.radio))))

    def pixel(self, lon: float, lat: float, lado: int,
              alto: int | None = None) -> tuple[float, float]:
        dlon = math.radians(lon) - self.lon0
        latr = math.radians(lat)
        x = math.sin(dlon) * math.cos(latr) / self.s
        y = (math.cos(self.lat0) * math.sin(latr)
             - math.sin(self.lat0) * math.cos(latr) * math.cos(dlon)) / self.s
        return (x + 1.0) / 2.0 * lado, (1.0 - y) / 2.0 * lado

    def _lon_lat(self, x: float, y: float) -> tuple[float, float]:
        """Inversa de la proyección para un punto normalizado [-1, 1]."""
        rho = math.hypot(x, y) * self.s
        if rho < 1e-9:
            return self.lon, self.lat
        c = math.asin(min(1.0, rho))
        lat = math.asin(
            math.cos(c) * math.sin(self.lat0)
            + y * self.s * math.sin(c) * math.cos(self.lat0) / rho
        )
        lon = self.lon0 + math.atan2(
            x * self.s * math.sin(c),
            rho * math.cos(c) * math.cos(self.lat0)
            - y * self.s * math.sin(c) * math.sin(self.lat0),
        )
        return math.degrees(lon), math.degrees(lat)

    def km_por_pixel(self, lado: int, alto: int | None = None) -> float:
        # En el centro, el semiancho del cuadro es R·sin(radio) y abarca
        # `radio` radianes de superficie.
        return 2.0 * R_TIERRA_KM * self.s / lado

    def _cruces_lon(self, y_norm: float, paso: float) -> list[tuple[str, float]]:
        """Longitudes redondas que cruzan la línea horizontal `y_norm`."""
        muestras = 240
        valores = []
        for i in range(muestras + 1):
            x = -1.0 + 2.0 * i / muestras
            lon, _ = self._lon_lat(x, y_norm)
            valores.append((x, lon))
        minimo = min(lon for _, lon in valores)
        maximo = max(lon for _, lon in valores)
        salida = []
        valor = math.ceil(minimo / paso) * paso
        while valor <= maximo + 1e-9:
            anterior = valores[0]
            for actual in valores[1:]:
                a_lon, b_lon = anterior[1], actual[1]
                if (a_lon - valor) * (b_lon - valor) <= 0 and a_lon != b_lon:
                    t = (valor - a_lon) / (b_lon - a_lon)
                    x = anterior[0] + t * (actual[0] - anterior[0])
                    if -0.96 < x < 0.96:
                        salida.append((_texto_lon(valor), x))
                    break
                anterior = actual
            valor += paso
        return salida

    def _cruces_lat(self, x_norm: float, paso: float) -> list[tuple[str, float]]:
        """Latitudes redondas que cruzan la línea vertical `x_norm`."""
        muestras = 240
        valores = []
        for i in range(muestras + 1):
            y = -1.0 + 2.0 * i / muestras
            _, lat = self._lon_lat(x_norm, y)
            valores.append((y, lat))
        minimo = min(lat for _, lat in valores)
        maximo = max(lat for _, lat in valores)
        salida = []
        valor = math.ceil(minimo / paso) * paso
        while valor <= maximo + 1e-9:
            anterior = valores[0]
            for actual in valores[1:]:
                a_lat, b_lat = anterior[1], actual[1]
                if (a_lat - valor) * (b_lat - valor) <= 0 and a_lat != b_lat:
                    t = (valor - a_lat) / (b_lat - a_lat)
                    y = anterior[0] + t * (actual[0] - anterior[0])
                    if -0.96 < y < 0.96:
                        salida.append((_texto_lat(valor), y))
                    break
                anterior = actual
            valor += paso
        return salida

    def etiquetas(self, lado: int, alto: int | None = None
                  ) -> tuple[list[tuple[str, float, float]],
                             list[tuple[str, float, float]]]:
        paso = _paso_grados(self.radio * 2.0)
        lons = []
        for texto, x_norm in self._cruces_lon(-0.965, paso):
            x = (x_norm + 1.0) / 2.0 * lado
            lons.append((texto, x, 0.0))
        lats = []
        for texto, y_norm in self._cruces_lat(-0.965, paso):
            y = (1.0 - y_norm) / 2.0 * lado
            lats.append((texto, 0.0, y))
        return lons, lats


def _distancia_escala(km_por_pixel: float, lado: int) -> tuple[float, float]:
    """`(km, px)` de una barra de escala redonda (~16 % del ancho)."""
    objetivo = 0.16 * lado * km_por_pixel
    if objetivo <= 0:
        return 1.0, 1.0 / max(km_por_pixel, 1e-9)
    exp = math.floor(math.log10(objetivo))
    base = objetivo / 10 ** exp
    paso = next((p for p in (1, 2, 5, 10) if base <= p), 10)
    km = paso * 10 ** exp
    return km, km / max(km_por_pixel, 1e-9)


def dibujar(imagen: Image.Image, lado: int, proyector, *, t: datetime,
            titulo: str, producto: str = "", firma: str = FIRMA,
            rotulo: str = "", diario: bool = False, alto: int | None = None,
            ciudades=CIUDADES, pais=None, departamentos=None) -> Image.Image:
    """Dibuja el vestuario sobre la captura y la devuelve en RGB.

    Sin cajas: el título, el producto, la hora y la firma son texto con halo,
    igual que en los pósteres de GOES y ECMWF. `pais` y `departamentos` son
    anillos lon/lat opcionales; país y departamentos se dibujan al mismo grosor,
    siempre debajo de las etiquetas. `alto` permite fichas no cuadradas (GeoColor
    plano): el marco y los rótulos se acomodan al rectángulo.
    """
    alto = alto or lado
    escala = 2 if max(lado, alto) <= 4000 else 1
    ancho_gran = lado * escala
    alto_gran = alto * escala
    gran = max(ancho_gran, alto_gran)   # referencia para tipografía y márgenes
    capa = Image.new("RGBA", (ancho_gran, alto_gran), (0, 0, 0, 0))
    lapiz = ImageDraw.Draw(capa)

    # Contorno negro, igual que el modo "solo borde": se lee sobre la nube y
    # sobre el suelo. Departamentos y país van al MISMO grosor; los anillos
    # completos de los departamentos son continuos (sin cortes) y el contorno
    # nacional sale de la misma unión, así no hay líneas duplicadas.
    if pais or departamentos:
        trazo = max(1, round(max(2.0, min(lado, alto) / 1200) * escala))
        for anillo in list(departamentos or ()) + list(pais or ()):
            puntos = [proyector.pixel(lon, lat, lado, alto) for lon, lat in anillo]
            puntos = [(x * escala, y * escala) for x, y in puntos]
            if len(puntos) >= 2:
                lapiz.line(puntos, fill=(0, 0, 0, 255), width=trazo,
                           joint="curve")

    margen = round(gran * MARGEN)
    trazo = max(1, round(gran * 0.0009))
    f_titulo = _fuente(round(gran * 0.0135), False)
    f_dato = _fuente(round(gran * 0.0088), False)
    f_firma = _fuente(round(gran * 0.0105), False)
    f_ciudad = _fuente(round(gran * 0.0115), True)
    f_norte = _fuente(round(gran * 0.0160), True)
    f_escala = _fuente(round(gran * 0.0082), False)
    f_coord = _fuente(round(gran * 0.0078), False)

    # ------------------------------------------------------------ título
    # Mismo bloque que los pósteres de globo: título sin negrita y una sola
    # línea de hora en hora local (UTC-3), en mayúsculas.
    cuando = sello_tiempo(t, diario)
    lineas = [(titulo, f_titulo, TINTA)]
    if producto:
        lineas.append((producto.upper(), f_dato, TINTA_DIM))
    lineas.append((cuando.upper(), f_dato, TINTA_DIM))

    y = margen
    for texto, fuente, color in lineas:
        lapiz.text((margen, y), texto, font=fuente, fill=color, anchor="la",
                   stroke_width=trazo, stroke_fill=HALO)
        y += round(fuente.size * 1.35)
    ocupados = [(margen - 4 * escala, margen - 4 * escala,
                 margen + max(lapiz.textlength(texto, font=fuente)
                              for texto, fuente, _ in lineas) + 4 * escala,
                 y + 4 * escala)]

    # ------------------------------------------------------- rosa del norte
    n_alto = round(gran * 0.070)
    n_ancho = round(gran * 0.032)
    cx = ancho_gran - margen - round(gran * 0.030)
    punta = margen + round(gran * 0.006)
    base = punta + n_alto
    muesca = punta + n_alto * 0.70
    izquierda = [(cx, punta), (cx - n_ancho / 2, base), (cx, muesca)]
    derecha = [(cx, punta), (cx + n_ancho / 2, base), (cx, muesca)]
    sombra = round(3 * escala)
    for mitad in (izquierda, derecha):
        lapiz.polygon([(px + sombra, py + sombra) for px, py in mitad],
                      fill=(0, 0, 0, 150))
    lapiz.polygon(izquierda, fill=TINTA)
    lapiz.polygon(derecha, fill=(10, 10, 12, 245))
    for mitad in (izquierda, derecha):
        lapiz.line([*mitad, mitad[0]], fill=TINTA,
                   width=max(1, round(1.6 * escala)), joint="curve")
    lapiz.text((cx, base + round(gran * 0.008)), "N", font=f_norte, fill=TINTA,
               anchor="ma", stroke_width=trazo, stroke_fill=HALO)
    ocupados.append((cx - n_ancho / 2 - 6 * escala, punta - 6 * escala,
                     cx + n_ancho / 2 + 6 * escala, base + gran * 0.040))

    # ------------------------------------------------------ barra de escala
    km, barra = _distancia_escala(proyector.km_por_pixel(lado), lado)
    barra *= escala
    bar_alto = max(2 * escala, round(gran * 0.0045))
    etiqueta_alto = round(gran * 0.012)
    xs = margen
    # La barra queda arriba de la fila de coordenadas del borde inferior.
    ys = (alto_gran - margen - round(gran * 0.026)
          - etiqueta_alto - bar_alto)
    mitad = barra / 2
    lapiz.rectangle([xs, ys, xs + mitad, ys + bar_alto], fill=(247, 248, 248, 240))
    lapiz.rectangle([xs + mitad, ys, xs + barra, ys + bar_alto], fill=(8, 9, 10, 240))
    lapiz.rectangle([xs, ys, xs + barra, ys + bar_alto], outline=TINTA,
                    width=max(1, round(escala)))
    texto_km = f"{km:g} km" if km >= 1 else f"{km * 1000:g} m"
    lapiz.text((xs, ys + bar_alto + round(gran * 0.003)), "0", font=f_escala,
               fill=TINTA_DIM, anchor="la", stroke_width=trazo, stroke_fill=HALO)
    lapiz.text((xs + barra, ys + bar_alto + round(gran * 0.003)), texto_km,
               font=f_escala, fill=TINTA_DIM, anchor="ra",
               stroke_width=trazo, stroke_fill=HALO)
    ocupados.append((xs - 4 * escala, ys - 4 * escala, xs + barra + 4 * escala,
                     ys + bar_alto + etiqueta_alto + 4 * escala))

    # ------------------------------------------------------------ firma
    if firma:
        pie = alto_gran - margen - round(gran * 0.022)
        lapiz.text((ancho_gran - margen, pie), firma, font=f_firma,
                   fill=TINTA_DIM, anchor="rs", stroke_width=trazo,
                   stroke_fill=HALO)
        ancho_firma = lapiz.textlength(firma, font=f_firma)
        ocupados.append((ancho_gran - margen - ancho_firma - 6 * escala,
                         pie - f_firma.size - 6 * escala,
                         ancho_gran - margen + 6 * escala, pie + 6 * escala))

    if rotulo:
        ry = y + round(gran * 0.010)
        lapiz.text((margen, ry), rotulo, font=f_dato, fill=TINTA_DIM, anchor="la",
                   stroke_width=trazo, stroke_fill=HALO)

    # ------------------------------------------------------------ coordenadas
    lons, lats = proyector.etiquetas(lado, alto)
    for texto, x, _ in lons:
        px = x * escala
        py = alto_gran - margen - round(gran * 0.004)
        bbox = lapiz.textbbox((0, 0), texto, font=f_coord, anchor="ms",
                              stroke_width=trazo)
        caja_txt = (px + bbox[0], py + bbox[1], px + bbox[2], py + bbox[3])
        if not _dentro(caja_txt, margen, ancho_gran, alto_gran):
            continue
        if any(_solapa(caja_txt, otra, 2 * escala) for otra in ocupados):
            continue
        lapiz.line([(px, py), (px, py - round(gran * 0.006))], fill=TINTA,
                   width=max(1, round(escala)))
        lapiz.text((px, py - round(gran * 0.008)), texto, font=f_coord,
                   fill=TINTA_DIM, anchor="ms", stroke_width=trazo,
                   stroke_fill=HALO)
    for texto, _, y_norm in lats:
        px = margen + round(gran * 0.004)
        py = y_norm * escala
        bbox = lapiz.textbbox((0, 0), texto, font=f_coord, anchor="lm",
                              stroke_width=trazo)
        caja_txt = (px + bbox[0], py + bbox[1], px + bbox[2], py + bbox[3])
        if not _dentro(caja_txt, margen, ancho_gran, alto_gran):
            continue
        if any(_solapa(caja_txt, otra, 2 * escala) for otra in ocupados):
            continue
        lapiz.line([(px, py), (px + round(gran * 0.006), py)], fill=TINTA,
                   width=max(1, round(escala)))
        lapiz.text((px + round(gran * 0.008), py), texto, font=f_coord,
                   fill=TINTA_DIM, anchor="lm", stroke_width=trazo,
                   stroke_fill=HALO)

    # ----------------------------------------------------------- ciudades
    radio = max(3 * escala, gran * 0.0032)
    puntos = [(nombre, *proyector.pixel(lon, lat, lado, alto))
              for nombre, lon, lat in ciudades]
    puntos_dot = [(x * escala - radio * 2.2, y * escala - radio * 2.2,
                   x * escala + radio * 2.2, y * escala + radio * 2.2)
                  for _, x, y in puntos]

    limite = margen + round(gran * 0.006)
    for indice, (nombre, x, y) in enumerate(puntos):
        x, y = x * escala, y * escala
        bbox = lapiz.textbbox((0, 0), nombre, font=f_ciudad, anchor="lm",
                              stroke_width=trazo)
        ancho = bbox[2] - bbox[0]
        alto_txt = bbox[3] - bbox[1]
        dx = x + radio * 2.4
        candidatos = [
            (dx, y),
            (x - radio * 2.4 - ancho, y),
            (x - ancho / 2, y - radio * 2.4 - alto_txt / 2),
            (x - ancho / 2, y + radio * 2.4 + alto_txt / 2),
            (dx, y - radio * 1.6 - alto_txt / 2),
            (dx, y + radio * 1.6 + alto_txt / 2),
            (x - radio * 2.4 - ancho, y - radio * 1.6 - alto_txt / 2),
            (x - radio * 2.4 - ancho, y + radio * 1.6 + alto_txt / 2),
        ]
        elegido = None
        for tx, ty in candidatos:
            caja_txt = (tx + bbox[0], ty + bbox[1], tx + bbox[2], ty + bbox[3])
            if not _dentro(caja_txt, limite, ancho_gran, alto_gran):
                continue
            if any(_solapa(caja_txt, otra, 3 * escala) for otra in ocupados):
                continue
            if any(_solapa(caja_txt, puntos_dot[otro], 2 * escala)
                   for otro in range(len(puntos_dot)) if otro != indice):
                continue
            elegido = (tx, ty, caja_txt)
            break
        if elegido is None:
            tx, ty = candidatos[0]
            elegido = (tx, ty, (tx + bbox[0], ty + bbox[1],
                                tx + bbox[2], ty + bbox[3]))
        tx, ty, caja_txt = elegido

        halo = radio * 2.1
        lapiz.ellipse([x - halo, y - halo, x + halo, y + halo], fill=(0, 0, 0, 110))
        lapiz.ellipse([x - radio, y - radio, x + radio, y + radio],
                      fill=ROJO, outline=(0, 0, 0, 210),
                      width=max(1, round(escala)))
        lapiz.text((tx, ty), nombre, font=f_ciudad, fill=AMARILLO, anchor="lm",
                   stroke_width=trazo, stroke_fill=(0, 0, 0, 235))
        ocupados.append(caja_txt)

    # --------------------------------------------------------------- marco
    banda = max(2 * escala, round(gran * 0.0035))
    lapiz.rectangle([0, 0, ancho_gran - 1, alto_gran - 1],
                    outline=(0, 0, 0, 235), width=banda)
    filete = banda + round(gran * 0.0035)
    lapiz.rectangle([filete, filete, ancho_gran - 1 - filete, alto_gran - 1 - filete],
                    outline=(247, 248, 248, 150), width=max(1, round(escala)))

    capa = capa.resize((lado, alto), Image.LANCZOS)
    salida = imagen.convert("RGBA").copy()
    salida.alpha_composite(capa)
    return salida.convert("RGB")
