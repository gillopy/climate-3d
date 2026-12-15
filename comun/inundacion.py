"""Núcleo del producto de inundación SAR (reglas + DEM), sin red ni GDAL.

Este módulo es la física compartida del subproducto ``inundacion``: filtro de
speckle, paso a dB, máscara de cambio, restricción por DEM, terreno susceptible y
exposición de edificios. No abre HDF5, no descarga y no dibuja: los scripts
``prototipos/nisar_inundacion.py`` (las dos fuentes) y los tests lo usan igual.

Portado de los prototipos ``sar_core.py`` / ``flood_area_model.py`` sin agregar
dependencias: la morfología, el etiquetado de componentes, el HAND y el
solapamiento por área están implementados con numpy, rasterio y shapely.

Convenciones
------------
- Las entradas radiométricas son potencia lineal (sigma0/gamma0), salvo que se
  indique ``db``. Un píxel inválido es NaN en dB y False en cualquier máscara.
- Las áreas se calculan en una CRS métrica; el solapamiento es por área, nunca
  por conteo de píxeles.
- ``HAND`` acá es una aproximación por propagación de la elevación del drenaje
  más cercano en 4 vecinos, no un índice hidrológicamente condicionado.
"""
from __future__ import annotations

import numpy as np

#: Elemento estructurante de las operaciones morfológicas 3x3.
CUADRADO3 = np.ones((3, 3), dtype=bool)

#: ENL de Sentinel-1 IW GRD (aprox.) y ventana del filtro de Lee de la literatura.
ENL_DEFECTO = 4.4
VENTANA_DEFECTO = 7


# --------------------------------------------------------------------------- #
# Filtro de speckle y radiometría
# --------------------------------------------------------------------------- #
def _suma_movil(datos: np.ndarray, ventana: int) -> np.ndarray:
    """Suma de una ventana cuadrada ``ventana``x``ventana`` (borde reflejado).

    Se hace con sumas acumuladas para que el costo no dependa del tamaño de la
    ventana: el filtro de Lee necesita media y segundo momento locales y hacerlo
    con ``uniform_filter`` exigiría scipy.
    """
    if ventana <= 1:
        return np.asarray(datos, dtype="float64").copy()
    mitad = ventana // 2
    relleno = ((mitad, ventana - 1 - mitad), (mitad, ventana - 1 - mitad))
    ampliado = np.pad(np.asarray(datos, dtype="float64"), relleno, mode="reflect")
    acumulado = ampliado.cumsum(axis=0).cumsum(axis=1)
    acumulado = np.pad(acumulado, ((1, 0), (1, 0)))
    return (
        acumulado[ventana:, ventana:]
        - acumulado[:-ventana, ventana:]
        - acumulado[ventana:, :-ventana]
        + acumulado[:-ventana, :-ventana]
    )


def filtro_lee(potencia: np.ndarray, ventana: int = VENTANA_DEFECTO,
               enl: float = ENL_DEFECTO) -> np.ndarray:
    """Filtro de Lee clásico (1980) sobre potencia lineal.

    ``salida = media + W * (pixel - media)`` con
    ``W = (1 - cu²/ci²) / (1 + cu²)`` recortado a ``[0, 1]``, donde
    ``cu² = 1/ENL`` es el ruido y ``ci²`` la varianza local normalizada. Las
    zonas homogéneas se suavizan y los bordes fuertes (``ci >> cu``) se conservan.
    """
    valores = np.asarray(potencia, dtype="float64")
    media = _suma_movil(valores, ventana) / float(ventana * ventana)
    media_cuadrados = _suma_movil(valores * valores, ventana) / float(ventana * ventana)
    varianza = np.maximum(media_cuadrados - media * media, 0.0)
    cu2 = 1.0 / float(enl)
    ci2 = varianza / np.maximum(media * media, 1e-12)
    peso = np.clip((1.0 - cu2 / np.maximum(ci2, 1e-12)) / (1.0 + cu2), 0.0, 1.0)
    return (media + peso * (valores - media)).astype("float32")


