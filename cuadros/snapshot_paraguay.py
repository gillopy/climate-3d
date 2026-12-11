"""Compone la captura de Paraguay: la imagen de GIBS + el contorno del país.

Sin globo, sin rótulos, sin barra de color: la captura es la imagen. La cobertura
sale de `datos/paraguay.json` (un polígono por departamento); con `--ficha` el
contorno nacional y las divisiones departamentales salen del mismo GeoJSON, al
mismo grosor, y el modo "solo borde" usa el contorno limpio de
`datos/paraguay_gadm.json` (el mismo que usa NISAR).

Con `--ficha` se agrega el vestuario cartográfico: título, marco, barra de escala,
las ciudades principales, la flecha del norte, coordenadas en los bordes y la
firma. Sin la bandera, la captura sale limpia, igual que siempre.

Con `--firms` se superponen además los focos de calor de NASA FIRMS que dejó
`descargar/firms.py` en la carpeta de crudos. La proyección es la misma del
contorno (la imagen es EPSG:4326), así que el foco cae en su píxel sin reproyectar.

La línea se dibuja a 2x y se reduce con LANCZOS: a 2000 px una línea de 1 px queda
escalonada si se dibuja directo. La ficha usa la misma técnica.

Uso (desde la raíz del proyecto):

    .venv\\Scripts\\python.exe cuadros\\snapshot_paraguay.py --fecha 2026-11-01 --hora 15
    .venv\\Scripts\\python.exe cuadros\\snapshot_paraguay.py --fecha 2026-11-01 --hora 15 --ficha
    .venv\\Scripts\\python.exe cuadros\\snapshot_paraguay.py --fecha 2026-11-01 --hora 15 --sin-borde
    .venv\\Scripts\\python.exe cuadros\\snapshot_paraguay.py --fecha 2026-11-01 --hora 15 --firms --ficha
    .venv\\Scripts\\python.exe cuadros\\snapshot_paraguay.py --help   # no toca la red

Salida: `snapshot_paraguay_<AAAA-MM-DDTHHMM>_<PX>px[_ficha][_firms].png`.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "comun"))
from ficha_mapa import (anillos, contorno_union, FIRMA, BBox,  # noqa: E402
                        dibujar as dibujar_ficha)
from firms import (CELDA_FOCO, RADIO_FOCO, VENTANAS, agrupar,  # noqa: E402
                   color_foco, etiqueta, factor_gravedad, filtrar, leer,
                   nombre_csv, ventana)
from paraguay import (CAPA, MARGEN, caja_geojson, crudo_mas_nuevo,  # noqa: E402
                      es_diaria, nombre_capa, nombre_captura, px_para_mpp,
                      solo_paraguay, ts_de_crudo)
from rutas import SALIDAS  # noqa: E402

#: Cobertura: un polígono por departamento (también dibuja las divisiones).
GEOJSON = RAIZ / "datos" / "paraguay.json"
#: Contorno nacional limpio para el modo "solo borde" (el mismo de NISAR).
GEOJSON_PAIS = RAIZ / "datos" / "paraguay_gadm.json"

FECHA = "2026-11-01"
HORA = 15
MINUTO = 0
PX = 3600
# El contorno va en negro; el grosor automático crece con el lado de la captura.
BORDE_COLOR = "#000000"
BORDE_ANCHO = 0.0                      # 0 = automático (2 px por cada 1200 px de lado)
SOMBRA_ANCHO = 2.4
SOMBRA_ALFA = 55


def _anillos(geometria) -> list[list[tuple[float, float]]]:
    """Anillos exteriores e interiores de un Polygon o MultiPolygon."""
    tipo = geometria.get("type")
    coordenadas = geometria.get("coordinates", [])
    poligonos = [coordenadas] if tipo == "Polygon" else coordenadas
    anillos: list[list[tuple[float, float]]] = []
    for poligono in poligonos:
        for anillo in poligono:
            anillos.append([(float(p[0]), float(p[1])) for p in anillo])
    return anillos


def _anillos_pais(datos: dict) -> list[list[tuple[float, float]]]:
    """Contorno exterior del país a partir de los polígonos que lo componen.

    El GeoJSON nuevo trae un polígono por departamento. Unirlos con shapely deja
    el contorno nacional limpio (sin las costuras internas); si shapely falla, el
    llamador cae a dibujar todos los anillos como borde exterior.
    """
    try:
        from shapely.geometry import shape
        from shapely.ops import unary_union
        from shapely.validation import make_valid

        geometrias = []
        for feature in datos.get("features", []):
            geometria = feature.get("geometry")
            if geometria:
                geometrias.append(make_valid(shape(geometria)))
        if not geometrias:
            return []
        return _anillos(unary_union(geometrias).__geo_interface__)
    except Exception:
        return []


def _a_pixel(lon: float, lat: float, caja, lado: int, escala: int,
             alto: int | None = None) -> tuple[float, float]:
    """Proyección lineal lon/lat -> píxel (la imagen de GIBS es EPSG:4326).

    `lado` es el ancho; `alto` sólo hace falta cuando la captura no es cuadrada
    (GeoColor recorta a la caja, que no lo es).
    """
    o, s, e, n = caja
    alto = alto or lado
    x = (lon - o) / (e - o) * lado * escala
    y = (n - lat) / (n - s) * alto * escala
    return x, y


def dibujar_borde(imagen: Image.Image, caja, geojson: Path, lado: int,
                  color: str = BORDE_COLOR, ancho: float = BORDE_ANCHO,
                  sombra: bool = False, departamentos: bool = False,
                  geojson_pais: Path | None = None) -> Image.Image:
    """Dibuja el contorno de Paraguay sobre la captura, con antialias.

    Con `departamentos` se agregan las divisiones administrativas como líneas
    finas y el contorno nacional queda más grueso. Sin la bandera se dibuja sólo
    el borde del país: la captura limpia no gana costuras internas.

    `geojson_pais` es el contorno nacional limpio (el de NISAR). Si no se pasa,
    se usa la unión de los polígonos de `geojson`; la unión puede dejar costuras
    internas cuando los departamentos no comparten los vértices exactos.
    """
    # A 2x un lado de 7600 px pide ~1 GB; arriba de 4000 se dibuja 1:1.
    escala = 2 if lado <= 4000 else 1
    capa = Image.new("RGBA", (lado * escala, lado * escala), (0, 0, 0, 0))
    lapiz = ImageDraw.Draw(capa)

    datos = json.loads(Path(geojson).read_text(encoding="utf-8"))
    todos = []
    for feature in datos.get("features", []):
        todos.extend(_anillos(feature.get("geometry", {})))
    if geojson_pais is not None:
        pais = json.loads(Path(geojson_pais).read_text(encoding="utf-8"))
        exteriores = []
        for feature in pais.get("features", []):
            exteriores.extend(_anillos(feature.get("geometry", {})))
    else:
        exteriores = _anillos_pais(datos) or todos

    grosor = ancho if ancho > 0 else max(2.0, lado / 1200)
    trazo = max(1, round(grosor * escala))
    fino = max(1, round(grosor * 0.55 * escala))

    def traza(anillos, grosor_trazo: int) -> None:
        for anillo in anillos:
            puntos = [_a_pixel(lon, lat, caja, lado, escala) for lon, lat in anillo]
            if len(puntos) < 3:
                continue
            if sombra:
                # Un filo oscuro debajo del blanco: la línea se lee sobre la nube.
                lapiz.line(puntos, fill=(0, 0, 0, SOMBRA_ALFA),
                           width=grosor_trazo + round(SOMBRA_ANCHO * escala),
                           joint="curve")
            lapiz.line(puntos, fill=color, width=grosor_trazo, joint="curve")

    if departamentos:
        # Las costuras internas van más finas: el país manda sobre el detalle.
        traza(todos, fino)
    traza(exteriores, trazo)

    capa = capa.resize((lado, lado), Image.LANCZOS)
    salida = imagen.convert("RGBA").copy()
    salida.alpha_composite(capa)
    return salida.convert("RGB")


def _punto(lapiz: ImageDraw.ImageDraw, x: float, y: float, radio: float,
           color: tuple[int, int, int]) -> None:
    """Un foco: halo oscuro, cuerpo por confianza y núcleo casi blanco."""
    halo = radio * 1.7
    lapiz.ellipse([x - halo, y - halo, x + halo, y + halo], fill=(0, 0, 0, 60))
    lapiz.ellipse([x - radio, y - radio, x + radio, y + radio], fill=(*color, 215))
    nucleo = max(1.0, radio * 0.45)
    lapiz.ellipse([x - nucleo, y - nucleo, x + nucleo, y + nucleo],
                  fill=(255, 248, 220, 235))


def dibujar_focos(imagen: Image.Image, caja, focos, lado: int,
                  alto: int | None = None) -> Image.Image:
    """Superpone los focos de calor sobre la captura, con la misma proyección.

    Lo usan el Snapshot (imagen cuadrada) y GeoColor (recorte rectangular).
    """
    alto = alto or lado
    escala = 2 if max(lado, alto) <= 4000 else 1
    capa = Image.new("RGBA", (lado * escala, alto * escala), (0, 0, 0, 0))
    lapiz = ImageDraw.Draw(capa)
    base = max(2.5, min(lado, alto) * RADIO_FOCO)
    posiciones = [_a_pixel(foco.lon, foco.lat, caja, lado, escala, alto)
                  for foco in focos]
    celda = max(3.0, min(lado, alto) * CELDA_FOCO) * escala
    for foco, x, y in agrupar(focos, posiciones, celda):
        # El FRP manda el tamaño, con techo: un foco de 200 MW no tapa la captura.
        radio = base * factor_gravedad(foco)
        _punto(lapiz, x, y, radio * escala, color_foco(foco.confianza))
    capa = capa.resize((lado, alto), Image.LANCZOS)
    salida = imagen.convert("RGBA").copy()
    salida.alpha_composite(capa)
    return salida.convert("RGB")


def _fuente(lado: int):
    """Fuente del crédito y de la leyenda; `None` si no hay ninguna instalada."""
    from estilo import ruta_fuente

    try:
        return ImageFont.truetype(ruta_fuente(True), max(12, round(lado * 0.011)))
    except OSError:
        return None


def _texto(imagen: Image.Image, texto: str, lado: int,
           izquierda: bool) -> Image.Image:
    """Texto con sombra abajo, alineado a la izquierda o a la derecha."""
    fuente = _fuente(lado)
    if fuente is None:
        return imagen
    dibujo = ImageDraw.Draw(imagen)
    margen = round(lado * 0.012)
    caja = dibujo.textbbox((0, 0), texto, font=fuente)
    x = margen if izquierda else lado - margen - (caja[2] - caja[0])
    y = lado - margen - (caja[3] - caja[1])
    dibujo.text((x + 2, y + 2), texto, font=fuente, fill=(0, 0, 0, 170))
    dibujo.text((x, y), texto, font=fuente, fill=(255, 255, 255, 235))
    return imagen


def _credito(imagen: Image.Image, texto: str, lado: int) -> Image.Image:
    """Crédito discreto abajo a la derecha (opcional)."""
    return _texto(imagen, texto, lado, izquierda=False)


def _leyenda(imagen: Image.Image, texto: str, lado: int) -> Image.Image:
    """Leyenda de los focos abajo a la izquierda, para no pisar el crédito."""
    return _texto(imagen, texto, lado, izquierda=True)


def componer(crudo: Path, caja, geojson: Path, lado: int, borde: bool = True,
             color: str = BORDE_COLOR, ancho: float = BORDE_ANCHO,
             sombra: bool = False, credito: str = "", focos=(),
             rotulo: str = "", ficha: bool = False, firma: str = FIRMA,
             capa: str = CAPA, t: datetime | None = None,
             geojson_pais: Path | None = GEOJSON_PAIS) -> Image.Image:
    with Image.open(crudo) as origen:
        imagen = origen.convert("RGB")
    if imagen.size != (lado, lado):
        raise SystemExit(f"{crudo.name}: {imagen.size[0]}x{imagen.size[1]}, "
                         f"se esperaba {lado}x{lado}. Revisá --px/margen.")
    # Con ficha el contorno lo dibuja la ficha, una sola vez, SIEMPRE: el toggle
    # "Dibujar el contorno" queda deshabilitado porque la ficha ya usa el GeoJSON
    # con los departamentos. Sin ficha, el toggle dibuja solo el país.
    if borde and not ficha:
        imagen = dibujar_borde(imagen, caja, geojson, lado, color, ancho, sombra,
                               departamentos=False, geojson_pais=geojson_pais)
    if focos:
        imagen = dibujar_focos(imagen, caja, focos, lado)
    if ficha:
        # La ficha manda: contorno nacional y departamentos salen del MISMO
        # GeoJSON (`paraguay.json`), así el borde no se dibuja dos veces y las
        # costuras son continuas. La firma reemplaza al crédito viejo.
        pais = contorno_union(geojson)
        departamentos = anillos(geojson)
        imagen = dibujar_ficha(
            imagen, lado, BBox(*caja), t=t or datetime.now(),
            titulo="PARAGUAY · SNAPSHOT SATELITAL",
            producto=nombre_capa(capa), firma=firma or credito, rotulo=rotulo,
            diario=es_diaria(capa), pais=pais, departamentos=departamentos)
    else:
        if rotulo:
            imagen = _leyenda(imagen, rotulo, lado)
        if credito:
            imagen = _credito(imagen, credito, lado)
    return imagen


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Compone la captura de Paraguay (GIBS + contorno del país).")
    ap.add_argument("--fecha", default=FECHA,
                    help=f"día UTC de la captura (por defecto {FECHA})")
    ap.add_argument("--hora", type=int, default=HORA,
                    help=f"hora UTC 0-23 (por defecto {HORA})")
    ap.add_argument("--minuto", type=int, default=MINUTO,
                    help=f"minuto UTC 0-59 (por defecto {MINUTO})")
    ap.add_argument("--capa", default=CAPA,
                    help=f"capa del crudo, p. ej. truecolor, noaa21_m11i2i1 o "
                         f"geocolor (por defecto {CAPA})")
    ap.add_argument("--px", type=int, default=None,
                    help=f"lado de la captura en píxeles (por defecto {PX})")
    ap.add_argument("--mpp", type=float,
                    help="metros por píxel (el mismo que usó la descarga)")
    ap.add_argument("--margen", type=float, default=MARGEN,
                    help=f"margen alrededor del país (por defecto {MARGEN})")
    ap.add_argument("--geojson", default=str(GEOJSON),
                    help="GeoJSON de cobertura y divisiones (paraguay.json)")
    ap.add_argument("--geojson-pais", default=str(GEOJSON_PAIS),
                    help="contorno nacional limpio para el borde "
                         "(paraguay_gadm.json, el de NISAR)")
    ap.add_argument("--entrada", help="carpeta donde buscar el crudo "
                                       "(por defecto, la de salida)")
    ap.add_argument("--crudo", help="PNG crudo de GIBS (por defecto, el que deja "
                                    "descargar/snapshot_paraguay.py)")
    ap.add_argument("--ultima", action="store_true",
                    help="el instante sale del nombre del crudo (última disponible)")
    ap.add_argument("--sin-borde", action="store_true",
                    help="no dibujar el contorno del país")
    ap.add_argument("--borde-color", default=BORDE_COLOR,
                    help=f"color del contorno (por defecto {BORDE_COLOR})")
    ap.add_argument("--borde-ancho", type=float, default=BORDE_ANCHO,
                    help="grosor del contorno en px; 0 = automático según el lado")
    ap.add_argument("--sombra", action="store_true",
                    help="filo oscuro debajo del contorno (para líneas claras)")
    ap.add_argument("--ficha", action="store_true",
                    help="agrega título, marco, escala, ciudades, norte, "
                         "coordenadas y firma (sin la bandera sale limpia)")
    ap.add_argument("--firma", default=FIRMA,
                    help=f"firma del pie de la ficha (por defecto {FIRMA!r}; "
                         f"también CLIMATE3D_FIRMA)")
    ap.add_argument("--credito", default="", help="texto de crédito (opcional)")
    ap.add_argument("--firms", action="store_true",
                    help="superpone los focos de calor de NASA FIRMS "
                         "(los deja descargar/firms.py en la carpeta de entrada)")
    ap.add_argument("--firms-ventana", default=VENTANAS[0], choices=VENTANAS,
                    help="ventana de focos: dia = día UTC completo (default), "
                         "o horas a cada lado del slot")
    ap.add_argument("--firms-alcance", default="completo",
                    choices=("completo", "paraguay"),
                    help="completo = todos los focos del área; paraguay = sólo los "
                         "que caen dentro del país")
    ap.add_argument("--firms-entrada",
                    help="carpeta donde está el CSV de focos "
                         "(por defecto, la misma de --entrada)")
    ap.add_argument("--salidas", help="carpeta de salida (por defecto comun.rutas.SALIDAS)")
    ap.add_argument("--out", help="alias de --salidas")
    args = ap.parse_args(argv)

    try:
        dia = date.fromisoformat(args.fecha)
    except ValueError:
        raise SystemExit(f"--fecha inválida: {args.fecha!r} (se espera YYYY-MM-DD).")
    t = datetime(dia.year, dia.month, dia.day, args.hora, args.minuto)
    caja = caja_geojson(Path(args.geojson), args.margen)
    if args.mpp:
        args.px = px_para_mpp(caja, args.mpp)
    elif not args.px:
        args.px = PX
    salidas = Path(args.salidas or args.out or SALIDAS)
    salidas.mkdir(parents=True, exist_ok=True)

    entrada = Path(args.entrada) if args.entrada else salidas
    if args.crudo:
        crudo = Path(args.crudo)
    else:
        encontrado = crudo_mas_nuevo(entrada, args.capa, args.px)
        if encontrado is None:
            raise SystemExit(
                f"No hay crudos en {entrada}. Corré primero:\n"
                f"  .venv\\Scripts\\python.exe descargar\\snapshot_paraguay.py "
                f"--fecha {args.fecha} --hora {args.hora} --px {args.px} "
                f"--out \"{entrada}\"")
        crudo = encontrado

    if getattr(args, "ultima", False):
        # Sin --ultima el instante es el que pidió el usuario; con --ultima manda
        # el nombre del crudo, que es el gránulo que GIBS realmente tenía.
        del_crudo = ts_de_crudo(crudo.name)
        if del_crudo is not None:
            t = del_crudo

    focos = []
    rotulo = ""
    if args.firms:
        desde, hasta = ventana(t, args.firms_ventana)
        carpeta_focos = (Path(args.firms_entrada) if args.firms_entrada else entrada)
        csv_focos = carpeta_focos / nombre_csv(t, args.firms_ventana)
        if not csv_focos.is_file():
            print(f"  aviso: no hay focos en {csv_focos}; la captura sale sin overlay")
        else:
            focos = filtrar(leer(csv_focos), desde, hasta)
            if args.firms_alcance == "paraguay":
                focos = solo_paraguay(focos)
            cuando_focos = etiqueta(t, args.firms_ventana)
            print(f"focos FIRMS: {len(focos)} ({cuando_focos})")
            if focos:
                rotulo = f"Focos FIRMS · {cuando_focos} · {len(focos)}"

    imagen = componer(crudo, caja, Path(args.geojson), args.px,
                      borde=not args.sin_borde, color=args.borde_color,
                      ancho=args.borde_ancho, sombra=args.sombra,
                      credito=args.credito, focos=focos, rotulo=rotulo,
                      ficha=args.ficha, firma=args.firma, capa=args.capa, t=t,
                      geojson_pais=Path(args.geojson_pais))

    variantes = "_".join(parte for parte in (
        "ficha" if args.ficha else "",
        "firms" if args.firms else "",
    ) if parte)
    destino = salidas / nombre_captura(args.capa, t, args.px, variantes)
    tmp = destino.with_suffix(".png.parcial")
    imagen.save(tmp, format="PNG")
    tmp.replace(destino)
    print(f"Captura: {destino} ({imagen.size[0]}x{imagen.size[1]} px, "
          f"{destino.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
