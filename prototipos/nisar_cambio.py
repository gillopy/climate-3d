"""Cambio de cobertura NISAR: ΔHV entre dos fechas del mismo track/frame.

La deforestacion y la cicatriz de incendio se ven como una caida del
backscatter cross-pol (HV) cuando el volumen del dosel pasa a superficie. El
script recorta las dos escenas en la misma grilla, promedia speckle (multilook
en potencia), calcula ΔHV en dB, le resta el corrimiento global del par, aplica
una mayoria 3x3 para no contar pixeles aislados y escribe:

- un PNG (delta, mascara sobre HV o composicion RGB),
- en el modo ``comparar``, las dos capas sueltas (``*_antes.png`` y
  ``*_despues.png``) que alimentan el comparador de barrido del visor,
- un JSON con hectareas de perdida/ganancia y los umbrales usados,
- con ``--mascara-out``, la mascara de perdida como GeoJSON en EPSG:4326, que es
  el poligono que el visor cruza con el catastro del SNC,
- con ``--catastro``, los limites de las parcelas del SNC dibujados sobre el
  resultado (panel despues y compuesto) con el numero del inmueble y su perdida.

Dos cosas que el producto anterior no hacia y que dominan el resultado:

1. **Normalizacion por el corrimiento del par.** Dos pasadas no salen con el
   mismo nivel: calibracion, humedad y version de procesamiento mueven el
   histograma 3-4 dB. Un umbral fijo sin restar ese offset pinta el offset
   como perdida (el par 2026-06-28 -> 2026-08-27 venia 3,7 dB mas oscuro y
   marcaba el 37 % del area). La mediana de ΔHV es el offset.
2. **Multilook.** A 10 m el pixel es de una sola mirada: el ruido de speckle
   tiene σ ≈ 3-4 dB, mas grande que cualquier umbral util. Promediar en
   potencia (nunca en dB) a ~50 m baja σ a ~1,5 dB y deja el umbral por
   encima del piso de ruido.
3. **Confirmacion temporal.** Un desmonte no vuelve. `--confirmar-temporal N`
   vuelve a medir la caida contra el mismo baseline en las N fechas
   posteriores del mismo track/frame que ya estan en disco (no descarga nada):
   el pixel sobrevive solo si sigue `--umbral` dB por debajo. `--recuperacion-db`
   permite aflojar cuanto puede achicarse la caida.
4. **Baseline temporal.** `--baseline N` reemplaza la escena "antes" por la
   mediana de N fechas en potencia (la de --antes incluida) del mismo
   track/frame ya en disco, sin descargar nada: la anomalia de humedad de una
   sola pasada deja de definir la referencia, y el piso de bosque se mide
   sobre la mediana. `--cov-max X` aparta de la perdida los pixeles que ya
   oscilaban entre fechas (pulso de inundacion, rotacion agricola).
5. **Guard de inundacion.** La caida de HV con SUBIDA de HH es la firma del
   agua bajo el dosel (doble rebote), no un desmonte: es el error #1 que el
   paper de L-band admite para sus detecciones. `--guardia-hh X` aparta esa
   firma como clase propia (celeste en el mapa) y nunca la cuenta como
   deforestacion; sin HH en el par, se apaga con aviso.
6. **Detector ndvi.** En bosque denso con desmontes sub-hectarea (Mbaracayu)
   el HV satura y diluye el parche: la caida de NDVI es el detector y el
   radar CORROBORA a tolerancia de geolocalizacion. `--detector ndvi`
   pinta rojo la perdida optica con candidato de HV a +-20 m y naranja la
   perdida solo optica; exige los compuestos de Sentinel-2 (los pide solo).

El indice de cambio sigue siendo ΔHV: medido contra la referencia NDVI de
Sentinel-2 en la caja del Este, da AUC 0,71 con multilook 5x5. RFDI (el indice
que la literatura L-band prefiere sobre bosque amazonico denso) aca discrimina
peor que el azar (AUC 0,41-0,47), asi que no se usa como detector.

Ojo: un incendio puede iluminar HH al principio; este producto mira HV, que es
la banda que el SAR Handbook marca como sensible al volumen del bosque.

    .venv\\Scripts\\python.exe prototipos\\nisar_cambio.py \
        --antes ANTES.h5 --despues DESPUES.h5 \
        --bbox -55.6,-24.5,-55.2,-23.9 --px 2400 --out cambio.png
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "comun"))

import nisar  # noqa: E402
import agua  # noqa: E402
import cambio_serie  # noqa: E402
import hls  # noqa: E402
import optico  # noqa: E402
import sentinel2  # noqa: E402

ROJO = np.array([205, 35, 35], dtype=np.uint8)
NARANJA = np.array([222, 138, 58], dtype=np.uint8)
AZUL = np.array([45, 95, 205], dtype=np.uint8)
CELESTE = np.array([36, 178, 187], dtype=np.uint8)


def nivel_evidencia(optico_confirmado: bool, persistente: bool) -> tuple[str, str]:
    """Return an evidence label without presenting it as ground truth."""
    if optico_confirmado and persistente:
        return "high_confidence_candidate", "radar persistent + optical-supported; not field truth"
    if optico_confirmado:
        return "optical_supported", "radar change supported by optical vegetation loss; not field truth"
    if persistente:
        return "persistent_radar_candidate", "radar change persists in later local observations"
    return "radar_candidate", "single radar pair; no persistence or optical support"


def aviso_crid(antes: str, despues: str) -> str | None:
    """Motivo de un par con CRID mixto, o None si no hay que avisar.

    El CRID es la version de procesamiento del granulo. Reprocesar mueve la
    calibracion radiometrica parejo en las dos polarizaciones (~3,3 dB entre
    P05023 y P05036) y el salto se lee como un cambio de terreno. Sin alguna de
    las dos versiones no se puede afirmar que el par las mezcle, asi que no se
    avisa.
    """
    if not antes or not despues or antes == despues:
        return None
    return (
        f"CRID mixto: antes {antes} vs despues {despues}; "
        "el salto puede ser de reprocesamiento, no del terreno"
    )


def _guardar_panel(
    ruta: Path,
    rgb: np.ndarray,
    px: int,
    parcelas: list[dict] | None = None,
    *,
    epsg: int | None = None,
    x0: float | None = None,
    x1: float | None = None,
    y0: float | None = None,
    y1: float | None = None,
) -> Path:
    """Guarda una capa suelta del comparador: sin pie ni barra de escala.

    El compuesto lleva las dos capas juntas y un pie con la leyenda; el visor
    necesita cada capa por separado para el barrido. Se guardan al tamano que
    ocupan dentro del compuesto para no duplicar el peso del PNG.
    """
    from PIL import Image  # import local: solo lo usa el modo comparar

    alto, ancho = rgb.shape[:2]
    ancho_salida, alto_salida = nisar.dimensiones(ancho, alto, px)
    imagen = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")
    if (ancho_salida, alto_salida) != (ancho, alto):
        imagen = imagen.resize((ancho_salida, alto_salida), Image.LANCZOS)
    if parcelas and epsg is not None and None not in (x0, x1, y0, y1):
        nisar.dibujar_parcelas(
            imagen,
            parcelas,
            epsg=int(epsg),
            x0=float(x0),
            x1=float(x1),
            y0=float(y0),
            y1=float(y1),
        )
    ruta.parent.mkdir(parents=True, exist_ok=True)
    imagen.save(ruta, "PNG", optimize=True)
    return ruta


# Seleccion del proveedor optico en modo `auto`: fecha, resolucion y nubes se
# comparan en la misma escala, en "dias equivalentes". 10 m cuesta 1,2 dias y
# 30 m cuesta 3,6, asi que un Sentinel-2 a 2 dias le gana a un HLS del mismo dia
# y a 3 dias pierde. Sin este criterio, `auto` elegia por fecha y descartaba los
# 10 m por una diferencia que no cambia el color.
PESO_DIA = 1.0
PESO_METRO = 0.12
PESO_NUBE = 0.05

#: Caida de NDVI que se exige a una candidata (sin senal de radar). La
#: confirmacion se conforma con `--dndvi`; una candidata no tiene respaldo
#: estructural, asi que sin una caida mayor solo pinta estacionalidad.
DNDVI_CANDIDATA = 0.30


def _dias_de(item, fecha) -> float:
    """Dias entre la escena y la fecha pedida; infinito si no declara fecha."""
    momento = getattr(item, "datetime", None)
    if momento is None:
        return float("inf")
    return float(abs((momento.date() - fecha).days))


def _puntaje(dias: float, nubes: float, mpp: float) -> float:
    """Costo de una escena optica; menos es mejor.

    La resolucion pesa como dias equivalentes para compararla con la cercania
    temporal en la misma unidad, y la nubosidad como fraccion de dia: 40 % de
    nubes cuesta 2 dias.
    """
    return dias * PESO_DIA + mpp * PESO_METRO + nubes * PESO_NUBE


def _misma_pasada(a, b) -> bool:
    """Misma orbita: mismo dia y hora, distinta tile.

    La caja del visor es grande y cruza 2-3 tiles de la pasada. El color real
    tiene que componerlas juntas: con una sola, media imagen queda vacia y la
    costura del borde de tile aparece en el medio, como si el optico estuviera
    en otra zona.
    """
    hora_a = getattr(a, "datetime", None)
    hora_b = getattr(b, "datetime", None)
    if hora_a is None or hora_b is None:
        return a is b
    return abs(hora_a - hora_b) <= timedelta(hours=1)


def _nubes_pasada(items) -> float:
    """Nubosidad media de una pasada; 100 si no declara.

    Se promedia en vez de tomar el minimo: una sola tile limpia no hace limpia
    a la pasada, y el NDVI y el color tienen que puntuar con la misma cuenta.
    """
    valores = [
        float(getattr(item, "properties", {}).get("eo:cloud_cover", 100.0))
        for item in items
    ]
    return sum(valores) / max(1, len(valores))


def _perdida_ndvi(ndvi_pre, ndvi_post, pre_bosque, ndvi_bosque: float, dndvi: float):
    """Caida de NDVI que cuenta como perdida de bosque.

    Exige que el pixel fuera bosque segun el radar (`pre_bosque`). El NDVI del
    "antes" incluye cultivos verdes que en el "despues" estan cosechados: caen
    igual que un desmonte. Sin esta puerta, el par enero/noviembre del Este
    pintaba 50.911 ha de perdida optica; con ella quedan 4.199.
    """
    return (
        np.isfinite(ndvi_pre)
        & np.isfinite(ndvi_post)
        & pre_bosque
        & (ndvi_pre >= float(ndvi_bosque))
        & ((ndvi_post - ndvi_pre) <= -float(dndvi))
    )


def _es_candidata(perdida_optica, corroborado_radar, ndvi_pre, ndvi_post, dndvi_candidata: float):
    """Perdida optica sin radar que igual se pinta.

    Una candidata no tiene respaldo estructural, asi que se le exige una caida
    mayor que a la confirmacion: con el umbral de confirmacion pintaba 3.790 ha
    de estacionalidad en el par enero/noviembre del Este.
    """
    return (
        perdida_optica
        & ~corroborado_radar
        & ((ndvi_post - ndvi_pre) <= -float(dndvi_candidata))
    )


def _pasada_mas_completa(items, fecha):
    """Tiles de UNA sola orbita: la que mas cubre la caja.

    `buscar_items` ordena por nubosidad global, asi que dentro del limite de
    items mezcla tiles de dias distintos. Componer dos fechas en la misma
    mediana cambia el indice, y el tile que queda afuera deja un rectangulo
    negro en la esquina. Se agrupa por pasada (mismo dia y hora, ver
    `_misma_pasada`) y se elige la que trae mas tiles; a igualdad, la mas
    cercana a la fecha pedida y despues la mas limpia.
    """
    grupos: list[list] = []
    for item in items:
        for grupo in grupos:
            if _misma_pasada(grupo[0], item):
                grupo.append(item)
                break
        else:
            grupos.append([item])
    if not grupos:
        return items

    def clave(lote):
        return (-len(lote), _dias_de(lote[0], fecha), _nubes_pasada(lote))

    return min(grupos, key=clave)


def _candidatos_opticos(
    fecha,
    proveedores,
    buscar,
    max_items: int,
    solo: str | None = None,
    pareja: str | None = None,
) -> tuple[list[tuple], list[str]]:
    """Proveedores que cubren la fecha, puntuados de mejor a peor.

    Con `pareja`, el proveedor tiene que cubrir las DOS fechas: elegir por una
    sola y forzar la otra deja el par mezclando sensores (30 m de HLS con 10 m
    de Sentinel-2 corre el NDVI ~0,3 justo por el cambio de sensor). Por eso la
    pareja descarta al que no la tiene y su cercania suma al puntaje: uno que la
    cubre con una fecha malisima no le gana a uno parejo.

    `buscar` es la busqueda memoizada por proveedor y fecha; devuelve
    ``(candidatos, motivos)`` donde cada candidato es
    ``(puntaje, nombre, modulo, kwargs, items)`` con los items de `fecha`.
    """
    fecha_texto = fecha.isoformat()
    fecha_par = (
        datetime.strptime(pareja[:10], "%Y-%m-%d").date() if pareja else None
    )
    motivos: list[str] = []
    candidatos: list[tuple] = []
    for nombre, modulo, sensor, mpp in proveedores:
        if solo and nombre != solo:
            continue
        if not modulo.DISPONIBLE:
            motivos.append(f"{nombre}: faltan dependencias")
            continue
        kwargs = {"sensor": sensor} if sensor else {}
        # Margen de tiles: la caja cruza 4 y el limite por nubosidad puede
        # traer escenas de otra fecha en lugar de la cuarta tile de la pasada.
        maximo = max(int(max_items) * 2, 8)
        try:
            items = buscar(nombre, modulo, fecha, kwargs, maximo)
        except Exception as exc:  # noqa: BLE001 - provider optional
            motivos.append(f"{nombre}: {type(exc).__name__}: {exc}")
            continue
        if not items:
            motivos.append(f"sin {nombre} cerca de {fecha_texto}")
            continue
        # Una sola pasada: mezclar dias en la mediana cambia el NDVI.
        items = _pasada_mas_completa(items, fecha)
        cercano = optico.ordenar_por_cercania(items, fecha)[0]
        # El compuesto usa varios items: la nubosidad que importa es la de la
        # pasada completa, no la de una tile limpia.
        nubes = _nubes_pasada(items)
        puntaje = _puntaje(_dias_de(cercano, fecha), nubes, mpp)
        if fecha_par is not None:
            try:
                items_par = buscar(nombre, modulo, fecha_par, kwargs, maximo)
            except Exception as exc:  # noqa: BLE001 - provider optional
                motivos.append(f"{nombre}: {type(exc).__name__}: {exc}")
                continue
            if not items_par:
                motivos.append(f"{nombre}: no cubre {pareja[:10]}")
                continue
            items_par = _pasada_mas_completa(items_par, fecha_par)
            cercano_par = optico.ordenar_por_cercania(items_par, fecha_par)[0]
            puntaje = _puntaje(_dias_de(cercano, fecha), nubes, mpp) + _puntaje(
                _dias_de(cercano_par, fecha_par), _nubes_pasada(items_par), mpp
            )
        candidatos.append((puntaje, nombre, modulo, kwargs, items))
    candidatos.sort(key=lambda c: c[0])
    return candidatos, motivos


def _px_compuesto(forma) -> int:
    """Ancho en px del compuesto ``comparar``: dos paneles mas la separacion."""
    ancho = int(forma[1])
    separacion = max(6, ancho // 150)
    return min(4096, 2 * ancho + separacion)


def _px_panel(forma) -> int:
    """Ancho en px de cada panel del compuesto ``comparar``.

    El color real es la capa hermana del panel del barrido: se guarda con este
    mismo valor para que las dos salgan al mismo tamano y el visor no las
    reescale distinto.
    """
    return max(1, _px_compuesto(forma) // 2)


def _ha_texto(hectareas: float) -> str:
    """Hectareas con el formato del pie: 929 ha, 2,3 ha."""
    if hectareas >= 100:
        return f"{hectareas:,.0f}".replace(",", ".") + " ha"
    if hectareas >= 10:
        return f"{hectareas:.0f} ha"
    return f"{hectareas:.1f}".replace(".", ",") + " ha"


def _clave_parcela(props: dict) -> tuple[str, str]:
    """(etiqueta, valor) del inmueble: finca, padrón o código catastral."""
    finca = str(props.get("finca") or "").strip()
    padron = str(props.get("padron") or "").strip()
    codigo = str(props.get("ccatastral") or "").strip()
    if finca and finca != "0":
        return "finca", finca
    if padron and padron != "0":
        return "padrón", padron
    return "parcela", codigo


def _parcelas_dibujo(
    indice: Path,
    *,
    epsg: int,
    xs: np.ndarray,
    ys: np.ndarray,
    perdida: np.ndarray,
    min_ha: float = 0.0,
) -> list[dict]:
    """Parcelas del SNC dentro del recorte, con la pérdida que cae adentro.

    El cruce es por pixel: se cuentan los centros de pixel de la mascara que caen
    dentro de cada parcela (shapely, vectorizado). La etiqueta va sobre el centro
    de la perdida de esa parcela, no sobre el centro del predio: el numero tiene
    que quedar pegado a la mancha roja que explica.

    ``min_ha`` es el filtro del visor ("Solo parcelas con perdida"): descarta las
    que pierden menos que ese minimo, incluidas las que no pierden nada y por eso
    se dibujan en gris.
    """
    import catastro as catastro_snc
    from pyproj import Transformer
    from shapely import contains_xy, transform as transformar_geom

    filas, columnas = perdida.shape
    mpp_x = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
    mpp_y = abs(float(ys[-1] - ys[0])) / max(1, len(ys) - 1)
    x_izq, x_der = float(xs[0]), float(xs[-1])
    y_arr, y_aba = float(ys[0]), float(ys[-1])

    a_utm = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    a_grados = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)

    def _a_utm(coordenadas: np.ndarray) -> np.ndarray:
        x, y = a_utm.transform(coordenadas[:, 0], coordenadas[:, 1])
        return np.column_stack([x, y])

    caja = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
    margen = 2.0 * max(mpp_x, mpp_y)
    oeste, sur, este, norte = caja.transform_bounds(
        x_izq - margen, y_aba - margen, x_der + margen, y_arr + margen, densify_pts=21
    )

    try:
        candidatas = catastro_snc.parcelas(indice, (oeste, sur, este, norte))
    except (FileNotFoundError, ValueError) as exc:
        print(f"aviso: sin catastro para dibujar ({exc})")
        return []

    dibujo: list[dict] = []
    con_perdida = 0
    for parcela in candidatas:
        poligono = transformar_geom(parcela.geometry, _a_utm)
        if poligono.is_empty:
            continue
        minx, miny, maxx, maxy = poligono.bounds
        if maxx < x_izq or minx > x_der or maxy < y_aba or miny > y_arr:
            continue
        c0 = max(0, int(np.floor((minx - x_izq) / mpp_x)))
        c1 = min(columnas, int(np.ceil((maxx - x_izq) / mpp_x)) + 1)
        r0 = max(0, int(np.floor((y_arr - maxy) / mpp_y)))
        r1 = min(filas, int(np.ceil((y_arr - miny) / mpp_y)) + 1)
        pixeles = 0
        centro_perdida = None
        if c1 > c0 and r1 > r0:
            ventana = perdida[r0:r1, c0:c1]
            if ventana.any():
                malla_x, malla_y = np.meshgrid(xs[c0:c1], ys[r0:r1])
                dentro = contains_xy(poligono, malla_x, malla_y) & ventana
                pixeles = int(dentro.sum())
                if pixeles:
                    centro_perdida = _centro_perdida(malla_x, malla_y, dentro)
        perdida_ha = pixeles * mpp_x * mpp_y / 10_000.0
        if perdida_ha < min_ha:
            continue
        area_ha = parcela.area_m2 / 10_000.0
        fraccion = perdida_ha / area_ha if area_ha > 0 else 0.0
        anillos = _anillos_grados(parcela.geometry)
        if not anillos:
            continue
        if pixeles:
            con_perdida += 1
            color = (
                (239, 68, 68)
                if fraccion >= 0.25
                else (251, 146, 60)
                if fraccion >= 0.05
                else (250, 204, 21)
            )
            etiqueta, valor = _clave_parcela(parcela.props)
            centro = None
            if centro_perdida is not None:
                lon, lat = a_grados.transform(centro_perdida[0], centro_perdida[1])
                centro = (float(lon), float(lat))
            dibujo.append(
                {
                    "anillos": anillos,
                    "color": color,
                    "grosor": 3,
                    "etiqueta": f"{etiqueta} {valor} · {_ha_texto(perdida_ha)}"
                    if valor
                    else _ha_texto(perdida_ha),
                    "centro": centro,
                    "perdida_ha": perdida_ha,
                }
            )
        else:
            dibujo.append(
                {
                    "anillos": anillos,
                    "color": (196, 202, 210),
                    "grosor": 1,
                    "perdida_ha": 0.0,
                }
            )

    # Las etiquetas se reparten en orden de pérdida: la mancha más grande elige
    # primero el lugar y las chicas se conforman con el que queda.
    dibujo.sort(key=lambda item: -float(item.get("perdida_ha") or 0.0))
    print(
        f"catastro: {len(dibujo)} parcelas en la caja, "
        f"{con_perdida} con perdida adentro"
        + (f" (minimo {min_ha:g} ha)" if min_ha > 0 else "")
    )
    return dibujo


def _centro_perdida(
    malla_x: np.ndarray, malla_y: np.ndarray, dentro: np.ndarray
) -> tuple[float, float] | None:
    """Pixel de perdida donde va la etiqueta de la parcela.

    Se toma la media de la perdida del predio y despues el pixel de perdida mas
    cercano: asi el texto cae sobre la mancha aunque la perdida venga en dos
    parches separados.
    """
    if not dentro.any():
        return None
    xs_dentro = malla_x[dentro]
    ys_dentro = malla_y[dentro]
    x_medio = float(xs_dentro.mean())
    y_medio = float(ys_dentro.mean())
    distancia = (xs_dentro - x_medio) ** 2 + (ys_dentro - y_medio) ** 2
    indice = int(np.argmin(distancia))
    return (float(xs_dentro[indice]), float(ys_dentro[indice]))


def _anillos_grados(geometria) -> list[list[tuple[float, float]]]:
    """Anillos exteriores (lon, lat) de una parcela en 4326."""
    geoms = list(geometria.geoms) if hasattr(geometria, "geoms") else [geometria]
    anillos: list[list[tuple[float, float]]] = []
    for geom in geoms:
        if geom.geom_type != "Polygon" or geom.is_empty:
            continue
        anillos.append([(float(x), float(y)) for x, y in geom.exterior.coords])
    return anillos


def _guardar_mascara(
    ruta: Path,
    mascara: np.ndarray,
    xs: np.ndarray,
    ys: np.ndarray,
    epsg: int,
    *,
    umbral_db: float,
) -> dict:
    """Deja la mascara de perdida como GeoJSON en EPSG:4326.

    Es el puente con el catastro: el visor manda este poligono a
    `/api/catastro/afectadas` y recibe las parcelas con su superficie de perdida
    adentro. Se vectoriza la grilla tal como se dibujo (un pixel es un cuadrado)
    y se simplifica a medio pixel: los bordes en escalera no aportan y
    multiplican los vertices. La conectividad es 4: dos pixeles que solo se
    tocan en la esquina son dos manchas, no una.
    """
    import json

    import rasterio.features
    from pyproj import Transformer
    from rasterio.transform import from_origin
    from shapely import transform as transformar
    from shapely.geometry import MultiPolygon, Polygon, mapping, shape

    filas, columnas = mascara.shape
    mpp_x = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
    mpp_y = abs(float(ys[-1] - ys[0])) / max(1, len(ys) - 1)
    # `xs`/`ys` son centros de pixel y `ys` viene norte->sur: la grilla arranca
    # en la esquina superior izquierda del primer pixel (PixelIsArea).
    grilla = from_origin(
        float(xs[0]) - mpp_x / 2.0, float(ys[0]) + mpp_y / 2.0, mpp_x, mpp_y
    )
    tolerancia = max(mpp_x, mpp_y) * 0.5
    partes: list[Polygon] = []
    for geometria, valor in rasterio.features.shapes(
        mascara.astype(np.uint8), mask=mascara, transform=grilla
    ):
        if int(valor) != 1:
            continue
        poly = shape(geometria)
        simple = poly.simplify(tolerancia, preserve_topology=True)
        if simple.is_empty:
            simple = poly
        if simple.geom_type == "Polygon":
            partes.append(simple)
    if not partes:
        return {"archivo": None, "motivo": "la mascara quedo vacia al vectorizar"}
    a_grados = Transformer.from_crs(
        f"EPSG:{epsg}", "EPSG:4326", always_xy=True
    ).transform

    def _grados(coordenadas: np.ndarray) -> np.ndarray:
        x, y = a_grados(coordenadas[:, 0], coordenadas[:, 1])
        return np.column_stack([x, y])

    multipoly = transformar(MultiPolygon(partes), _grados)

    coleccion = {
        "type": "FeatureCollection",
        "producto": "cambio",
        "clase": "perdida",
        "epsg_origen": 4326,
        "epsg_raster": int(epsg),
        "mpp": [round(mpp_x, 3), round(mpp_y, 3)],
        "features": [
            {
                "type": "Feature",
                "properties": {
                    "clase": "perdida",
                    "hectareas": round(
                        sum(parte.area for parte in partes) / 10_000.0, 1
                    ),
                    "umbral_db": umbral_db,
                    "poligonos": len(partes),
                },
                "geometry": mapping(multipoly),
            }
        ],
    }
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(
        json.dumps(coleccion, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return {
        "archivo": ruta.name,
        "poligonos": len(partes),
        "vertices": sum(len(parte.exterior.coords) for parte in partes),
        "hectareas": round(sum(parte.area for parte in partes) / 10_000.0, 1),
        "bytes": ruta.stat().st_size,
    }


def _serie_cambio(args, px: int, salida: Path, looks_min: float) -> int:
    """Cambio persistente sobre 3 o más fechas, con fecha de cambio.

    Se apoya en la misma física del par (dB, umbral, bosque por HV), pero la
    referencia es la mediana de todas las fechas anteriores y la caída tiene que
    sostenerse. Eso separa desmonte de humedad y de rotación agrícola sin
    etiquetas.
    """
    rutas = [
        Path(parte.strip())
        for parte in str(args.serie).replace(",", ";").split(";")
        if parte.strip()
    ]
    if len(rutas) < 3:
        raise SystemExit("La serie necesita al menos 3 fechas separadas por ';'.")
    escenas = [nisar.Escena(ruta) for ruta in rutas]
    try:
        escenas.sort(key=lambda e: nisar.fecha_orden(e.ruta.stem))
        claves = {(e.track, e.frame) for e in escenas}
        if len(claves) != 1:
            raise SystemExit(f"La serie mezcla track/frame: {sorted(claves)}.")
        madureces = sorted({e.madurez for e in escenas})
        if len(madureces) > 1:
            raise SystemExit(
                "La serie mezcla madurez (" + ", ".join(madureces) + "): el salto "
                "puede ser de procesamiento, no del terreno."
            )

        recortes = [
            escena.recortar("HV", args.bbox, px, looks_min=looks_min)
            for escena in escenas
        ]
        if not all(nisar.compatibles(recortes[0], otro) for otro in recortes[1:]):
            raise SystemExit("Las escenas de la serie no comparten grilla.")

        mpp_x = recortes[0].metros_por_px
        mpp_y = abs(float(recortes[0].ys[-1] - recortes[0].ys[0])) / max(
            1, len(recortes[0].ys) - 1
        )
        ml = max(1, int(args.ml)) if args.ml > 0 else nisar.ventana_para(mpp_x, 50.0, 5)

        potencias = []
        xs = ys = None
        for recorte in recortes:
            datos, xs, ys = nisar.orientar(recorte)
            if ml > 1:
                datos = nisar.multilook(datos, ml)
            potencias.append(datos)
        db = np.stack([nisar.a_db(potencia) for potencia in potencias])
        valido = np.stack([np.isfinite(capa) for capa in db])

        agua_mascara, agua_meta = None, {"activa": False}
        if args.agua or args.agua_natural:
            agua_mascara, agua_meta = agua.permanente(
                xs, ys, recortes[0].epsg, mpp_x, args.agua_ruta,
                natural=args.agua_natural,
            )
            if agua_mascara is not None:
                agua_meta["ha"] = round(
                    nisar.hectareas(int(agua_mascara.sum()), mpp_x, mpp_y), 1
                )
                agua_meta["pct"] = round(100.0 * float(agua_mascara.mean()), 2)
                print(
                    f"agua permanente: {agua_meta['ha']:.0f} ha "
                    f"({agua_meta['pct']:.1f}%) excluidas"
                )

        umbral = abs(float(args.umbral))
        fechas_iso = [escena.fecha[:10] for escena in escenas]
        referencias = [0] * len(escenas)
        estacional = {
            "activa": bool(args.estacional),
            "tolerancia_dias": int(args.estacional_dias),
            "aplicado": False,
            "pares": [],
        }
        if args.estacional:
            crudas = cambio_serie.referencias_estacionales(
                fechas_iso, int(args.estacional_dias)
            )
            estacional["pares"] = [
                {"fecha": fechas_iso[i], "referencia": fechas_iso[crudas[i]]}
                for i in range(1, len(escenas))
                if crudas[i] >= 0
            ]
            # -1 (sin partner) cae en la primera fecha, que es el modo de siempre.
            referencias = [0 if indice < 0 else indice for indice in crudas]
            referencias[0] = 0
            if estacional["pares"]:
                estacional["aplicado"] = True
                print(
                    f"estacional: {len(estacional['pares'])} de "
                    f"{len(escenas) - 1} fechas con el mismo mes de otro anio"
                )
            else:
                print(
                    "aviso: la serie no cubre dos anios con la misma estacion; "
                    "se mide contra la primera fecha (sin baseline estacional)"
                )
        mascara, fecha, _ = cambio_serie.detectar(
            db, valido, umbral, float(args.hv_min), referencias=referencias
        )
        # Coherencia espacial: el mismo 3x3 que el modo par, para que un píxel
        # aislado de speckle no se convierta en "pérdida persistente".
        if mascara.any():
            mascara = nisar.mayoria3(mascara)
            # Se heredan las fechas originales, no las ya filtradas por mayoría.
            fecha = cambio_serie.heredar_fecha(mascara, fecha)
        if agua_mascara is not None:
            en_agua = int((mascara & agua_mascara).sum())
            if en_agua:
                print(f"agua: {en_agua} px de la mascara caian en agua; se descartan")
            mascara &= ~agua_mascara
            fecha = np.where(mascara, fecha, -1)
        # Se cuenta al final, con la máscara definitiva: si no, las hectáreas
        # por fecha no suman el total y el JSON se contradice.
        por_fecha = [
            int((mascara & (fecha == indice)).sum())
            for indice in range(len(escenas))
        ]
        sin_fecha = int((mascara & (fecha < 0)).sum())
        if sin_fecha:
            print(
                f"aviso: {sin_fecha} px en la mascara sin fecha de cambio "
                "(quedan en gris)"
            )

        vmin, vmax = nisar.limites(db[-1][np.isfinite(db[-1])])
        fondo = nisar.paleta("gray", nisar.normalizar(db[-1], vmin, vmax))
        rgb = np.where(np.isfinite(db[-1])[..., None], fondo, 0)
        paleta_fecha = np.array(
            [
                [222, 138, 58],
                [205, 35, 35],
                [150, 45, 160],
                [45, 95, 205],
                [36, 178, 187],
                [210, 200, 60],
            ],
            dtype=np.uint8,
        )
        for indice in range(1, len(escenas)):
            rgb[mascara & (fecha == indice)] = paleta_fecha[
                (indice - 1) % len(paleta_fecha)
            ]

        perdida_ha = nisar.hectareas(int(mascara.sum()), mpp_x, mpp_y)
        lineas = [
            f"NISAR GCOV · cambio por serie · {escenas[0].fecha[:10]} -> "
            f"{escenas[-1].fecha[:10]}",
            f"{len(escenas)} fechas · perdida {perdida_ha:.0f} ha · "
            f"dHV < -{umbral:g} dB persistente · {mpp_x:.0f} m/px · ml {ml}",
            "color = fecha de cambio · gris = HV de la ultima fecha",
        ]
        ancho, alto = nisar.guardar(
            rgb,
            salida,
            lineas,
            mpp_x,
            px,
            epsg=recortes[0].epsg,
            x0=recortes[0].x0,
            x1=recortes[0].x1,
            y0=recortes[0].y0,
            y1=recortes[0].y1,
        )
        meta = {
            "producto": "serie_cambio",
            "fechas": [escena.fecha for escena in escenas],
            "escenas": [escena.ruta.stem for escena in escenas],
            "track": escenas[0].track,
            "frame": escenas[0].frame,
            "madurez": {"fechas": madureces, "mixta": False},
            "bbox": [float(v) for v in args.bbox.split(",")],
            "px": [ancho, alto],
            "epsg": recortes[0].epsg,
            "mpp": round(mpp_x, 3),
            "multilook": ml,
            "umbral_db": umbral,
            "hv_min_db": float(args.hv_min),
            "looks_min": looks_min,
            "looks_mediana": [round(float(r.looks_mediana), 2) for r in recortes],
            "corrimiento_db": cambio_serie.corrimientos(db, valido, referencias),
            "estacional": estacional,
            "agua": agua_meta,
            "perdida_ha": round(perdida_ha, 1),
            "sin_fecha_ha": round(nisar.hectareas(sin_fecha, mpp_x, mpp_y), 1),
            "por_fecha": [
                {
                    "fecha": escenas[indice].fecha,
                    "ha": round(
                        nisar.hectareas(por_fecha[indice], mpp_x, mpp_y), 1
                    ),
                }
                for indice in range(1, len(escenas))
            ],
            "evidencia": {
                "nivel": "radar_candidate",
                "explicacion": "persistencia temporal; no es verdad de campo",
            },
        }
        nisar.guardar_json(salida, meta)
        print(f"serie: {len(escenas)} fechas · perdida {perdida_ha:.0f} ha")
        print(f"listo: {salida} ({ancho}x{alto} px)")
        return 0
    finally:
        for escena in escenas:
            escena.cerrar()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--antes", default=None)
    ap.add_argument("--antes-extra", dest="antes_extra", action="append", default=[])
    ap.add_argument("--despues", default=None)
    ap.add_argument("--despues-extra", dest="despues_extra", action="append", default=[])
    ap.add_argument(
        "--serie",
        default=None,
        help="rutas .h5 separadas por ';' (minimo 3): detecta cambio persistente y fecha",
    )
    ap.add_argument(
        "--estacional",
        action="store_true",
        help="en la serie, medir cada fecha contra el mismo mes de otro anio",
    )
    ap.add_argument(
        "--estacional-dias",
        type=int,
        default=30,
        help="tolerancia en dias para emparejar la estacion (default 30)",
    )
    ap.add_argument("--bbox", required=True)
    ap.add_argument("--px", type=int, default=2400)
    ap.add_argument(
        "--modo",
        default="mascara",
        choices=("delta", "mascara", "rgb", "comparar"),
        help="comparar = antes | despues con la mascara encima",
    )
    ap.add_argument("--umbral", type=float, default=2.0, help="caida minima de HV en dB")
    ap.add_argument("--hv-min", type=float, default=-15.5, help="HV minimo para considerar bosque")
    ap.add_argument(
        "--ml",
        type=int,
        default=0,
        help="ventana de multilook en potencia; 0 = automatica (~50 m de pixel)",
    )
    ap.add_argument(
        "--sin-normalizar",
        action="store_true",
        help="no restar el corrimiento global de ΔHV (solo para reproducir corridas viejas)",
    )
    ap.add_argument(
        "--bosque",
        default="hv",
        choices=("ndvi", "hv"),
        help="como decidir donde habia dosel antes del cambio",
    )
    ap.add_argument("--ndvi-bosque", type=float, default=0.50, help="NDVI minimo de bosque")
    ap.add_argument(
        "--ndvi-piso",
        type=float,
        default=0.30,
        help="NDVI minimo previo para confirmar una caida (descarta suelo ya desnudo)",
    )
    ap.add_argument(
        "--verificar-s2",
        action="store_true",
        help="confirmar la caida de HV con NDVI de Sentinel-2 (pre y post)",
    )
    ap.add_argument(
        "--optico",
        choices=("sentinel2", "hls", "landsat", "auto"),
        default="sentinel2",
        help=(
            "proveedor optico para NDVI y color real: Sentinel-2 (10 m), "
            "hls (L30/S30), landsat (HLS L30) o auto (resolucion, nubes y "
            "fecha; exige cubrir las dos fechas del par)"
        ),
    )
    ap.add_argument(
        "--indices",
        default=None,
        help="ademas del cambio, escribir un panel NDVI/NDBI/NDWI/NBR (antes, despues, delta)",
    )
    ap.add_argument(
        "--mascara-out",
        default=None,
        help="GeoJSON EPSG:4326 con la mascara de perdida (el visor lo cruza con el catastro)",
    )
    ap.add_argument(
        "--catastro",
        action="store_true",
        help="dibujar los limites y el numero de parcela del SNC sobre el resultado",
    )
    ap.add_argument(
        "--catastro-indice",
        default=None,
        help="indice SQLite del catastro (por defecto, el de la raiz de medios)",
    )
    ap.add_argument(
        "--catastro-min-ha",
        type=float,
        default=0.0,
        help="solo dibujar parcelas que pierdan al menos esta superficie en ha (0 = todas)",
    )
    ap.add_argument(
        "--confirmar-temporal",
        type=int,
        default=0,
        help="cuantas fechas posteriores exigir sin recuperacion de HV (0 = no)",
    )
    ap.add_argument(
        "--recuperacion-db",
        type=float,
        default=0.0,
        help="cuanto puede achicarse la caida original y seguir contando como perdida",
    )
    ap.add_argument(
        "--baseline",
        type=int,
        default=0,
        help="fechas del baseline incluyendo la escena --antes (0 = solo el par actual)",
    )
    ap.add_argument(
        "--cov-max",
        type=float,
        default=0.0,
        help="CoV temporal maximo (fraccion) del baseline para contar perdida; 0 = no filtrar",
    )
    ap.add_argument(
        "--guardia-hh",
        type=float,
        default=0.0,
        help=(
            "caida de HV con subida de HH mayor a X dB se etiqueta como "
            "posible inundacion (doble rebote); 0 = no etiquetar"
        ),
    )
    ap.add_argument(
        "--detector",
        default="radar",
        choices=("radar", "ndvi"),
        help=(
            "radar: la caida de HV detecta y la optica confirma; "
            "ndvi: la caida de NDVI detecta y el radar corrobora "
            "(regimen sub-hectarea, bosque denso)"
        ),
    )
    ap.add_argument(
        "--dndvi",
        type=float,
        default=0.20,
        help="caida minima de NDVI para confirmar la perdida",
    )
    ap.add_argument(
        "--dndvi-candidata",
        type=float,
        default=DNDVI_CANDIDATA,
        help=(
            "caida de NDVI que se exige a una candidata sin radar "
            f"(default {DNDVI_CANDIDATA:g}; la confirmacion usa --dndvi)"
        ),
    )
    ap.add_argument(
        "--mmu-ha",
        type=float,
        default=0.0,
        help="unidad minima de mapeo: descarta parches menores a estas hectareas",
    )
    ap.add_argument(
        "--ganancia",
        action="store_true",
        help="pintar y contar tambien el aumento de HV (por defecto solo perdida)",
    )
    ap.add_argument("--dias", type=int, default=15, help="ventana de Sentinel-2 en dias")
    ap.add_argument("--nubes", type=float, default=40.0, help="nubes maximas de Sentinel-2")
    ap.add_argument(
        "--max-items",
        type=int,
        default=4,
        help=(
            "items maximos por busqueda de Sentinel-2; color real e indices "
            "piden un minimo de 8 porque la caja cruza varias tiles"
        ),
    )
    ap.add_argument("--rango", type=float, default=6.0, help="rango de la paleta de delta en dB")
    ap.add_argument(
        "--agua",
        action="store_true",
        help="enmascarar agua permanente (requiere --agua-ruta o CLIMATE3D_AGUA)",
    )
    ap.add_argument(
        "--agua-natural",
        action="store_true",
        help="usar Natural Earth 10m como fuente de agua (grueso; solo demo)",
    )
    ap.add_argument(
        "--agua-ruta",
        default=None,
        help="GeoJSON/Shapefile de agua; si falta, CLIMATE3D_AGUA o Natural Earth 10m",
    )
    ap.add_argument(
        "--looks-min",
        type=float,
        default=1.0,
        help="miradas minimas por pixel; por debajo el valor es interpolacion (0 apaga)",
    )
    ap.add_argument(
        "--exigir-madurez",
        action="store_true",
        help="corta si las dos escenas vienen de madureces distintas",
    )
    ap.add_argument(
        "--exigir-crid",
        action="store_true",
        help=(
            "corta si las dos escenas vienen de versiones de procesamiento "
            "(CRID) distintas"
        ),
    )
    ap.add_argument("--out", required=True)
    ap.add_argument(
        "--color-out",
        default=None,
        help="base del color real antes/despues (<base>_previo.png / <base>_posterior.png)",
    )
    ap.add_argument("--geojson", default=None)
    args = ap.parse_args(nisar.argv_bbox(sys.argv[1:]))
    if args.detector == "ndvi":
        # El detector ndvi vive de los compuestos opticos: sin ellos no hay
        # deteccion. Se piden aca y no magicamente mas abajo.
        args.verificar_s2 = True

    px = max(800, min(int(args.px), 4096))
    salida = Path(args.out)
    umbral = abs(float(args.umbral))
    rango = max(0.5, float(args.rango))
    looks_min = max(0.0, float(args.looks_min))
    oeste, sur, este, norte = nisar.caja(args.bbox)

    if args.serie:
        return _serie_cambio(args, px, salida, looks_min)
    if not (args.antes and args.despues):
        raise SystemExit("Faltan --antes y --despues (o pasá --serie con 3+ fechas).")

    rutas_antes = [args.antes, *args.antes_extra]
    rutas_despues = [args.despues, *args.despues_extra]
    print(f"abriendo antes={', '.join(Path(r).name for r in rutas_antes)}")
    print(f"abriendo despues={', '.join(Path(r).name for r in rutas_despues)}")
    with nisar.abrir(rutas_antes) as antes, nisar.abrir(rutas_despues) as despues:
        for escena, nombre in ((antes, "antes"), (despues, "despues")):
            if "HV" not in escena.pols:
                raise SystemExit(f"La escena {nombre} no tiene HV.")
        guardia_hh_db = abs(float(args.guardia_hh))
        guardia_meta: dict = {
            "umbral_db": guardia_hh_db,
            "disponible": False,
            "motivo": "",
            "offset_db": 0.0,
        }
        usa_hh = guardia_hh_db > 0 and "HH" in antes.pols and "HH" in despues.pols
        if guardia_hh_db > 0 and not usa_hh:
            guardia_meta["motivo"] = "alguna escena del par no tiene HH"
            print("aviso: sin HH en el par; el guard de inundacion queda apagado")
        if (antes.track, antes.frame) != (despues.track, despues.frame):
            raise SystemExit(
                f"Las escenas no son del mismo track/frame: "
                f"{antes.track}/{antes.frame} vs {despues.track}/{despues.frame}."
            )

        # Madurez del producto: mezclar BETA/PROVISIONAL/VALIDATED puede mostrar
        # un salto que es de reprocesamiento y no del terreno. Se informa siempre
        # y, con --exigir-madurez, se corta antes de fabricar una falsa perdida.
        madurez_meta = {
            "antes": antes.madurez,
            "despues": despues.madurez,
            "mixta": antes.madurez != despues.madurez,
        }
        if madurez_meta["mixta"]:
            aviso = (
                f"madurez mixta: {antes.madurez} vs {despues.madurez}; "
                "el salto puede ser de procesamiento, no del terreno"
            )
            if args.exigir_madurez:
                # El runner del visor solo muestra stdout: sin este print el job
                # muere con "codigo 1" y sin motivo visible.
                print(
                    f"error: {aviso}. Desactiva el check «Exigir la misma madurez» "
                    "o elegi dos fechas de la misma coleccion."
                )
                raise SystemExit(1)
            print(f"aviso: {aviso}")

        # CRID (version de procesamiento): mezclar P05023 con P05036 mueve la
        # calibracion parejo en HH y HV y se ve igual que un cambio de terreno.
        # Se informa siempre y, con --exigir-crid, se corta antes de fabricar
        # una falsa perdida.
        crid_meta = {
            "antes": antes.crid,
            "despues": despues.crid,
            # Mismo criterio que la guarda: una escena sin sufijo no es "mixta",
            # es desconocida. Si no, el JSON diria mixto y la consola no avisaria.
            "mixto": aviso_crid(antes.crid, despues.crid) is not None,
        }
        aviso = aviso_crid(antes.crid, despues.crid)
        if aviso:
            if args.exigir_crid:
                # El runner del visor solo muestra stdout: sin este print el job
                # muere con "codigo 1" y sin motivo visible.
                print(
                    f"error: {aviso}. Desactiva el check «Exigir el mismo CRID» "
                    "o elegi dos fechas de la misma version de procesamiento."
                )
                raise SystemExit(1)
            print(f"aviso: {aviso}")

        rec_antes = antes.recortar("HV", args.bbox, px, looks_min=looks_min)
        rec_despues = despues.recortar("HV", args.bbox, px, looks_min=looks_min)
        if not nisar.compatibles(rec_antes, rec_despues):
            raise SystemExit(
                "Las dos escenas no comparten grilla. Usa dos fechas del mismo "
                "track/frame y la misma version de procesamiento."
            )

        hv_antes, xs, ys = nisar.orientar(rec_antes)
        hv_despues, _, _ = nisar.orientar(rec_despues)

        mpp_x = abs(float(xs[-1] - xs[0])) / max(1, len(xs) - 1)
        mpp_y = abs(float(ys[-1] - ys[0])) / max(1, len(ys) - 1)
        mpp = mpp_x
        ml = max(1, int(args.ml)) if args.ml > 0 else nisar.ventana_para(mpp, 50.0, 5)
        if ml > 1:
            hv_antes = nisar.multilook(hv_antes, ml)
            hv_despues = nisar.multilook(hv_despues, ml)
            print(f"multilook {ml}x{ml} en potencia (~{ml * mpp:.0f} m de pixel)")

        # Agua permanente: un rio que baja de nivel no es dosel perdido. Es
        # opt-in porque sin una hidrografia fina (HydroLAKES/JRC) enmascarar
        # hace mas dano que bien.
        agua_mascara, agua_meta = None, {"activa": False}
        if args.agua or args.agua_natural:
            agua_mascara, agua_meta = agua.permanente(
                xs, ys, rec_antes.epsg, mpp, args.agua_ruta,
                natural=args.agua_natural,
            )
            if agua_mascara is not None:
                agua_meta["ha"] = round(
                    nisar.hectareas(int(agua_mascara.sum()), mpp_x, mpp_y), 1
                )
                agua_meta["pct"] = round(100.0 * float(agua_mascara.mean()), 2)
                print(
                    f"agua permanente: {agua_meta['ha']:.0f} ha "
                    f"({agua_meta['pct']:.1f}% del cuadro) excluidas"
                )

        # El guard de inundacion necesita el par HH con el mismo tratamiento
        # que el HV: mismo recorte, mismo multilook, misma referencia temporal.
        db_hh_base = None
        db_hh_despues = None
        delta_hh = None
        hh_para_pila = None
        if usa_hh:
            rec_hh_antes = antes.recortar("HH", args.bbox, px, looks_min=looks_min)
            rec_hh_despues = despues.recortar("HH", args.bbox, px, looks_min=looks_min)
            hh_antes, _, _ = nisar.orientar(rec_hh_antes)
            hh_despues, _, _ = nisar.orientar(rec_hh_despues)
            if ml > 1:
                hh_antes = nisar.multilook(hh_antes, ml)
                hh_despues = nisar.multilook(hh_despues, ml)
            db_hh_base = nisar.a_db(hh_antes)
            db_hh_despues = nisar.a_db(hh_despues)
            hh_para_pila = hh_antes

        db_antes = nisar.a_db(hv_antes)
        db_despues = nisar.a_db(hv_despues)

        # Baseline temporal: la referencia deja de ser una escena suelta. La
        # mediana de varias fechas en potencia (la de --antes incluida) entierra
        # la anomalia de humedad de una sola pasada; el CoV de la pila marca los
        # pixeles que ya oscilaban antes del cambio.
        baseline_meta: dict = {
            "solicitadas": max(0, int(args.baseline)),
            "usadas": 1,
            "fechas": [antes.fecha or antes.ruta.stem],
            "motivo": "",
        }
        db_base = db_antes
        cov_base = None
        if baseline_meta["solicitadas"] >= 2:
            pila_hv = [hv_antes]
            pila_hh = [hh_para_pila] if usa_hh else []
            for ruta_prev in nisar.escenas_anteriores(
                antes.ruta, baseline_meta["solicitadas"] - 1
            ):
                with nisar.Escena(ruta_prev) as prev:
                    if "HV" not in prev.pols:
                        print(f"aviso: {ruta_prev.stem} no tiene HV; fuera del baseline")
                        continue
                    if usa_hh and "HH" not in prev.pols:
                        print(f"aviso: {ruta_prev.stem} no tiene HH; fuera del baseline")
                        continue
                    rec_prev = prev.recortar("HV", args.bbox, px)
                    if not nisar.compatibles(rec_antes, rec_prev):
                        print(
                            f"aviso: {ruta_prev.stem} no comparte grilla; "
                            "fuera del baseline"
                        )
                        continue
                    hv_prev, _, _ = nisar.orientar(rec_prev)
                    if ml > 1:
                        hv_prev = nisar.multilook(hv_prev, ml)
                    pila_hv.append(hv_prev)
                    if usa_hh:
                        rec_hh_prev = prev.recortar("HH", args.bbox, px)
                        hh_prev, _, _ = nisar.orientar(rec_hh_prev)
                        if ml > 1:
                            hh_prev = nisar.multilook(hh_prev, ml)
                        pila_hh.append(hh_prev)
                    baseline_meta["fechas"].append(prev.fecha or ruta_prev.stem)
            if len(pila_hv) < 2:
                baseline_meta["motivo"] = (
                    "no hay fechas anteriores del mismo track/frame en la carpeta"
                )
                print(
                    "aviso: sin fechas anteriores para el baseline; se mide "
                    "contra la escena antes sola"
                )
            else:
                pila = np.stack(pila_hv)
                db_base = nisar.a_db(nisar.pila_mediana(pila))
                cov_base = nisar.pila_cov(pila)
                baseline_meta["usadas"] = len(pila_hv)
                if usa_hh and len(pila_hh) == len(pila_hv):
                    db_hh_base = nisar.a_db(nisar.pila_mediana(np.stack(pila_hh)))
                print(
                    f"baseline: mediana de {len(pila_hv)} fechas "
                    f"({', '.join(f[:10] for f in baseline_meta['fechas'])})"
                )

        if usa_hh:
            # ΔHH con corrimiento propio: el guard no puede medir el nivel
            # absoluto del par, solo su propio contraste local.
            delta_hh = db_hh_despues - db_hh_base
            offset_hh = nisar.corrimiento_db(delta_hh, np.isfinite(delta_hh))
            delta_hh = delta_hh - offset_hh
            guardia_meta["disponible"] = True
            guardia_meta["offset_db"] = round(float(offset_hh), 2)

        delta = db_despues - db_base
        valido = np.isfinite(delta)
        if not valido.any():
            px_antes = int(np.isfinite(db_antes).sum())
            px_despues = int(np.isfinite(db_despues).sum())
            detalle = (
                "La caja no tiene pixeles validos en las dos fechas.\n"
                f"  antes   ({Path(args.antes).name}): {px_antes} de {db_antes.size} px\n"
                f"  despues ({Path(args.despues).name}): {px_despues} de {db_despues.size} px\n"
            )
            if px_antes == 0 or px_despues == 0:
                detalle += (
                    "  Una escena no tiene datos en esa caja: pasa cuando la caja cae\n"
                    "  fuera de la huella con datos del granulo, o el producto la enmascara.\n"
                    "  Movela o achicala hacia el centro de la escena."
                )
            else:
                detalle += (
                    "  Las dos tienen datos pero no quedan alineados despues del\n"
                    "  multilook: revisa que sean el mismo track/frame y la misma version."
                )
            raise SystemExit(detalle)
        offset_db = 0.0
        if not args.sin_normalizar:
            offset_db = nisar.corrimiento_db(delta, valido)
            delta = delta - offset_db
            print(f"corrimiento del par: {offset_db:+.2f} dB (restado)")
            if abs(offset_db) >= 2.0:
                print(
                    "aviso: las dos fechas no estan al mismo nivel radiometrico "
                    f"({offset_db:+.2f} dB). Se normalizo, pero conviene revisar la "
                    "version de procesamiento de cada escena."
                )

        bosque_meta: dict = {"fuente": "hv", "ndvi_umbral": None, "items": []}
        # El piso de bosque se aplica sobre el baseline (mediana de la pila), no
        # sobre una escena suelta: una pasada oscura no borra el bosque.
        pre_bosque = valido & (db_base > float(args.hv_min))
        ndvi_pre = None
        ndvi_post = None
        # Proveedor optico del "antes": el "despues" lo reusa para que el par no
        # mezcle sensores. Queda vacio si no se compuso NDVI previo.
        fuente_par = ""
        optico_meta: dict = {
            "disponible": False,
            "fuente": None,
            "proveedor_solicitado": args.optico,
            "ventana_dias": int(args.dias),
            "motivo": "",
            "dndvi_umbral": float(args.dndvi),
            "items_pre": [],
            "items_post": [],
            # Se enciende si el "despues" cayo a otro proveedor que el "antes".
            "proveedor_mixto": False,
        }
        # S4: la ventana por defecto de +-15 dias no alcanza la revisita de 16
        # dias de Landsat y se pierde una pasada. Para landsat/hls/auto la
        # ventana minima es +-30 dias; Sentinel-2 conserva el pedido. La usada
        # se informa en el JSON (`optico.ventana_dias`).
        if args.optico in ("landsat", "hls", "auto"):
            optico_meta["ventana_dias"] = max(int(args.dias), 30)
        ventana_dias = int(optico_meta["ventana_dias"])

        modulo_grilla = hls if hls.DISPONIBLE else sentinel2
        transform, crs = modulo_grilla.grilla(xs, ys, rec_antes.epsg)

        def _proveedores_opticos():
            if args.optico == "sentinel2":
                return [("sentinel2", sentinel2, None, 10.0)]
            if args.optico == "hls":
                return [
                    ("hls_l30", hls, "l30", 30.0),
                    ("hls_s30", hls, "s30", 30.0),
                ]
            if args.optico == "landsat":
                # HLS L30 es Landsat 8/9 OLI armonizado a 30 m: es el camino
                # Landsat del visor, sin depender de que S30 este mas cerca.
                return [("hls_l30", hls, "l30", 30.0)]
            return [
                ("sentinel2", sentinel2, None, 10.0),
                ("hls_l30", hls, "l30", 30.0),
                ("hls_s30", hls, "s30", 30.0),
            ]

        if args.max_items < 6:
            # El flag es la palanca de costo del usuario, pero el color y los
            # indices no pueden componer una caja que cruza 4-6 tiles con menos.
            print(
                f"aviso: --max-items {args.max_items} no alcanza para las 4-6 "
                "tiles que puede cruzar la caja; color e indices piden un "
                "minimo de 8 para no dejar huecos"
            )

        _busquedas: dict[tuple, list] = {}

        def _buscar_items(nombre, modulo, fecha, kwargs, maximo, orden=None):
            """`buscar_items` memoizado por proveedor y fecha.

            La misma fecha se pide en el NDVI, en los indices y en el color:
            sin esto cada etapa vuelve a abrir el catalogo STAC.
            """
            clave = (
                nombre,
                fecha.isoformat(),
                ventana_dias,
                float(args.nubes),
                int(maximo),
                orden or "",
            )
            if clave not in _busquedas:
                extra = {"orden": orden} if orden else {}
                _busquedas[clave] = modulo.buscar_items(
                    (oeste, sur, este, norte),
                    fecha,
                    ventana_dias,
                    float(args.nubes),
                    int(maximo),
                    **kwargs,
                    **extra,
                )
            return _busquedas[clave]

        def _ndvi(
            fecha_texto: str, solo: str | None = None, pareja: str | None = None
        ) -> tuple[np.ndarray | None, list[dict], str]:
            """NDVI compuesto alrededor de una fecha; (None, [], motivo) si falla.

            `solo` fuerza un proveedor: el dNDVI compara dos fechas y un par
            con Sentinel-2 a un lado y HLS al otro se corre ~0,3 de NDVI solo
            por el cambio de sensor.

            `pareja` exige que el proveedor cubra tambien esa fecha: elegir por
            una sola y forzar la otra terminaba mezclando 30 m con 10 m. El
            compuesto sigue saliendo de `fecha_texto`; la pareja solo filtra y
            puntua.
            """
            fecha = datetime.strptime(fecha_texto[:10], "%Y-%m-%d").date()
            candidatos, motivos = _candidatos_opticos(
                fecha,
                _proveedores_opticos(),
                _buscar_items,
                args.max_items,
                solo=solo,
                pareja=pareja,
            )
            for _, nombre, modulo, kwargs, items in candidatos:
                try:
                    ndvi, usados = modulo.componer_ndvi(
                        items,
                        (oeste, sur, este, norte),
                        db_antes.shape,
                        transform,
                        crs,
                        px,
                        **kwargs,
                    )
                except Exception as exc:  # noqa: BLE001 - provider optional
                    motivos.append(f"{nombre}: {type(exc).__name__}: {exc}")
                    continue
                if ndvi is None or not np.isfinite(ndvi).any():
                    motivos.append(f"{nombre}: compuesto NDVI vacio")
                    continue
                optico_meta["fuente"] = nombre
                return ndvi, usados, ""
            return None, [], "; ".join(motivos) or "sin proveedor óptico disponible"

        def _indices(
            fecha_texto: str, solo: str | None = None, pareja: str | None = None
        ):
            """NDVI, NDBI, NDWI y NBR compuestos; (None, [], motivo) si falla.

            `solo` exige un proveedor, igual que `_ndvi`: si ese proveedor no
            compone indices se devuelve el motivo y el panel decide. Hoy el
            panel solo compone con Sentinel-2.

            `pareja` aplica el mismo criterio que `_ndvi`: Sentinel-2 tiene que
            cubrir tambien esa fecha, o el panel compararia dos sensores. Si el
            par no tiene proveedor comun devuelve el motivo y el panel no se
            dibuja; no se fuerza una cobertura que no existe.
            """
            if solo and solo != "sentinel2":
                return None, [], f"{solo} no compone indices (el panel usa Sentinel-2)"
            if not sentinel2.DISPONIBLE:
                return None, [], "faltan rasterio/pystac-client"
            try:
                fecha = datetime.strptime(fecha_texto[:10], "%Y-%m-%d").date()
                # El panel es de Sentinel-2: el mismo criterio de cobertura del
                # par, con un solo proveedor en la lista.
                candidatos, motivos = _candidatos_opticos(
                    fecha,
                    [("sentinel2", sentinel2, None, 10.0)],
                    _buscar_items,
                    args.max_items,
                    pareja=pareja,
                )
                if not candidatos:
                    return (
                        None,
                        [],
                        "; ".join(motivos)
                        or f"sin Sentinel-2 cerca de {fecha_texto[:10]}",
                    )
                items = candidatos[0][4]
                capas, usados = sentinel2.componer_indices(
                    items,
                    (oeste, sur, este, norte),
                    db_antes.shape,
                    transform,
                    crs,
                    px,
                )
                if not capas:
                    return None, usados, "el compuesto de indices quedo vacio"
                return capas, usados, ""
            except Exception as exc:  # noqa: BLE001 - el panel es opcional
                return None, [], f"{type(exc).__name__}: {exc}"

        if args.bosque == "ndvi" or args.verificar_s2:
            motivo = ""
            ndvi_pre, usados_pre, motivo = _ndvi(antes.fecha, pareja=despues.fecha)
            if ndvi_pre is None:
                # Ningun proveedor cubre las dos fechas: el "antes" se compone
                # igual, pero el par ya no puede salir de un solo sensor.
                ndvi_pre, usados_pre, motivo = _ndvi(antes.fecha)
                if ndvi_pre is not None:
                    print(
                        "aviso: ningun proveedor optico cubre las dos fechas; "
                        "el par mezcla fuentes y el dNDVI queda sesgado"
                    )
            fuente_par = optico_meta["fuente"] or ""
            bosque_meta["items"] = usados_pre
            optico_meta["items_pre"] = usados_pre
            if args.bosque == "ndvi":
                if ndvi_pre is not None:
                    pre_bosque = (
                        valido
                        & np.isfinite(ndvi_pre)
                        & (ndvi_pre > float(args.ndvi_bosque))
                    )
                    bosque_meta["fuente"] = "ndvi"
                    bosque_meta["ndvi_umbral"] = float(args.ndvi_bosque)
                    print(
                        f"bosque: NDVI > {args.ndvi_bosque:g} "
                        f"({100.0 * pre_bosque.sum() / max(1, int(valido.sum())):.1f}% del area)"
                    )
                else:
                    bosque_meta["fuente"] = f"hv (sin NDVI: {motivo or 'sin datos'})"
                    print(f"aviso: mascara de bosque por HV ({motivo or 'sin datos'})")
                    optico_meta["motivo"] = motivo
            elif motivo:
                # Verificar no debe cambiar la mascara de bosque: solo confirma.
                optico_meta["motivo"] = motivo

        # Guard de estabilidad: un pixel que ya oscilaba entre fechas (pulso de
        # inundacion, rotacion agricola) no gana el derecho a ser desmonte solo
        # porque la ultima escena lo pinta bajo. CoV NaN (sin dato) nunca excluye.
        perdida_cond = valido & pre_bosque & (delta < -umbral)
        if agua_mascara is not None:
            perdida_cond = perdida_cond & ~agua_mascara

        # Guard de inundacion (doble rebote): la caida de HV con SUBIDA de HH es
        # la firma del agua bajo el dosel, no un desmonte (el error #1 que el
        # paper de L-band admite). Se etiqueta aparte; nunca es deforestacion.
        inundacion = np.zeros(valido.shape, dtype=bool)
        if guardia_meta["disponible"]:
            firma_hh = np.isfinite(delta_hh) & (delta_hh > guardia_hh_db)
            inundacion = nisar.mayoria3(perdida_cond & firma_hh) & valido
            if inundacion.any():
                print(
                    f"guardia hh: {nisar.hectareas(int(inundacion.sum()), mpp_x, mpp_y):.0f} ha "
                    "con firma de doble rebote salen de la perdida"
                )
            perdida_cond = perdida_cond & ~inundacion

        cov_descartados_px = 0
        if float(args.cov_max) > 0:
            if cov_base is None:
                print("aviso: --cov-max necesita --baseline de 2+ fechas; se ignora")
            else:
                inestable = np.isfinite(cov_base) & (cov_base > float(args.cov_max))
                cov_descartados_px = int((perdida_cond & inestable).sum())
                if cov_descartados_px:
                    print(
                        f"cov: {nisar.hectareas(cov_descartados_px, mpp_x, mpp_y):.0f} ha "
                        f"inestables (CoV > {args.cov_max:g}) fuera de la perdida"
                    )
                perdida_cond = perdida_cond & ~inestable
        perdida_radar = nisar.mayoria3(perdida_cond) & valido

        temporal_meta: dict = {
            "solicitadas": max(0, int(args.confirmar_temporal)),
            "disponible": False,
            "motivo": "",
            "fechas": [],
            "umbral_db": umbral,
            "tolerancia_db": max(0.0, umbral - float(args.recuperacion_db)),
            "recuperados_ha": 0.0,
        }
        if temporal_meta["solicitadas"] > 0:
            posteriores = nisar.escenas_posteriores(
                despues.ruta, temporal_meta["solicitadas"]
            )
            if not posteriores:
                temporal_meta["motivo"] = (
                    "no hay fechas posteriores del mismo track/frame en la carpeta"
                )
                print(
                    "aviso: no hay fecha posterior para confirmar; la perdida "
                    "radar queda sin persistencia"
                )
            else:
                sobrevive = np.ones(valido.shape, dtype=bool)
                for ruta in posteriores:
                    with nisar.Escena(ruta) as conf:
                        if "HV" not in conf.pols:
                            temporal_meta["motivo"] = f"{ruta.stem} no tiene HV"
                            continue
                        rec_conf = conf.recortar("HV", args.bbox, px)
                        if not nisar.compatibles(rec_antes, rec_conf):
                            temporal_meta["motivo"] = f"{ruta.stem} no comparte grilla"
                            continue
                        hv_conf, _, _ = nisar.orientar(rec_conf)
                        if ml > 1:
                            hv_conf = nisar.multilook(hv_conf, ml)
                        db_conf = nisar.a_db(hv_conf)
                        # La caida se vuelve a medir contra el MISMO baseline (o
                        # la escena antes, si no hay pila). Si el pixel recupero,
                        # la caida se achica y deja de pasar el umbral; si sigue
                        # desmontado, sigue igual.
                        caida_conf = db_base - db_conf
                        caida_conf = caida_conf - nisar.corrimiento_db(
                            caida_conf, np.isfinite(caida_conf)
                        )
                        # Sin dato en la fecha de control no se puede afirmar
                        # que recupero: se deja pasar en vez de descartar.
                        vigente = ~np.isfinite(caida_conf) | (
                            caida_conf > temporal_meta["tolerancia_db"]
                        )
                        sobrevive &= vigente
                        recuperado = ~vigente
                        temporal_meta["fechas"].append(
                            {
                                "granulo": ruta.stem,
                                "fecha": conf.fecha,
                                "recuperado_ha": round(
                                    nisar.hectareas(
                                        int((recuperado & perdida_radar).sum()),
                                        mpp_x,
                                        mpp_y,
                                    ),
                                    1,
                                ),
                            }
                        )
                if temporal_meta["fechas"]:
                    antes_px = int(perdida_radar.sum())
                    perdida_radar = perdida_radar & sobrevive
                    # La persistencia es pixel a pixel y deja huecos de 1 px
                    # dentro de un bloque que si siguio: se cierra con la misma
                    # mayoria 3x3 que ya usa el producto.
                    perdida_radar = nisar.mayoria3(perdida_radar) & valido
                    temporal_meta["disponible"] = True
                    temporal_meta["recuperados_ha"] = round(
                        nisar.hectareas(
                            antes_px - int(perdida_radar.sum()), mpp_x, mpp_y
                        ),
                        1,
                    )
                    print(
                        "temporal: HV sin recuperar en "
                        f"{len(temporal_meta['fechas'])} fecha(s) "
                        f"({', '.join(f['fecha'][:10] for f in temporal_meta['fechas'])}); "
                        f"se descartan {temporal_meta['recuperados_ha']:.0f} ha"
                    )
                elif not temporal_meta["motivo"]:
                    temporal_meta["motivo"] = "ninguna fecha posterior sirvio"
                    print(
                        "aviso: ninguna fecha posterior sirvio para confirmar; "
                        "la perdida radar queda sin persistencia"
                    )

        perdida = perdida_radar
        if args.verificar_s2:
            if ndvi_pre is None or not np.isfinite(ndvi_pre).any():
                optico_meta["motivo"] = optico_meta["motivo"] or "sin NDVI previo"
            else:
                ndvi_post, usados_post, motivo = _ndvi(despues.fecha, solo=fuente_par)
                if ndvi_post is None and fuente_par:
                    # Mismo sensor en las dos fechas o nada: el desfase entre
                    # proveedores (~0,3 de NDVI) se come el umbral del dNDVI.
                    print(
                        f"aviso: {fuente_par} no cubre la fecha posterior; "
                        "el par mezcla proveedores opticos y el dNDVI queda sesgado"
                    )
                    ndvi_post, usados_post, motivo = _ndvi(despues.fecha)
                    if ndvi_post is not None:
                        # `fuente` sigue siendo la del "antes"; el JSON declara
                        # que el par no salio de una sola.
                        optico_meta["proveedor_mixto"] = True
                        optico_meta["fuente"] = fuente_par
                optico_meta["items_post"] = usados_post
                if ndvi_post is not None:
                    # La confirmacion es la CAIDA de NDVI, no un NDVI absoluto:
                    # en el Este la referencia de bosque da 0,45 de mediana en la
                    # estacion seca, asi que exigir NDVI > 0,55 dejaba pasar solo
                    # el 6 % del area. El piso solo descarta pixeles ya desnudos.
                    vegetado = ndvi_pre >= float(args.ndvi_piso)
                    confirmado = (
                        np.isfinite(ndvi_pre)
                        & np.isfinite(ndvi_post)
                        & vegetado
                        & ((ndvi_post - ndvi_pre) <= -float(args.dndvi))
                    )
                    perdida = perdida_radar & confirmado
                    optico_meta["disponible"] = True
                    optico_meta["ndvi_piso"] = float(args.ndvi_piso)
                    optico_meta["vegetado_pct"] = round(
                        100.0 * float(vegetado.sum()) / max(1, int(valido.sum())), 2
                    )
                    print(
                        f"optico: NDVI cae >= {args.dndvi:g} en "
                        f"{100.0 * (perdida.sum() / max(1, perdida_radar.sum())):.0f}% "
                        f"de la perdida radar (piso NDVI {args.ndvi_piso:g})"
                    )
                else:
                    optico_meta["motivo"] = motivo
        if not args.verificar_s2 or not optico_meta["disponible"]:
            optico_meta["motivo"] = optico_meta["motivo"] or "sin verificar"

        confirmado = args.verificar_s2 and optico_meta["disponible"]
        persistente = bool(temporal_meta["disponible"])

        # Color real del par: dos PNG separados, uno por fecha, con la escena
        # optica MAS CERCANA a cada fecha (no la menos nubosa del mes) y una
        # escala comun para que se puedan comparar. Es opcional: lo pide un
        # check del visor y viaja como --color-out.
        color_meta = None
        if args.color_out:
            def _color_de(fecha_texto: str, solo: str | None = None):
                """Reflectancia R/G/B de la escena mas cercana a `fecha_texto`.

                `solo` fuerza un proveedor (se usa para que las dos fechas del
                par salgan de la misma fuente).
                """
                fecha = datetime.strptime(fecha_texto[:10], "%Y-%m-%d").date()
                candidatos = []
                motivos = []
                for nombre, modulo, sensor, mpp in _proveedores_opticos():
                    if solo and nombre != solo:
                        continue
                    if not modulo.DISPONIBLE:
                        motivos.append(f"{nombre}: faltan dependencias")
                        continue
                    kwargs = {"sensor": sensor} if sensor else {}
                    try:
                        items = _buscar_items(
                            nombre,
                            modulo,
                            fecha,
                            kwargs,
                            # El color necesita TODAS las tiles de la pasada: la
                            # caja de 51 km cruza 4, y con 3 quedaba un
                            # rectangulo negro en la esquina sin escena. Mismo
                            # piso que el NDVI y los indices.
                            max(int(args.max_items) * 2, 8),
                            orden="cercania",
                        )
                    except Exception as exc:  # noqa: BLE001 - proveedor opcional
                        motivos.append(f"{nombre}: {type(exc).__name__}: {exc}")
                        continue
                    if not items:
                        motivos.append(f"{nombre}: sin escena cerca de {fecha_texto[:10]}")
                        continue
                    cercano = optico.ordenar_por_cercania(items, fecha)[0]
                    pasada = [i for i in items if _misma_pasada(i, cercano)]
                    nubes = _nubes_pasada(pasada)
                    candidatos.append(
                        (
                            _puntaje(_dias_de(cercano, fecha), nubes, mpp),
                            nombre,
                            modulo,
                            sensor,
                            cercano,
                            kwargs,
                            pasada,
                        )
                    )
                if not candidatos:
                    return None, {"fuente": None, "item": None, "nubes": None,
                                  "motivo": "; ".join(motivos) or "sin proveedor optico"}
                # Mejor costo total entre TODOS los proveedores permitidos: los
                # 10 m de Sentinel-2 ganan a 30 m si la fecha no difiere mucho.
                candidatos.sort(key=lambda c: c[0])
                motivos = motivos[-2:]
                for _, nombre, modulo, sensor, item, kwargs, pasada in candidatos[:3]:
                    try:
                        capas, _ = modulo.componer_color_reflectancia(
                            pasada,
                            (oeste, sur, este, norte),
                            db_antes.shape,
                            transform,
                            crs,
                            px,
                            **kwargs,
                        )
                    except Exception as exc:  # noqa: BLE001 - proveedor opcional
                        motivos.append(f"{nombre}: {type(exc).__name__}: {exc}")
                        continue
                    if capas and all(np.isfinite(capas[c]).any() for c in ("R", "G", "B")):
                        momento = getattr(item, "datetime", fecha)
                        cobertura = round(float(np.isfinite(capas["R"]).mean()), 3)
                        if cobertura < 0.95:
                            # Puede ser una tile que falta en la pasada o nubes
                            # enmascaradas por SCL; las dos dejan NaN.
                            print(
                                f"aviso: color real {nombre} {fecha_texto[:10]} "
                                f"cubre {cobertura:.0%} de la caja "
                                "(nubes o tiles faltantes)"
                            )
                        return capas, {
                            "fuente": nombre,
                            "item": getattr(item, "id", None),
                            "fecha": str(momento)[:10],
                            "nubes": round(
                                float(item.properties.get("eo:cloud_cover", 100.0)), 2
                            ),
                            # Que parte de la caja dejo con dato la pasada elegida.
                            "cobertura": cobertura,
                            "motivo": "",
                        }
                    motivos.append(f"{nombre}: compuesto de color vacio")
                return None, {"fuente": None, "item": None, "nubes": None,
                              "motivo": "; ".join(motivos) or "sin color real"}

            lados = {}
            for etiqueta, escena in (("previo", antes), ("posterior", despues)):
                texto = escena.fecha or escena.ruta.stem
                capas, info = _color_de(texto)
                lados[etiqueta] = {"capas": capas, "fecha_granulo": texto, **info}

            # Mismo proveedor en las dos fechas cuando se pueda: un antes/despues
            # con 10 m a un lado y 30 m al otro no se compara. Se recompone el
            # lado que quedo en peor resolucion con la fuente del otro; si esa
            # fuente no tiene escena para esa fecha, se conserva el original.
            fuentes = {lado["fuente"] for lado in lados.values() if lado["capas"]}
            if len(fuentes) > 1:
                mpps = {
                    nombre: mpp for nombre, _, _, mpp in _proveedores_opticos()
                }
                preferida = min(fuentes, key=lambda n: mpps.get(n, 30.0))
                for etiqueta, lado in lados.items():
                    if not lado["capas"] or lado["fuente"] == preferida:
                        continue
                    capas, info = _color_de(lado["fecha_granulo"], solo=preferida)
                    if capas:
                        print(
                            f"color real {etiqueta}: {lado['fuente']} -> {preferida} "
                            "(misma fuente en las dos fechas)"
                        )
                        lados[etiqueta] = {
                            "capas": capas,
                            "fecha_granulo": lado["fecha_granulo"],
                            **info,
                        }
                    else:
                        print(
                            f"aviso: {preferida} sin escena para el {etiqueta}; "
                            f"queda {lado['fuente']}"
                        )

            escala = optico.escala_comun(
                [lado["capas"] for lado in lados.values() if lado["capas"]]
            )
            color_meta = {
                "disponible": False,
                "escala": None,
                "previo": {k: v for k, v in lados["previo"].items() if k != "capas"},
                "posterior": {k: v for k, v in lados["posterior"].items() if k != "capas"},
            }
            if escala is None:
                print("aviso: sin color real: ningun lado dejo pixeles validos")
                for etiqueta, lado in lados.items():
                    print(f"  {etiqueta}: {lado['motivo'] or 'sin datos'}")
            else:
                lo, hi = escala
                color_meta["escala"] = {"lo": round(lo, 5), "hi": round(hi, 5)}
                base_color = Path(args.color_out)
                # El color real es la capa hermana del panel del barrido: mismo
                # tamano exacto. Con `px` del pedido contra `px // 2` del panel,
                # una de las dos se reescala distinto y el antes/despues se corre.
                px_color = (
                    _px_panel(db_antes.shape) if args.modo == "comparar" else px
                )
                for etiqueta, lado in lados.items():
                    if not lado["capas"]:
                        print(
                            f"aviso: color real {etiqueta} sin escena "
                            f"({lado['motivo'] or 'sin datos'})"
                        )
                        continue
                    rgb_color = optico.estirar_rgb(lado["capas"], lo, hi)
                    archivo = base_color.with_name(f"{base_color.stem}_{etiqueta}.png")
                    lineas_color = [
                        f"NISAR GCOV · color real {lado['fuente']} · "
                        f"{str(lado['fecha'] or lado['fecha_granulo'])[:10]}",
                        f"escena mas cercana a la fecha · {mpp:.0f} m/px",
                    ]
                    nisar.guardar(
                        rgb_color,
                        archivo,
                        lineas_color,
                        mpp,
                        px_color,
                        epsg=rec_antes.epsg,
                        x0=rec_antes.x0,
                        x1=rec_antes.x1,
                        y0=rec_antes.y0,
                        y1=rec_antes.y1,
                        # Sin pie: esta imagen se compara pixel a pixel con el
                        # radar del mismo job y una banda al final le cambia el
                        # alto (62 px) y la desalinea en el visor.
                        pie=False,
                        sello=(
                            f"{lado['fuente']} "
                            f"{str(lado['fecha'] or lado['fecha_granulo'])[:10]}"
                        ),
                    )
                    lado["archivo"] = archivo.name
                    color_meta["disponible"] = True
                    color_meta[etiqueta]["archivo"] = archivo.name
                    print(
                        f"color real {etiqueta}: {lado['fuente']} "
                        f"{str(lado['fecha'])[:10]} -> {archivo.name}"
                    )

        # Detector ndvi: la caida optica ES la deteccion y el radar corrobora.
        # Es el ajuste para el regimen sub-hectarea en dosel denso (Mbaracayu):
        # el HV satura y diluye parches <1 ha, pero el NDVI los ve limpio; el
        # radar acompana donde su senal llega, a tolerancia de geolocalizacion
        # (dos sensores no coinciden pixel-exacto a 10 m).
        # La caida optica tambien exige bosque radar (`pre_bosque`): donde el
        # radar nunca vio bosque, una caida de NDVI es cosecha, no desmonte.
        detector_ndvi = args.detector == "ndvi" and optico_meta["disponible"]
        corroborado_radar = np.zeros(valido.shape, dtype=bool)
        perdida_optica = np.zeros(valido.shape, dtype=bool)
        desacuerdo_optica = False
        elegible_radar = 1.0
        dndvi_en_radar = 0.0
        if args.detector == "ndvi" and not detector_ndvi:
            print(
                "aviso: sin compuestos NDVI no hay detector ndvi; la perdida "
                f"queda por radar ({optico_meta['motivo'] or 'sin datos opticos'})"
            )
        if detector_ndvi:
            perdida_optica = nisar.mayoria3(
                _perdida_ndvi(
                    ndvi_pre,
                    ndvi_post,
                    pre_bosque,
                    float(args.ndvi_bosque),
                    float(args.dndvi),
                )
            ) & np.isfinite(ndvi_post)
            cerca_radar = nisar.dilatar(perdida_radar, 2)
            corroborado_radar = perdida_optica & cerca_radar
            perdida = corroborado_radar
            solo_optico_px = int((perdida_optica & ~cerca_radar).sum())
            print(
                f"detector ndvi: {nisar.hectareas(int(perdida_optica.sum()), mpp_x, mpp_y):.0f} ha de caida optica · "
                f"{nisar.hectareas(int(corroborado_radar.sum()), mpp_x, mpp_y):.0f} ha corroboradas por radar · "
                f"{nisar.hectareas(solo_optico_px, mpp_x, mpp_y):.0f} ha solo opticas"
            )
            # Desacuerdo optica/radar: si el cambio estructural vive en
            # vegetacion de NDVI baja (bosque seco, NDVI ~0.4) o ya rebroto
            # (desmonte viejo, NDVI recuperada), el detector ndvi no puede
            # verlo aunque el desmonte exista. Se mide y se avisa en el
            # momento de la verdad en vez de entregar un mapa casi vacio.
            con_pre = (
                np.isfinite(ndvi_pre) & np.isfinite(ndvi_post) & perdida_radar
            )
            if con_pre.any():
                elegible_radar = float(
                    (ndvi_pre[con_pre] >= float(args.ndvi_bosque)).mean()
                )
                dndvi_en_radar = float(
                    np.median(ndvi_post[con_pre] - ndvi_pre[con_pre])
                )
            desacuerdo_optica = (
                nisar.hectareas(int(perdida_radar.sum()), mpp_x, mpp_y) >= 25.0
                and (elegible_radar < 0.2 or dndvi_en_radar > -0.1)
            )
            if desacuerdo_optica:
                print(
                    "aviso: el cambio estructural esta en vegetacion de NDVI "
                    f"baja (solo el {100.0 * elegible_radar:.0f}% con NDVI >= "
                    f"{args.ndvi_bosque:g}) o ya rebrotada (caida media "
                    f"{dndvi_en_radar:+.2f}): el detector NDVI no puede verlo; "
                    "proba --detector radar"
                )

        if inundacion.any() and confirmado:
            # Soporte NDWI: que fraccion de la firma radar de inundacion tambien
            # ve agua el optico. Corre solo cuando la confirmacion optica ya
            # bajo sus compuestos; nunca bloquea al guard radar.
            capas_post, _, motivo_ndwi = _indices(despues.fecha)
            if capas_post and "ndwi" in capas_post:
                agua_ndwi = np.isfinite(capas_post["ndwi"]) & (capas_post["ndwi"] > 0.0)
                dentro = int((inundacion & agua_ndwi).sum())
                guardia_meta["ndwi_corrobora_pct"] = round(
                    100.0 * dentro / max(1, int(inundacion.sum())), 1
                )
            else:
                guardia_meta["ndwi_motivo"] = motivo_ndwi or "sin compuesto de indices"

        nivel, nivel_explicacion = nivel_evidencia(confirmado, persistente)

        if args.indices:
            capas_antes, usados_a, motivo_a = _indices(
                antes.fecha, pareja=despues.fecha
            )
            capas_despues, usados_d, motivo_d = _indices(
                despues.fecha, solo=fuente_par
            )
            if capas_despues is None and fuente_par and fuente_par != "sentinel2":
                # El panel solo compone Sentinel-2: si el par optico salio de
                # otra fuente se cae a la del panel con aviso, en vez de dejar
                # el panel sin la fecha posterior.
                print(
                    "aviso: el panel de indices es Sentinel-2 y el par optico "
                    f"salio de {fuente_par}; el panel usa Sentinel-2 en las dos fechas"
                )
                capas_despues, usados_d, motivo_d = _indices(despues.fecha)
            if capas_antes is None or capas_despues is None:
                print(
                    "aviso: sin panel de indices "
                    f"({motivo_a or motivo_d or 'sin datos'})"
                )
            else:
                try:
                    import poster_indices

                    titulo = (
                        f"Sentinel-2 L2A · {antes.fecha[:10]} vs {despues.fecha[:10]} · "
                        f"{len(usados_a)}+{len(usados_d)} item(s)"
                    )
                    panel = poster_indices.dibujar_panel(
                        capas_antes, capas_despues, args.indices, titulo=titulo
                    )
                    print(f"indices: {panel}")
                except Exception as exc:  # noqa: BLE001 - el panel es opcional
                    print(
                        "aviso: no pude dibujar el panel "
                        f"({type(exc).__name__}: {exc})"
                    )

        if detector_ndvi:
            # naranja = desmonte optico sin senal de radar (dosel denso satura
            # el HV en parches chicos); el ruido radar sin caida optica no se pinta.
            candidato_mask = _es_candidata(
                perdida_optica,
                corroborado_radar,
                ndvi_pre,
                ndvi_post,
                float(args.dndvi_candidata),
            )
        else:
            candidato_mask = perdida_radar & ~perdida
        if args.ganancia:
            ganancia = nisar.mayoria3(valido & (delta > umbral)) & valido
        else:
            # El aumento de HV simetrico es casi todo speckle: pintarlo llena el
            # mapa de azul y tapa la perdida. Se cuenta solo si se pide.
            ganancia = np.zeros(valido.shape, dtype=bool)

        pixeles_validos = int(valido.sum())
        area_px_ha = mpp_x * mpp_y / 10000.0
        minimo_px = 0
        candidato = candidato_mask
        if float(args.mmu_ha) > 0:
            minimo_px = max(1, int(round(float(args.mmu_ha) / area_px_ha)))
            perdida = nisar.filtrar_mmu(perdida, minimo_px)
            candidato = nisar.filtrar_mmu(candidato, minimo_px)
            ganancia = nisar.filtrar_mmu(ganancia, minimo_px)
        # Cobertura de cada escena: una subfranja del swath puede dejar una franja
        # sin dato, y el visor la pinta negra como si fuera un error del render.
        # No es un bug: P05023 y P05036 cubren subfranjas distintas.
        cobertura_radar = {
            "antes": round(float(np.isfinite(np.asarray(rec_antes.datos)).mean()), 3),
            "despues": round(float(np.isfinite(np.asarray(rec_despues.datos)).mean()), 3),
        }
        for lado, valor in cobertura_radar.items():
            if valor < 0.95:
                print(
                    f"aviso: el radar cubre {valor:.0%} de la caja en el {lado}; "
                    "la franja sin dato queda negra (subfranja del swath). "
                    "Probar otra adquisicion de la misma fecha."
                )

        perdida_px = int(perdida.sum())
        candidato_px = int(candidato.sum())
        perdida_radar_ha = nisar.hectareas(int(perdida_radar.sum()), mpp_x, mpp_y)
        inundacion_ha = nisar.hectareas(int(inundacion.sum()), mpp_x, mpp_y)
        ganancia_px = int(ganancia.sum())
        bosque_px = int(pre_bosque.sum())
        area_ha = nisar.hectareas(pixeles_validos, mpp_x, mpp_y)
        perdida_ha = nisar.hectareas(perdida_px, mpp_x, mpp_y)
        candidato_ha = nisar.hectareas(candidato_px, mpp_x, mpp_y)
        ganancia_ha = nisar.hectareas(ganancia_px, mpp_x, mpp_y)
        bosque_ha = nisar.hectareas(bosque_px, mpp_x, mpp_y)
        perdida_pct = 100.0 * perdida_px / pixeles_validos
        perdida_bosque_pct = 100.0 * perdida_px / max(1, bosque_px)
        delta_medio = float(np.nanmean(delta[perdida])) if perdida_px else 0.0

        # Puente con el catastro: el poligono de la perdida es lo que el visor
        # manda a /api/catastro/afectadas. Va en todos los modos, incluido
        # `comparar`, que es el que usa el visor para el barrido.
        mascara_meta: dict = {"archivo": None, "motivo": "sin perdida"}
        if args.mascara_out and perdida_px:
            try:
                mascara_meta = _guardar_mascara(
                    Path(args.mascara_out),
                    perdida,
                    xs,
                    ys,
                    rec_antes.epsg,
                    umbral_db=umbral,
                )
                if mascara_meta["archivo"]:
                    print(
                        f"mascara de perdida: {mascara_meta['archivo']} "
                        f"({mascara_meta['poligonos']} poligonos, "
                        f"{mascara_meta['hectareas']:.0f} ha)"
                    )
            except Exception as exc:  # noqa: BLE001 - el PNG es el producto
                mascara_meta = {
                    "archivo": None,
                    "motivo": f"{type(exc).__name__}: {exc}",
                }
                print(f"aviso: no pude escribir la mascara de perdida ({exc})")

        paneles_meta: dict[str, str] = {}
        # Con el catastro activo en el visor, el resultado lleva los limites de
        # las parcelas del SNC y, sobre cada mancha roja, el numero del inmueble.
        parcelas_dibujo: list[dict] = []
        if args.catastro:
            indice = (
                Path(args.catastro_indice)
                if args.catastro_indice
                else None
            )
            try:
                if indice is None:
                    import catastro as catastro_snc

                    indice = catastro_snc.ruta_indice()
                parcelas_dibujo = _parcelas_dibujo(
                    indice,
                    epsg=rec_antes.epsg,
                    xs=xs,
                    ys=ys,
                    perdida=perdida,
                    min_ha=args.catastro_min_ha,
                )
            except Exception as exc:  # noqa: BLE001 - el mapa no depende del catastro
                print(f"aviso: no pude dibujar el catastro ({type(exc).__name__}: {exc})")
                parcelas_dibujo = []
        panel_parcelas: tuple[int, int] | None = None
        if args.modo == "delta":
            norm = np.clip((delta + rango) / (2.0 * rango), 0.0, 1.0)
            rgb = nisar.paleta("RdBu", norm)
            rgb = np.where(valido[..., None], rgb, 0)
        elif args.modo == "rgb":
            vmin_a, vmax_a = nisar.limites(db_antes)
            vmin_d, vmax_d = nisar.limites(db_despues)
            rojo = nisar.normalizar(db_antes, vmin_a, vmax_a)
            verde = nisar.normalizar(db_despues, vmin_d, vmax_d)
            azul = np.clip((delta + rango) / (2.0 * rango), 0.0, 1.0)
            rgb = (np.dstack([rojo, verde, azul]) * 255.0).astype(np.uint8)
            rgb = np.where(valido[..., None], rgb, 0)
        elif args.modo == "comparar":
            # Dos paneles con la MISMA escala de grises: antes | despues+mascara.
            juntos = np.concatenate(
                [db_antes[np.isfinite(db_antes)], db_despues[np.isfinite(db_despues)]]
            )
            vmin, vmax = nisar.limites(juntos)
            gris_antes = nisar.paleta("gray", nisar.normalizar(db_antes, vmin, vmax))
            gris_antes = np.where(np.isfinite(db_antes)[..., None], gris_antes, 0)
            gris_despues = nisar.paleta(
                "gray", nisar.normalizar(db_despues, vmin, vmax)
            )
            gris_despues = np.where(np.isfinite(db_despues)[..., None], gris_despues, 0)
            gris_despues = np.where(inundacion[..., None], CELESTE, gris_despues)
            gris_despues = np.where(candidato[..., None], NARANJA, gris_despues)
            gris_despues = np.where(perdida[..., None], ROJO, gris_despues)
            gris_despues = np.where(ganancia[..., None], AZUL, gris_despues)
            alto_panel, ancho_panel = gris_antes.shape[:2]
            separacion = max(6, ancho_panel // 150)
            hueco = np.zeros((alto_panel, separacion, 3), dtype=np.uint8)
            hueco[:, :] = (8, 9, 10)
            rgb = np.concatenate([gris_antes, hueco, gris_despues], axis=1)
            # Etiquetas de panel dibujadas sobre el compuesto antes de guardarlo.
            from PIL import Image, ImageDraw  # import local: solo lo usa este modo

            lienzo = Image.fromarray(rgb)
            dibujo = ImageDraw.Draw(lienzo)
            fuente = nisar._fuente(max(12, int(alto_panel * 0.022)))
            for x0_panel, texto in (
                (0, f"ANTES  {(antes.fecha or antes.ruta.stem)[:10]}"),
                (
                    ancho_panel + separacion,
                    f"DESPUÉS  {(despues.fecha or despues.ruta.stem)[:10]}",
                ),
            ):
                caja = dibujo.textbbox((0, 0), texto, font=fuente)
                dibujo.rectangle(
                    [
                        x0_panel + 4,
                        6,
                        x0_panel + 12 + (caja[2] - caja[0]),
                        14 + (caja[3] - caja[1]),
                    ],
                    fill=(8, 9, 10),
                )
                dibujo.text(
                    (x0_panel + 8, 8), texto, font=fuente, fill=(247, 248, 248)
                )
            rgb = np.asarray(lienzo)
            px = _px_compuesto(gris_antes.shape)
            panel_parcelas = (ancho_panel, separacion)
            # Capas sueltas para el comparador de barrido del visor. El nombre
            # (``_antes``/``_despues``) es el contrato con el frontend: no corta
            # el compuesto, apila las dos capas y las arrastra.
            paneles_meta = {
                "antes": _guardar_panel(
                    salida.with_name(f"{salida.stem}_antes.png"),
                    gris_antes,
                    max(1, px // 2),
                ).name,
                "despues": _guardar_panel(
                    salida.with_name(f"{salida.stem}_despues.png"),
                    gris_despues,
                    max(1, px // 2),
                    parcelas_dibujo or None,
                    epsg=rec_antes.epsg,
                    x0=float(xs[0]),
                    x1=float(xs[-1]),
                    y0=float(ys[-1]),
                    y1=float(ys[0]),
                ).name,
            }
        else:
            vmin, vmax = nisar.limites(db_despues)
            base = nisar.paleta("gray", nisar.normalizar(db_despues, vmin, vmax))
            rgb = np.where(valido[..., None], base, 0)
            rgb = np.where(inundacion[..., None], CELESTE, rgb)
            rgb = np.where(candidato[..., None], NARANJA, rgb)
            rgb = np.where(perdida[..., None], ROJO, rgb)
            rgb = np.where(ganancia[..., None], AZUL, rgb)

        if confirmado and persistente:
            leyenda_mascara = (
                "rojo = pérdida confirmada y persistente · naranja = candidata"
            )
        elif confirmado:
            leyenda_mascara = "rojo = pérdida confirmada · naranja = candidata"
        elif persistente:
            leyenda_mascara = "rojo = cambio persistente (sin confirmar óptico)"
        else:
            leyenda_mascara = "rojo = pérdida (cambio de HV, sin confirmar)"
        if detector_ndvi:
            leyenda_mascara = (
                "rojo = pérdida NDVI corroborada por radar · "
                "naranja = pérdida NDVI sin señal de radar"
            )
        if inundacion.any():
            leyenda_mascara += " · celeste = posible inundación (doble rebote)"
        base_txt = (
            f" · base {baseline_meta['usadas']} fechas"
            if baseline_meta["usadas"] > 1
            else ""
        ) + (" · detector NDVI" if detector_ndvi else "")
        leyenda_modo = {
            "mascara": leyenda_mascara,
            "delta": "rojo = caída de HV · azul = aumento",
            "rgb": "R = antes · G = después · B = ΔHV",
            "comparar": f"izquierda = antes · derecha = después · {leyenda_mascara}",
        }[args.modo]
        if parcelas_dibujo:
            leyenda_modo += " · contorno = parcela del SNC (padrón/finca y pérdida)"
        # Una subfranja del swath puede dejar la caja a medias: el pie lo dice
        # para que la franja negra no se lea como un error del render.
        cobertura_txt = "".join(
            f" · cubre {valor:.0%} el {lado}"
            for lado, valor in cobertura_radar.items()
            if valor < 0.95
        )
        lineas = [
            f"NISAR GCOV · cambio HV · {antes.fecha or antes.ruta.stem} -> "
            f"{despues.fecha or despues.ruta.stem}",
            f"perdida {perdida_ha:.0f} ha ({perdida_pct:.1f}%) · "
            f"dHV < -{umbral:g} dB · offset {offset_db:+.1f} dB · "
            f"{mpp:.0f} m/px · ml {ml}{base_txt}{cobertura_txt}",
            leyenda_modo,
        ]
        ancho, alto = nisar.guardar(
            rgb,
            salida,
            lineas,
            mpp,
            px,
            geojson=None if args.modo == "comparar" else args.geojson,
            epsg=rec_antes.epsg,
            x0=rec_antes.x0,
            x1=rec_antes.x1,
            y0=rec_antes.y0,
            y1=rec_antes.y1,
            parcelas=parcelas_dibujo or None,
            panel=panel_parcelas,
        )
        meta = {
            "producto": "cambio",
            **({"paneles": paneles_meta} if paneles_meta else {}),
            "antes": antes.ruta.stem,
            "despues": despues.ruta.stem,
            "escenas_antes": list(getattr(antes, "escenas_ids", [antes.ruta.stem])),
            "escenas_despues": list(getattr(despues, "escenas_ids", [despues.ruta.stem])),
            "fecha_antes": antes.fecha,
            "fecha_despues": despues.fecha,
            "coleccion_antes": antes.ruta.parent.name,
            "coleccion_despues": despues.ruta.parent.name,
            "track": antes.track,
            "frame": antes.frame,
            "bbox": [float(v) for v in args.bbox.split(",")],
            "px": [ancho, alto],
            "epsg": rec_antes.epsg,
            "mpp": round(mpp, 3),
            "modo": args.modo,
            "indice": "dHV",
            "madurez": madurez_meta,
            "crid": crid_meta,
            "calidad": {
                "looks_min": looks_min,
                "looks_mediana_antes": round(float(rec_antes.looks_mediana), 2),
                "looks_mediana_despues": round(float(rec_despues.looks_mediana), 2),
            },
            "agua": agua_meta,
            "umbral_db": umbral,
            "hv_min_db": float(args.hv_min),
            "multilook": ml,
            "grilla_analisis_m": round(ml * mpp, 1),
            "normalizado": not args.sin_normalizar,
            "offset_db": round(offset_db, 2),
            "baseline": {
                **baseline_meta,
                "cov_max": float(args.cov_max),
                "descartados_cov_ha": round(
                    nisar.hectareas(cov_descartados_px, mpp_x, mpp_y), 1
                ),
            },
            "guardia_hh": {
                **guardia_meta,
                "inundacion_ha": round(inundacion_ha, 1),
            },
            "detector": {
                "modo": "ndvi" if detector_ndvi else "radar",
                **(
                    {
                        "ndvi_bosque": float(args.ndvi_bosque),
                        "dndvi_umbral": float(args.dndvi),
                        "dndvi_candidata": float(args.dndvi_candidata),
                        "tolerancia_radar_px": 2,
                        "perdida_optica_ha": round(
                            nisar.hectareas(
                                int(perdida_optica.sum()), mpp_x, mpp_y
                            ),
                            1,
                        ),
                        "corroborada_ha": round(
                            nisar.hectareas(
                                int(corroborado_radar.sum()), mpp_x, mpp_y
                            ),
                            1,
                        ),
                        "fraccion_elegible": round(elegible_radar, 2),
                        "dndvi_en_radar": round(dndvi_en_radar, 2),
                        "desacuerdo_optica": desacuerdo_optica,
                    }
                    if detector_ndvi
                    else {}
                ),
            },
            "area_ha": round(area_ha, 1),
            "cobertura_radar": cobertura_radar,
            "bosque_ha": round(bosque_ha, 1),
            "bosque": {
                **bosque_meta,
                "bosque_ha": round(bosque_ha, 1),
                "fraccion_area_pct": round(
                    100.0 * bosque_px / max(1, pixeles_validos), 2
                ),
            },
            "perdida_ha": round(perdida_ha, 1),
            "perdida_candidata_ha": round(candidato_ha, 1),
            "perdida_radar_ha": round(perdida_radar_ha, 1),
            "mascara": mascara_meta,
            "perdida_pct": round(perdida_pct, 2),
            "perdida_bosque_pct": round(perdida_bosque_pct, 2),
            "ganancia_ha": round(ganancia_ha, 1),
            "ganancia_activa": bool(args.ganancia),
            "delta_medio_perdida_db": round(delta_medio, 2),
            "optico": {
                **optico_meta,
                "verificado": bool(confirmado),
            },
            **({"color_real": color_meta} if color_meta else {}),
            "evidencia": {
                "nivel": nivel,
                "explicacion": nivel_explicacion,
                "es_verdad_de_campo": False,
            },
            "temporal": temporal_meta,
            "mmu_ha": float(args.mmu_ha),
            "mmu_px": minimo_px,
            "catastro": {
                "activo": bool(args.catastro),
                "parcelas": len(parcelas_dibujo),
                "con_perdida": sum(
                    1 for parcela in parcelas_dibujo if parcela.get("etiqueta")
                ),
            },
            "pixeles_validos": pixeles_validos,
        }
        nisar.guardar_json(salida, meta)

    print(
        f"perdida {perdida_ha:.0f} ha ({perdida_pct:.1f}% del area, "
        f"{perdida_bosque_pct:.1f}% del bosque) | ganancia {ganancia_ha:.0f} ha"
    )
    print(f"evidencia: {nivel} (no es verdad de campo)")
    if guardia_meta["disponible"]:
        print(
            f"guardia hh: {inundacion_ha:.0f} ha de posible inundación (doble rebote)"
        )
    if confirmado:
        print(
            f"optico: {perdida_ha:.0f} ha confirmadas + {candidato_ha:.0f} ha "
            f"candidatas de {perdida_radar_ha:.0f} ha radar"
        )
    elif args.verificar_s2:
        print(f"aviso: sin confirmacion optica ({optico_meta.get('motivo')})")
    print(f"listo: {salida} ({ancho}x{alto} px)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