def despeckle(potencia: np.ndarray, metodo: str = "lee",
              ventana: int = VENTANA_DEFECTO, enl: float = ENL_DEFECTO) -> np.ndarray:
    """Filtra el speckle de una imagen en potencia lineal (NaN se conserva).

    ``metodo``: ``lee`` (por defecto), ``mediana`` (3x3, el comportamiento viejo
    del prototipo) o ``none``. El filtro se aplica sólo a la potencia: filtrar en
    dB sesga la media.
    """
    imagen = np.asarray(potencia, dtype="float32")
    valido = np.isfinite(imagen) & (imagen > 0)
    if not valido.any():
        raise ValueError("No hay potencia positiva para filtrar.")
    salida = np.full(imagen.shape, np.nan, dtype="float32")
    if metodo == "none":
        salida[valido] = imagen[valido]
        return salida
    relleno = float(np.median(imagen[valido]))
    completo = np.where(valido, imagen, relleno)
    if metodo == "lee":
        filtrado = filtro_lee(completo, ventana=ventana, enl=enl)
    elif metodo == "mediana":
        filtrado = _mediana3(completo)
    else:
        raise ValueError(f"Método de speckle desconocido: {metodo!r}")
    conserva = valido & (filtrado > 0)
    salida[conserva] = filtrado[conserva]
    return salida


def _mediana3(datos: np.ndarray) -> np.ndarray:
    """Mediana 3x3 con borde replicado (el ``median`` 3x3 del prototipo)."""
    ampliado = np.pad(np.asarray(datos, dtype="float32"), 1, mode="edge")
    ventanas = np.stack(
        [
            ampliado[dy:dy + datos.shape[0], dx:dx + datos.shape[1]]
            for dy in range(3)
            for dx in range(3)
        ]
    )
    return np.median(ventanas, axis=0).astype("float32")


def a_db(potencia: np.ndarray) -> np.ndarray:
    """Potencia lineal -> dB; los píxeles no positivos quedan NaN.

    Un píxel sin dato no puede convertirse en un piso de dB: entraría en cualquier
    comparación de umbral como si fuera una medición.
    """
    datos = np.asarray(potencia, dtype="float32")
    valido = np.isfinite(datos) & (datos > 0)
    salida = np.full(datos.shape, np.nan, dtype="float32")
    np.log10(datos, out=salida, where=valido)
    salida *= 10.0
    return salida


def corrimiento_relativo(before_db: np.ndarray, after_db: np.ndarray,
                         estable: np.ndarray, minimo: int = 1000) -> float:
    """Mediana de (después − antes) en píxeles que no pueden inundarse.

    Dos adquisiciones no comparten calibración ni estado de humedad, así que el
    cambio trae un offset constante que no es agua. Medirlo en terreno alto y seco
    y restarlo del "después" hace comparables las dos fechas. Devuelve NaN cuando
    no hay suficientes píxeles estables.
    """
    antes = np.asarray(before_db, dtype="float64")
    despues = np.asarray(after_db, dtype="float64")
    usables = np.asarray(estable, dtype=bool) & np.isfinite(antes) & np.isfinite(despues)
    if int(usables.sum()) < int(minimo):
        return float("nan")
    return float(np.median(despues[usables] - antes[usables]))


# --------------------------------------------------------------------------- #
# Morfología binaria y componentes
# --------------------------------------------------------------------------- #
def _desplazamientos(mascara: np.ndarray) -> list[np.ndarray]:
    """Los nueve recortes 3x3 de ``mascara`` con relleno por fuera (False)."""
    alto, ancho = mascara.shape
    ampliado = np.pad(np.asarray(mascara, dtype=bool), 1, constant_values=False)
    return [
        ampliado[dy:dy + alto, dx:dx + ancho]
        for dy in range(3)
        for dx in range(3)
    ]


