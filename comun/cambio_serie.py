"""Detección de cambio sobre una serie corta de fechas NISAR (HV en dB).

Un par de fechas confunde humedad con desmonte: la referencia es una sola
pasada y el umbral termina midiendo el offset radiométrico entre escenas. Con N
fechas el criterio pasa a ser temporal:

1. La referencia es la **primera fecha** de la serie, corregida por el
   corrimiento global de cada fecha posterior (mediana del delta, la misma
   corrección del modo par). Dos pasadas del mismo track no salen con el mismo
   nivel absoluto.
2. Hay cambio si `HV_i` cae `umbral` dB por debajo de esa referencia y el píxel
   **era bosque** en la referencia (`base > hv_min`). La puerta mira la
   referencia, no la fecha de detección: el píxel que más perdió suele quedar
   por debajo de `hv_min` justamente por el cambio.
3. La caída tiene que **sostenerse** en todas las fechas posteriores con dato:
   un píxel que rebrota es cosecha o pulso de humedad, no desmonte.
4. La **fecha de cambio** es la primera que cumple las tres condiciones.

Se usa la primera fecha y no una mediana móvil porque la mediana móvil pierde
las pérdidas graduales: un píxel que baja 0,8 dB por fecha acumula 2,4 dB en
tres fechas y nunca muestra un salto mayor al umbral.

Es lógica pura (numpy) para poder probarla sin h5 ni red; el script arma la pila
y decide qué hacer con el resultado.
"""
from __future__ import annotations

import warnings

import numpy as np


def _corrimiento(delta: np.ndarray, valido: np.ndarray) -> float:
    """Mediana del delta sobre los píxeles comparables (offset global en dB)."""
    muestra = np.asarray(delta)[valido & np.isfinite(delta)]
    if muestra.size == 0:
        return 0.0
    return float(np.median(muestra))


def referencias_estacionales(
    fechas: list[str], tolerancia_dias: int = 60
) -> list[int]:
    """Índice de la referencia estacional de cada fecha (-1 si no hay partner).

    Un cambio de cobertura no se puede separar de la fenología comparando junio
    con octubre: el dosel chaqueño pierde biomasa en la seca y vuelve. La
    referencia correcta es **el mismo mes de otro año**. Se busca, entre las
    fechas anteriores, la de otro año con día del año más cercano (distancia
    circular, así diciembre-enero también empareja) dentro de la tolerancia.

    Devuelve -1 cuando no hay partner: la primera fecha de la serie todavía no
    tiene un año anterior contra el cual medirse. Ojo, 0 es un índice válido
    (la primera fecha puede ser el partner), por eso el centinela es -1.
    """
    import datetime as _dt

    anios: list[int] = []
    dias: list[int] = []
    for texto in fechas:
        try:
            fecha = _dt.date.fromisoformat(str(texto)[:10])
        except ValueError as exc:
            raise ValueError(f"fecha inválida en la serie: {texto!r}") from exc
        anios.append(fecha.year)
        dias.append(fecha.timetuple().tm_yday)

    salida = [-1] * len(fechas)
    salida[0] = 0
    for i in range(1, len(fechas)):
        mejor, mejor_dist = None, None
        for j in range(i):
            if anios[j] == anios[i]:
                continue
            distancia = abs(dias[i] - dias[j])
            distancia = min(distancia, 365 - distancia)
            if distancia <= tolerancia_dias and (
                mejor_dist is None or distancia <= mejor_dist
            ):
                mejor, mejor_dist = j, distancia
        if mejor is not None:
            salida[i] = mejor
    return salida


def heredar_fecha(
    mascara: np.ndarray, fecha: np.ndarray, pasadas: int = 6
) -> np.ndarray:
    """Fecha más temprana del entorno para los píxeles que no tienen la propia.

    Un filtro de mayoría 3x3 puede agregar un píxel que nunca fue candidato. Se
    hereda la fecha del vecino más temprano para que el color por fecha cubra
    toda la máscara y las hectáreas por fecha sumen el total.

    Las fechas originales se conservan como donantes aunque la mayoría 3x3 las
    haya descartado: son detecciones reales, y borrarlas antes de heredar deja
    los huecos sin ninguna referencia.
    """
    fecha = np.asarray(fecha).astype(np.int8).copy()
    mascara = np.asarray(mascara, dtype=bool)
    alto, ancho = fecha.shape
    for _ in range(max(1, int(pasadas))):
        sin_fecha = mascara & (fecha < 0)
        if not sin_fecha.any():
            break
        relleno = np.pad(fecha, 1, constant_values=-1)
        minimos = np.full(fecha.shape, 127, dtype=np.int16)
        for dy in (0, 1, 2):
            for dx in (0, 1, 2):
                if dy == 1 and dx == 1:
                    continue
                vecino = relleno[dy : dy + alto, dx : dx + ancho]
                minimos = np.where((vecino >= 0) & (vecino < minimos), vecino, minimos)
        fecha = np.where(sin_fecha & (minimos < 127), minimos, fecha).astype(np.int8)
    return np.where(mascara, fecha, -1).astype(np.int8)


