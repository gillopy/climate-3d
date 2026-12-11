"""Reparte los cuadros de un render en tramos y los corre en varios procesos.

Los renderers que ya saben renderizar un rango en un proceso hijo (`--rango S E`)
usan estas tres piezas para correr varios lotes a la vez sin duplicar lógica:

* `paralelo_sugerido(px)` — cuántos procesos conviene abrir, mirando núcleos
  **físicos** y RAM libre (con un colchón). Es conservador: en máquinas chicas o
  con poca memoria devuelve 1.
* `repartir(n, paralelo, lote)` — rangos 1-based contiguos. Con `paralelo > 1`
  arma tantos tramos como procesos quepan (una sola tanda); si no, respeta
  `lote` (cuadros por proceso) como antes.
* `correr(lotes, construir, paralelo, aviso, inicio)` — ejecuta los comandos en
  paralelo; el tamaño de lote lo decide `repartir`.

`CLIMATE3D_PARALELO` fuerza el valor a mano (bajar a 1 para depurar o subir en
máquinas con mucha memoria).
"""
from __future__ import annotations

import concurrent.futures
import math
import os
import subprocess
import time
from collections.abc import Callable, Sequence


def _memoria_por_proceso_gb(px: int, paraguay: bool = True) -> float:
    """RAM estimada por cuadro. Medido ~0.42 GB a 2712 px en modo Paraguay.

    El disco completo reproyecta toda la esfera y pide bastante más; se estima
    con un margen amplio para no abrir procesos de más.
    """
    base = 0.42 if paraguay else 1.5
    return max(0.35, base * (max(1, px) / 2712.0) ** 2)


def paralelo_sugerido(px: int = 2712, paraguay: bool = True) -> int:
    """Procesos de render a la vez: CPU física y RAM libre, con techo 4.

    Deja dos núcleos físicos libres para el sistema y la app. La RAM se mira con
    un colchón del 25 %. En máquinas chicas o con poca memoria devuelve 1.
    """
    entorno = os.environ.get("CLIMATE3D_PARALELO", "").strip()
    if entorno:
        try:
            valor = int(entorno)
            if valor >= 1:
                return valor
        except ValueError:
            pass
    try:
        import psutil

        fisicos = psutil.cpu_count(logical=False) or 2
        libre = psutil.virtual_memory().available
    except Exception:
        # Sin psutil, la mitad de los lógicos deja aire para la app.
        fisicos = max(1, (os.cpu_count() or 2) // 2)
        libre = None
    por_cpu = max(1, min(4, fisicos - 2))
    if libre is None:
        return por_cpu
    por_ram = max(
        1, int((libre * 0.75) / (_memoria_por_proceso_gb(px, paraguay) * 1e9))
    )
    return max(1, min(por_cpu, por_ram, 4))


def repartir(n: int, paralelo: int, lote: int = 1) -> list[tuple[int, int]]:
    """Rangos contiguos 1-based para los procesos de render."""
    if n <= 0:
        return []
    if paralelo > 1:
        tam = max(1, math.ceil(n / min(paralelo, n)))
    else:
        tam = max(1, lote)
    return [(s, min(s + tam - 1, n)) for s in range(1, n + 1, tam)]


def correr(
    lotes: Sequence[tuple[int, int]],
    construir: Callable[[int, int], list[str]],
    paralelo: int,
    aviso: Callable[[int, int, float], None],
    inicio: float,
) -> None:
    """Corre cada rango en un proceso; si falla uno, cancela los pendientes."""

    def _uno(rango: tuple[int, int]) -> tuple[int, int]:
        s, e = rango
        subprocess.run(construir(s, e), check=True)
        return rango

    if paralelo <= 1 or len(lotes) <= 1:
        for rango in lotes:
            s, e = _uno(rango)
            aviso(s, e, time.time() - inicio)
        return

    with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(paralelo, len(lotes))) as pool:
        futuros = {pool.submit(_uno, rango): rango for rango in lotes}
        try:
            for futuro in concurrent.futures.as_completed(futuros):
                s, e = futuro.result()
                aviso(s, e, time.time() - inicio)
        except BaseException:
            for futuro in futuros:
                futuro.cancel()
            raise
