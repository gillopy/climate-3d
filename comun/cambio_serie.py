"""Detección de cambio sobre una serie corta de fechas NISAR (HV en dB).

Un par de fechas confunde humedad con desmonte: la referencia es una sola
pasada. Con N fechas el criterio pasa a ser temporal y físico:

1. Para cada fecha `i`, la referencia es la **mediana de todas las anteriores**
   (en dB), no la escena previa sola.
2. Hay cambio si `HV_i` cae `umbral` dB por debajo de esa referencia y el píxel
   era bosque (`HV > hv_min`).
3. La caída tiene que **sostenerse** en todas las fechas posteriores con dato:
   un pixel que rebrota es cosecha o pulso de humedad, no desmonte.
4. La **fecha de cambio** es la primera que cumple las tres condiciones.

Es lógica pura (numpy) para poder probarla sin h5 ni red; el script arma la pila
y decide qué hacer con el resultado.
"""
from __future__ import annotations

import warnings

import numpy as np


def detectar(
    pila: np.ndarray,
    valido: np.ndarray,
    umbral: float,
    hv_min: float,
) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """Máscara, índice de la fecha de cambio y píxeles por fecha.

    ``pila`` y ``valido`` tienen forma ``(n, alto, ancho)``. El índice devuelto
    es -1 donde no se detectó cambio. ``por_fecha[i]`` cuenta los píxeles cuya
    primera detección ocurrió en la fecha ``i`` (el 0 nunca es cambio: necesita
    al menos una referencia).
    """
    pila = np.asarray(pila, dtype=np.float32)
    valido = np.asarray(valido, dtype=bool)
    if pila.ndim != 3 or pila.shape != valido.shape:
        raise ValueError("pila y valido deben ser (n, alto, ancho) y coincidir")
    n = pila.shape[0]
    if n < 2:
        raise ValueError("la serie necesita al menos 2 fechas")

    alto, ancho = pila.shape[1:]
    mascara = np.zeros((alto, ancho), dtype=bool)
    fecha = np.full((alto, ancho), -1, dtype=np.int8)
    por_fecha = [0] * n

    for i in range(1, n):
        previas = np.where(valido[:i], pila[:i], np.nan)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            base = np.nanmedian(previas, axis=0).astype(np.float32)
        caida = pila[i] - base
        candidato = (
            valido[i]
            & np.isfinite(base)
            & np.isfinite(pila[i])
            & (pila[i] > float(hv_min))
            & (caida < -abs(float(umbral)))
        )
        if not candidato.any():
            continue
        sostiene = np.ones((alto, ancho), dtype=bool)
        for j in range(i + 1, n):
            # Una fecha sin dato no confirma ni niega: no bloquea la persistencia.
            sostiene &= (~valido[j]) | (
                np.isfinite(pila[j]) & (pila[j] < base - abs(float(umbral)))
            )
        nuevo = candidato & sostiene & ~mascara
        if nuevo.any():
            mascara |= nuevo
            fecha[nuevo] = i
            por_fecha[i] = int(nuevo.sum())

    return mascara, fecha, por_fecha