def corrimientos(
    pila: np.ndarray, valido: np.ndarray, referencias: list[int] | None = None
) -> list[float]:
    """Offsets globales en dB de cada fecha respecto de su referencia.

    Transparencia para el JSON: si una fecha viene corrida 3 dB, el detector lo
    resta y el usuario tiene que poder verlo. Con baseline estacional cada fecha
    se mide contra su partner, no contra la primera.
    """
    pila = np.asarray(pila, dtype=np.float32)
    valido = np.asarray(valido, dtype=bool)
    n = pila.shape[0]
    refs = [0] * n if referencias is None else [int(r) for r in referencias]
    salida = [0.0]
    for i in range(1, n):
        delta = pila[i] - pila[refs[i]]
        comparable = valido[i] & valido[refs[i]] & np.isfinite(delta)
        salida.append(round(_corrimiento(delta, comparable), 2))
    return salida


def detectar(
    pila: np.ndarray,
    valido: np.ndarray,
    umbral: float,
    hv_min: float,
    corregir: bool = True,
    referencias: list[int] | None = None,
) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """Máscara, índice de la fecha de cambio y píxeles por fecha.

    ``pila`` y ``valido`` tienen forma ``(n, alto, ancho)``. El índice devuelto
    es -1 donde no se detectó cambio. ``por_fecha[i]`` cuenta los píxeles cuya
    primera detección ocurrió en la fecha ``i`` (la 0 nunca cambia: es la
    referencia).

    ``referencias`` permite que cada fecha se mida contra su propia referencia
    (por ejemplo el mismo mes del año anterior, ver
    :func:`referencias_estacionales`). Por defecto todas apuntan a la 0.

    Con ``corregir=False`` no se resta el corrimiento global; sirve para probar
    la lógica de persistencia sobre escenas sintéticas uniformes, donde la
    mediana del delta sería el propio cambio.
    """
    pila = np.asarray(pila, dtype=np.float32)
    valido = np.asarray(valido, dtype=bool)
    if pila.ndim != 3 or pila.shape != valido.shape:
        raise ValueError("pila y valido deben ser (n, alto, ancho) y coincidir")
    n = pila.shape[0]
    if n < 2:
        raise ValueError("la serie necesita al menos 2 fechas")
    refs = [0] * n if referencias is None else [int(r) for r in referencias]
    if len(refs) != n or any(r < 0 or r >= n for r in refs):
        raise ValueError("referencias inválidas para la serie")

    alto, ancho = pila.shape[1:]
    mascara = np.zeros((alto, ancho), dtype=bool)
    fecha = np.full((alto, ancho), -1, dtype=np.int8)
    por_fecha = [0] * n

    umbral = abs(float(umbral))
    hv_min = float(hv_min)

    deltas: list[np.ndarray] = []
    for i in range(n):
        if i == 0 or refs[i] == i:
            deltas.append(np.zeros((alto, ancho), dtype=np.float32))
            continue
        base = pila[refs[i]]
        delta = pila[i] - base
        comparable = valido[i] & valido[refs[i]] & np.isfinite(delta)
        if corregir:
            delta = delta - _corrimiento(delta, comparable)
        deltas.append(delta.astype(np.float32))

    for i in range(1, n):
        if refs[i] == i:
            continue
        base = pila[refs[i]]
        # La puerta de bosque se evalúa sobre la REFERENCIA, no sobre la fecha de
        # detección: el píxel que más perdió suele caer por debajo de `hv_min`
        # justamente por el cambio, y con la puerta en `pila[i]` se perdía el
        # caso más claro (desmonte fuerte).
        candidato = (
            valido[i]
            & valido[refs[i]]
            & np.isfinite(base)
            & np.isfinite(pila[i])
            & (base > hv_min)
            & (deltas[i] < -umbral)
        )
        if not candidato.any():
            continue
        sostiene = np.ones((alto, ancho), dtype=bool)
        for j in range(i + 1, n):
            # Una fecha sin dato no confirma ni niega: no bloquea la persistencia.
            sostiene &= (~valido[j]) | (np.isfinite(deltas[j]) & (deltas[j] < -umbral))
        nuevo = candidato & sostiene & ~mascara
        if nuevo.any():
            mascara |= nuevo
            fecha[nuevo] = i
            por_fecha[i] = int(nuevo.sum())

    return mascara, fecha, por_fecha