def dilatar(mascara: np.ndarray, iteraciones: int = 1) -> np.ndarray:
    """Dilatación 3x3: True donde algún vecino del entorno lo es."""
    salida = np.asarray(mascara, dtype=bool)
    for _ in range(max(0, int(iteraciones))):
        acumulado = np.zeros_like(salida)
        for vecino in _desplazamientos(salida):
            acumulado |= vecino
        if np.array_equal(acumulado, salida):
            break
        salida = acumulado
    return salida


def erosionar(mascara: np.ndarray, iteraciones: int = 1) -> np.ndarray:
    """Erosión 3x3: True sólo donde los nueve vecinos lo son."""
    salida = np.asarray(mascara, dtype=bool)
    for _ in range(max(0, int(iteraciones))):
        acumulado = np.ones_like(salida)
        for vecino in _desplazamientos(salida):
            acumulado &= vecino
        if np.array_equal(acumulado, salida):
            break
        salida = acumulado
    return salida


def abrir(mascara: np.ndarray, iteraciones: int = 1) -> np.ndarray:
    """Apertura: quita motas de tamaño de speckle sin borrar parches grandes."""
    return dilatar(erosionar(mascara, iteraciones), iteraciones)


def cerrar(mascara: np.ndarray, iteraciones: int = 1) -> np.ndarray:
    """Cierre: reconecta parches rotos por vegetación, caminos o speckle."""
    return erosionar(dilatar(mascara, iteraciones), iteraciones)


def componentes(mascara: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Etiqueta las componentes conexas (8 vecinos). ``(labels, tamaños)``.

    ``labels`` arranca en 0 (fondo) y ``tamaños[i]`` es el área de la componente
    ``i`` (``tamaños[0] = 0``). La búsqueda en profundidad es sobre la lista plana
    de píxeles True: el costo depende de la máscara, no de la imagen completa.
    """
    m = np.asarray(mascara, dtype=bool)
    alto, ancho = m.shape
    plano = m.ravel()
    etiquetas = np.zeros(plano.shape, dtype=np.int32)
    tamanos = [0]
    siguiente = 0
    for inicio in np.flatnonzero(plano):
        origen = int(inicio)
        if etiquetas[origen]:
            continue
        siguiente += 1
        etiquetas[origen] = siguiente
        pila = [origen]
        tamano = 0
        while pila:
            indice = pila.pop()
            tamano += 1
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
                    if plano[vecino] and not etiquetas[vecino]:
                        etiquetas[vecino] = siguiente
                        pila.append(vecino)
        tamanos.append(tamano)
    return etiquetas.reshape(alto, ancho), np.asarray(tamanos, dtype=np.int64)


def filtrar_componentes(mascara: np.ndarray, minimo: int) -> np.ndarray:
    """Deja sólo componentes conexas de al menos ``minimo`` píxeles (MMU)."""
    m = np.asarray(mascara, dtype=bool)
    if minimo <= 1 or not m.any():
        return m.copy()
    etiquetas, tamanos = componentes(m)
    conserva = tamanos >= int(minimo)
    conserva[0] = False
    return conserva[etiquetas] & m


# --------------------------------------------------------------------------- #
# Detección de agua
# --------------------------------------------------------------------------- #
def construir_candidato(
    cambio_db: np.ndarray,
    despues_db: np.ndarray,
    valido: np.ndarray,
    umbral_db: float,
    despues_max_db: float,
    min_px: int = 4,
    apertura: int = 1,
) -> np.ndarray:
    """Agua candidata: caída del cross-pol **y** nivel absoluto bajo después.

    Las dos condiciones juntas evitan que una caída por humedad del suelo pase
    como agua. Después se aplica una apertura 3x3 (quita motas de speckle) y se
    descartan las componentes menores a ``min_px``.
    """
    valida = np.asarray(valido, dtype=bool)
    candidato = (
        valida
        & np.isfinite(cambio_db)
        & np.isfinite(despues_db)
        & (cambio_db <= float(umbral_db))
        & (despues_db <= float(despues_max_db))
    )
    if apertura > 0:
        candidato = abrir(candidato, apertura)
    return filtrar_componentes(candidato & valida, min_px)


def mascara_agua_abierta(cross_db: np.ndarray, co_db: np.ndarray, valido: np.ndarray,
                         cross_max_db: float, co_max_db: float) -> np.ndarray:
    """Agua presente en una escena: las dos polarizaciones por debajo del corte."""
    return (
        np.asarray(valido, dtype=bool)
        & np.isfinite(cross_db)
        & np.isfinite(co_db)
        & (cross_db <= float(cross_max_db))
        & (co_db <= float(co_max_db))
    )


def mascara_agua_nueva(
    antes_cross: np.ndarray,
    antes_co: np.ndarray,
    despues_cross: np.ndarray,
    despues_co: np.ndarray,
    valido: np.ndarray,
    despues_cross_max: float = -17.0,
    despues_co_max: float = -13.0,
    antes_cross_max: float = -17.0,
    antes_co_max: float = -12.0,
    umbral_db: float = 2.5,
    min_px: int = 4,
) -> np.ndarray:
    """Agua nueva en un par NISAR L-band calibrado sin DEM.

    El agua abierta nueva es oscura en ambas polarizaciones después
    (``HV <= despues_cross_max`` y ``HH <= despues_co_max``). Para separar el
    agua nueva de la que ya estaba oscura (agua permanente, suelo húmedo o
    vegetación seca), se exige además que el píxel **no** estuviera igual de
    oscuro antes (compuerta ``antes_*``, deliberadamente más amplia que la de
    agua) o que haya caído en las dos polarizaciones (``Δ <= -umbral_db``).

    Los valores por defecto salen de la calibración NISAR contra NDWI
    Sentinel-2 en la caja amplia de Paraguay (2026-08-27 / 2026-12-13). Se
    aplica filtro de componentes mínimos ``min_px`` al final.
    """
    valida = np.asarray(valido, dtype=bool)
    agua_despues = mascara_agua_abierta(
        despues_cross, despues_co, valida, despues_cross_max, despues_co_max
    )
    oscuro_antes = mascara_agua_abierta(
        antes_cross, antes_co, valida, antes_cross_max, antes_co_max
    )
    a_cross = np.asarray(antes_cross, dtype="float32")
    a_co = np.asarray(antes_co, dtype="float32")
    d_cross = np.asarray(despues_cross, dtype="float32")
    d_co = np.asarray(despues_co, dtype="float32")
    with np.errstate(invalid="ignore"):
        cambio_cross = d_cross - a_cross
        cambio_co = d_co - a_co
    corte = -abs(float(umbral_db))
    caida = (
        valida
        & np.isfinite(cambio_cross)
        & np.isfinite(cambio_co)
        & (cambio_cross <= corte)
        & (cambio_co <= corte)
    )
    nueva = agua_despues & (~oscuro_antes | caida)
    return filtrar_componentes(nueva & valida, int(min_px))


def mascara_permanente_estable(
    antes_cross: np.ndarray,
    antes_co: np.ndarray,
    despues_cross: np.ndarray,
    despues_co: np.ndarray,
    valido: np.ndarray,
    antes_cross_max: float = -19.0,
    antes_co_max: float = -14.0,
    despues_cross_max: float = -18.0,
    despues_co_max: float = -14.0,
) -> np.ndarray:
    """Cuerpos de agua estables en un par NISAR: oscuros en las dos fechas.

    Exigir oscuridad en ambas adquisiciones evita pintar como agua permanente
    la cola oscura del terreno seco de la fecha "antes" (en L-band el suelo con
    poca vegetación también baja HV/HH)."""
    return (
        mascara_agua_abierta(
            antes_cross, antes_co, valido, antes_cross_max, antes_co_max
        )
        & mascara_agua_abierta(
            despues_cross, despues_co, valido, despues_cross_max, despues_co_max
        )
    )


# --------------------------------------------------------------------------- #
# DEM: nivel de referencia, filtros y HAND
# --------------------------------------------------------------------------- #
def nivel_referencia(dem: np.ndarray, semilla: np.ndarray,
                     candidato: np.ndarray | None = None) -> float:
    """Mediana del DEM sobre el agua permanente; percentil 20 como respaldo.

    La mediana sobre la semilla es el nivel del río antes del evento. Si la
    semilla tiene menos de 100 píxeles se usa el percentil 20 del candidato, que
    es más conservador que la mediana de todo el cuadro.
    """
    valores = np.asarray(dem, dtype="float32")[np.asarray(semilla, bool) & np.isfinite(dem)]
    if valores.size >= 100:
        return float(np.median(valores))
    if candidato is not None:
        valores = np.asarray(dem, dtype="float32")[np.asarray(candidato, bool) & np.isfinite(dem)]
        if valores.size:
            return float(np.percentile(valores, 20))
    raise ValueError("No hay DEM suficiente para estimar el nivel de referencia.")


def _estadisticas(etiquetas: np.ndarray, cantidad: int, valores: np.ndarray):
    """Tamaño, media y máximo de cada componente (ignora NaN en ``valores``)."""
    if cantidad == 0:
        vacio = np.zeros(0, dtype="float64")
        return np.zeros(0, np.int64), vacio, vacio
    tamanos = np.bincount(etiquetas.ravel(), minlength=cantidad + 1)[1:].astype(np.int64)
    finitos = np.isfinite(valores)
    suma = np.bincount(etiquetas.ravel(), weights=np.where(finitos, valores, 0.0).ravel(),
                       minlength=cantidad + 1)[1:]
    cuenta = np.bincount(etiquetas.ravel(), weights=finitos.astype("float64").ravel(),
                         minlength=cantidad + 1)[1:]
    with np.errstate(invalid="ignore", divide="ignore"):
        media = np.where(cuenta > 0, suma / np.maximum(cuenta, 1.0), np.nan)
    maximo = np.full(cantidad + 1, -np.inf, dtype="float64")
    relleno = np.where(finitos, valores, -np.inf).ravel()
    np.maximum.at(maximo, etiquetas.ravel(), relleno)
    maximo = np.where(np.isfinite(maximo[1:]), maximo[1:], np.nan)
    return tamanos, media, maximo


def refinar_por_dem(
    candidato: np.ndarray,
    dem: np.ndarray,
    valido: np.ndarray,
    referencia: float,
    max_pixel: float = 5.0,
    max_media: float = 4.0,
    max_componente: float = 10.0,
    cierre: int = 1,
    min_px: int = 4,
) -> tuple[np.ndarray, dict]:
    """Aplica el cierre y las tres compuertas de elevación a los candidatos.

    ``max_pixel`` recorta por píxel (nada por encima de la superficie de agua),
    ``max_media`` y ``max_componente`` descartan componentes que trepan la ladera
    aunque algún píxel suelto quede bajo. Sin DEM finito el píxel no es candidato.
    """
    trabajo = np.asarray(candidato, dtype=bool).copy()
    if cierre > 0:
        trabajo = cerrar(trabajo, cierre)
    elevacion = np.asarray(dem, dtype="float32")
    trabajo &= np.asarray(valido, bool) & np.isfinite(elevacion)
    tope = float(referencia) + float(max_pixel)
    antes_de_cota = int(trabajo.sum())
    trabajo &= elevacion <= tope
    info = {
        "tope_pixel_m": tope,
        "componentes": 0,
        "conservadas": 0,
        "descartadas": 0,
        "descartado_por_pixel": antes_de_cota - int(trabajo.sum()),
    }
    if not trabajo.any():
        return np.zeros_like(trabajo), info
    etiquetas, tamanos_componentes = componentes(trabajo)
    cantidad = int(tamanos_componentes.size) - 1 if tamanos_componentes.size else 0
    tamanos, medias, maximos = _estadisticas(etiquetas, cantidad, elevacion)
    conserva = (
        (tamanos >= int(min_px))
        & np.isfinite(medias) & (medias <= float(referencia) + float(max_media))
        & np.isfinite(maximos) & (maximos <= float(referencia) + float(max_componente))
    )
    idx = np.arange(1, int(cantidad) + 1)
    final = np.isin(etiquetas, idx[conserva]) & trabajo
    info["componentes"] = int(cantidad)
    info["conservadas"] = int(conserva.sum())
    info["descartadas"] = int((~conserva).sum())
    return final, info


def propagar_elevacion(dem: np.ndarray, semilla: np.ndarray,
                       tope_iteraciones: int = 4000) -> np.ndarray:
    """Elevación del drenaje más cercano, propagada en 4 vecinos.

    Aproximación de ``bhtt``/HAND: la distancia real sería euclidiana y acá la
    onda avanza por Manhattan. En una llanura anegada la diferencia de nivel entre
    drenajes vecinos es de centímetros, así que la aproximación no cambia la
    compuerta de metros.
    """
    valores = np.full(np.shape(dem), np.nan, dtype="float32")
    origen = np.asarray(semilla, bool) & np.isfinite(dem)
    valores[origen] = np.asarray(dem, dtype="float32")[origen]
    if not origen.any():
        return valores
    for _ in range(max(1, int(tope_iteraciones))):
        ampliado = np.pad(valores, 1, constant_values=np.nan)
        mejor = np.fmin(
            np.fmin(ampliado[:-2, 1:-1], ampliado[2:, 1:-1]),
            np.fmin(ampliado[1:-1, :-2], ampliado[1:-1, 2:]),
        )
        faltan = ~np.isfinite(valores)
        nuevo = np.where(faltan & np.isfinite(mejor), mejor, valores)
        if np.array_equal(np.isfinite(nuevo), np.isfinite(valores)):
            return nuevo
        valores = nuevo
    return valores


def hand(dem: np.ndarray, drenaje: np.ndarray) -> np.ndarray:
    """Altura sobre el drenaje más cercano (m), aproximada."""
    return (np.asarray(dem, dtype="float32")
            - propagar_elevacion(dem, drenaje)).astype("float32")


def conectar(semilla: np.ndarray, region: np.ndarray,
             tope_iteraciones: int = 6000) -> np.ndarray:
    """Parte de ``region`` conectada (8 vecinos) a la ``semilla``."""
    semilla = np.asarray(semilla, bool)
    region = np.asarray(region, bool)
    actual = semilla & region
    if not actual.any():
        return actual
    for _ in range(max(1, int(tope_iteraciones))):
        crecido = dilatar(actual, 1) & region
        if np.array_equal(crecido, actual):
            return actual
        actual = crecido
    return actual


def terreno_susceptible(dem: np.ndarray, valido: np.ndarray, superficie_agua: float,
                        semilla: np.ndarray, max_hand: float = 5.0,
                        drenaje: np.ndarray | None = None) -> np.ndarray:
    """Terreno bajo la superficie de agua y conectado hidráulicamente a ella.

    Es una extensión de peligro, no agua observada: sirve para pintar la llanura
    que quedaría bajo el nivel asumido, con ``HAND`` como compuerta opcional
    (``max_hand <= 0`` la apaga).
    """
    elevacion = np.asarray(dem, dtype="float32")
    bajo = (np.asarray(valido, bool) & np.isfinite(elevacion)
            & (elevacion <= float(superficie_agua)))
    if not bajo.any():
        return np.zeros_like(bajo)
    if max_hand > 0:
        cauce = drenaje if drenaje is not None else np.asarray(semilla, bool)
        ht = hand(elevacion, cauce)
        bajo &= np.isfinite(ht) & (ht <= float(max_hand))
    return conectar(np.asarray(semilla, bool), bajo)


def profundidad(dem: np.ndarray, final: np.ndarray, referencia: float,
                subida: float) -> np.ndarray:
    """Proxy de profundidad (m): superficie de agua asumida menos el terreno."""
    superficie = float(referencia) + float(subida)
    elevacion = np.asarray(dem, dtype="float32")
    salida = np.full(elevacion.shape, np.nan, dtype="float32")
    dentro = np.asarray(final, bool) & np.isfinite(elevacion)
    salida[dentro] = np.clip(superficie - elevacion[dentro], 0.0, None)
    return salida


def otsu(histograma_de: np.ndarray, bins: int = 256) -> float:
    """Umbral de Otsu sobre una muestra 1-D (referencia del histograma de cambio)."""
    valores = np.asarray(histograma_de, dtype="float64")
    valores = valores[np.isfinite(valores)]
    if valores.size < 2:
        raise ValueError("Otsu necesita al menos dos valores finitos.")
    hist, bordes = np.histogram(valores, bins=bins)
    centros = (bordes[:-1] + bordes[1:]) / 2.0
    w0 = np.cumsum(hist).astype("float64")
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * centros)
    mt = m0[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        mu0 = m0 / w0
        mu1 = (mt - m0) / w1
        entre = w0 * w1 * (mu0 - mu1) ** 2
    entre = np.where((w0 > 0) & (w1 > 0), entre, -np.inf)[:-1]
    mejor = float(np.max(entre))
    meseta = np.flatnonzero(entre >= mejor - 1e-9 * max(1.0, abs(mejor)))
    return float(centros[meseta].mean())


# --------------------------------------------------------------------------- #
# Vectores y exposición (rasterio/shapely sólo cuando se usan)
# --------------------------------------------------------------------------- #
def poligonos(mascara: np.ndarray, transform, crs: str, simplificar: float = 2.0):
    """Vectoriza una máscara booleana en la CRS de la grilla.

    ``simplificar`` está en unidades de la CRS (metros en UTM) y sólo achica el
    vértice de los bordes de píxel; la topología se conserva.
    """
    import shapely
    from rasterio.features import shapes
    from shapely.geometry import shape

    m = np.asarray(mascara, dtype=bool)
    if not m.any():
        return []
    geometrias = [
        shape(geom)
        for geom, valor in shapes(m.astype("uint8"), mask=m, transform=transform)
        if valor == 1
    ]
    if simplificar and simplificar > 0:
        geometrias = list(shapely.simplify(geometrias, simplificar, preserve_topology=True))
    return [geom for geom in geometrias if geom is not None and not geom.is_empty]


def preparar_geometrias(geometrias):
    """Geometrías válidas y no vacías (repara las inválidas con ``make_valid``).

    Se procesa sobre el arreglo completo: con 200 mil huellas, un ``is_valid`` por
    geometría en Python cuesta minutos.
    """
    import shapely

    if len(geometrias) == 0:
        return []
    arreglo = np.asarray([geom for geom in geometrias if geom is not None], dtype=object)
    if arreglo.size == 0:
        return []
    validas = shapely.is_valid(arreglo)
    if not validas.all():
        arreglo[~validas] = shapely.make_valid(arreglo[~validas])
    conserva = ~shapely.is_empty(arreglo)
    return list(arreglo[conserva])


def reproyectar(geometrias, transformador):
    """Reproyecta un arreglo de geometrías con un ``pyproj.Transformer``.

    ``shapely.ops.transform`` quedó deprecado en Shapely 2.1; ``shapely.transform``
    recibe las coordenadas de **todas** las geometrías de una vez, que es lo que
    hace usable la exposición con 200 mil huellas.
    """
    import shapely

    arreglo = np.asarray(geometrias, dtype=object)
    if arreglo.size == 0:
        return arreglo

    def _funcion(coordenadas):
        x, y = transformador.transform(coordenadas[:, 0], coordenadas[:, 1])
        return np.column_stack([x, y])

    return shapely.transform(arreglo, _funcion)


def candidatos_por_raster(geometrias, mascara: np.ndarray, transform,
                          margen_px: int = 1) -> np.ndarray:
    """Edificios cuya caja de píxeles toca la máscara del raster.

    Es el prefiltro que evita intersectar 240 mil huellas contra una capa de
    inundación: la imagen integral de la máscara responde por caja en O(1), y sólo
    los candidatos pagan la intersección exacta. Un edificio puede quedar como
    candidato sin tocar la capa (un píxel en su patio), pero su área de solape da
    cero: no cambia el resultado.
    """
    import shapely

    arreglo = np.asarray(geometrias, dtype=object)
    salida = np.zeros(arreglo.size, dtype=bool)
    if arreglo.size == 0:
        return salida
    m = np.asarray(mascara, dtype=bool)
    if not m.any():
        return salida
    alto, ancho = m.shape
    integral = np.pad(m.astype("int32").cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    limites = shapely.bounds(arreglo)  # (n, 4): minx, miny, maxx, maxy
    inversa = ~transform
    columnas_a, filas_a = inversa * (limites[:, 0], limites[:, 3])
    columnas_b, filas_b = inversa * (limites[:, 2], limites[:, 1])
    columnas0 = np.floor(np.minimum(columnas_a, columnas_b)).astype("int64") - margen_px
    columnas1 = np.ceil(np.maximum(columnas_a, columnas_b)).astype("int64") + margen_px
    filas0 = np.floor(np.minimum(filas_a, filas_b)).astype("int64") - margen_px
    filas1 = np.ceil(np.maximum(filas_a, filas_b)).astype("int64") + margen_px
    np.clip(columnas0, 0, ancho - 1, out=columnas0)
    np.clip(columnas1, 0, ancho - 1, out=columnas1)
    np.clip(filas0, 0, alto - 1, out=filas0)
    np.clip(filas1, 0, alto - 1, out=filas1)
    cuentas = (
        integral[filas1 + 1, columnas1 + 1]
        - integral[filas0, columnas1 + 1]
        - integral[filas1 + 1, columnas0]
        + integral[filas0, columnas0]
    )
    salida[cuentas > 0] = True
    return salida


def solapamiento_por_area(edificios, capa) -> np.ndarray:
    """Área de cada edificio cubierta por los polígonos de ``capa`` (m²).

    Las capas vectorizadas de una máscara no se solapan entre sí, así que la unión
    de los polígonos suma exacto y equivale a intersectar uno por uno. Unir y
    preparar la geometría evita el árbol espacial con millones de pares borde-malla
    que hacía tardar minutos una caja urbana: se consulta una vez qué edificios
    tocan la capa y sólo esos se intersectan.
    """
    import shapely

    salida = np.zeros(len(edificios), dtype="float64")
    if len(edificios) == 0 or len(capa) == 0:
        return salida
    arreglo = np.asarray(edificios, dtype=object)
    union = shapely.union_all(np.asarray(capa, dtype=object))
    if union is None or union.is_empty:
        return salida
    shapely.prepare(union)
    toca = shapely.intersects(arreglo, union)
    indices = np.flatnonzero(toca)
    if indices.size == 0:
        return salida
    areas = shapely.area(shapely.intersection(arreglo[indices], union))
    np.add.at(salida, indices, areas)
    return salida


def fraccion(solape_m2: np.ndarray, area_m2: np.ndarray) -> np.ndarray:
    """``solape / área`` recortado a ``[0, 1]``; área cero devuelve 0."""
    area = np.asarray(area_m2, dtype="float64")
    denominador = np.where(area > 0, area, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        valores = np.asarray(solape_m2, dtype="float64") / denominador
    return np.clip(np.nan_to_num(valores, nan=0.0), 0.0, 1.0)


def area_km2(geometrias) -> float:
    """Área total (km²) de una lista de polígonos en una CRS métrica."""
    import shapely

    if len(geometrias) == 0:
        return 0.0
    return float(shapely.area(np.asarray(geometrias, dtype=object)).sum()) / 1e6
