/** Formato compartido por el visor y el panel de trabajos. */

export interface StatsRow {
  label: string;
  value: string;
}

export function fechaCorta(iso: string): string {
  if (!iso) return "-";
  return iso.replace("T", " ").replace("Z", " UTC");
}

// Paraguay es UTC-3 todo el año (sin horario de verano desde 2024). Se desplaza
// el instante y se lee con getUTC* para que el resultado no dependa del huso del
// navegador: la app habla de hora de Paraguay, no de la del equipo.
const DESFASE_PARAGUAY_MS = -3 * 3_600_000;
const _dos = (n: number) => String(n).padStart(2, "0");

function _localParaguay(iso: string): Date | null {
  if (!iso) return null;
  const instante = new Date(iso);
  if (Number.isNaN(instante.getTime())) return null;
  return new Date(instante.getTime() + DESFASE_PARAGUAY_MS);
}

/** "2026-11-02T03:04:05+00:00" -> "2026-11-02 00:04" (hora de Paraguay). */
export function fechaHoraParaguay(iso: string): string {
  const t = _localParaguay(iso);
  if (!t) return "-";
  return `${t.getUTCFullYear()}-${_dos(t.getUTCMonth() + 1)}-${_dos(t.getUTCDate())} `
    + `${_dos(t.getUTCHours())}:${_dos(t.getUTCMinutes())}`;
}

/** "2026-11-02T03:04:05+00:00" -> "02/11 00:04" (hora de Paraguay). */
export function cuandoParaguay(iso: string): string {
  const t = _localParaguay(iso);
  if (!t) return "-";
  return `${_dos(t.getUTCDate())}/${_dos(t.getUTCMonth() + 1)} `
    + `${_dos(t.getUTCHours())}:${_dos(t.getUTCMinutes())}`;
}

/** Hora con segundos (HH:MM:SS) en hora de Paraguay. */
export function horaParaguay(iso: string): string {
  const t = _localParaguay(iso);
  if (!t) return "--:--";
  return `${_dos(t.getUTCHours())}:${_dos(t.getUTCMinutes())}:${_dos(t.getUTCSeconds())}`;
}

export function pesoArchivo(bytes: number): string {
  return bytes >= 1_048_576
    ? `${(bytes / 1_048_576).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function _get(meta: Record<string, unknown>, ruta: string): unknown {
  let actual: unknown = meta;
  for (const parte of ruta.split(".")) {
    if (actual === null || typeof actual !== "object") return undefined;
    actual = (actual as Record<string, unknown>)[parte];
  }
  return actual;
}

/** Resumen legible del JSON de estadisticas que dejan los productos NISAR. */
export function resumenStats(meta: Record<string, unknown>): StatsRow[] {
  const filas: StatsRow[] = [];
  const agregar = (
    label: string,
    ruta: string,
    formato: (valor: unknown) => string,
  ) => {
    const valor = _get(meta, ruta);
    if (valor === undefined || valor === null || valor === "") return;
    filas.push({ label, value: formato(valor) });
  };
  const texto = (valor: unknown) => String(valor);
  const num = (valor: unknown) =>
    Number(valor).toLocaleString("es-PY", { maximumFractionDigits: 2 });
  const ha = (valor: unknown) => `${num(valor)} ha`;
  const pct = (valor: unknown) => `${Number(valor).toFixed(1)} %`;
  const db = (valor: unknown) => `${Number(valor).toFixed(1)} dB`;

  agregar("Producto", "producto", texto);
  agregar("Fecha", "fecha", texto);
  agregar("Fecha", "nisar.fecha", texto);
  agregar("Antes", "fecha_antes", texto);
  agregar("Después", "fecha_despues", texto);
  agregar("Track / frame", "track", (valor) => `${valor} / ${_get(meta, "frame") ?? "?"}`);
  agregar("Track / frame", "nisar.track", (valor) => `${valor} / ${_get(meta, "nisar.frame") ?? "?"}`);
  agregar("Fechas", "fechas", (valor) =>
    `${Array.isArray(valor) ? valor.length : "?"} fecha(s)`,
  );
  agregar("Área", "area_ha", ha);
  agregar("Bosque", "bosque_ha", ha);
  // El producto se declara "radar_candidate" cuando el par no tiene confirmacion
  // optica ni persistencia. Mostrar eso como "Perdida" a secas es lo que hacia
  // que un corrimiento de reprocesamiento se leyera como deforestacion.
  const nivelEvidencia = String(_get(meta, "evidencia.nivel") ?? "");
  const candidato = nivelEvidencia !== "" && nivelEvidencia !== "verificado";
  agregar(candidato ? "Pérdida candidata (área)" : "Pérdida (área)", "perdida_ha", ha);
  // `perdida_candidata_ha` es la pérdida que vio el óptico antes de que el radar
  // la corroborara: no es la misma métrica que la de arriba.
  agregar("Pérdida óptica (candidata)", "perdida_candidata_ha", ha);
  agregar("Pérdida radar", "perdida_radar_ha", ha);
  agregar(candidato ? "Pérdida candidata (%)" : "Pérdida (%)", "perdida_pct", pct);
  agregar(
    candidato ? "Pérdida candidata del bosque" : "Pérdida del bosque",
    "perdida_bosque_pct",
    pct,
  );
  agregar("Evidencia", "evidencia.explicacion", texto);
  agregar("CRID", "crid.mixto", (valor) =>
    valor ? "distinto entre fechas" : "igual en las dos fechas",
  );
  agregar("Ganancia", "ganancia_ha", ha);
  agregar("Cicatriz (área)", "cicatriz_ha", ha);
  agregar("Cicatriz (%)", "cicatriz_pct", pct);
  agregar("Agua (área)", "agua_ha", ha);
  agregar("Agua (%)", "agua_pct", pct);
  // Agua NISAR: comparación de dos fechas (modo_agua = comparar).
  agregar("Agua antes", "agua_antes_ha", ha);
  agregar("Agua antes (%)", "agua_antes_pct", pct);
  agregar("Agua después", "agua_despues_ha", ha);
  agregar("Agua después (%)", "agua_despues_pct", pct);
  agregar("Agua nueva", "agua_nueva_ha", ha);
  agregar("Agua perdida", "agua_perdida_ha", ha);
  agregar("Agua estable", "agua_estable_ha", ha);
  agregar("Delta de agua", "agua_delta_ha", (valor) =>
    `${Number(valor) > 0 ? "+" : ""}${num(valor)} ha`,
  );
  agregar("Delta de agua (%)", "agua_delta_pct", (valor) =>
    `${Number(valor) > 0 ? "+" : ""}${Number(valor).toFixed(1)} %`,
  );
  agregar("RVI medio", "rvi_medio", num);
  agregar("RVI p10 / p90", "rvi_p10", (valor) => `${num(valor)} / ${num(_get(meta, "rvi_p90"))}`);
  agregar("Umbral", "umbral_db", db);
  agregar("Corrimiento del par", "offset_db", db);
  agregar("HV mínimo", "hv_min_db", db);
  agregar("HH máximo", "hh_max_db", db);
  agregar("HV máximo", "hv_max_db", db);
  agregar("NDVI medio", "ndvi.medio", num);
  agregar("Correlación HV/NDVI", "correlacion", num);
  agregar("Cambio CUSUM", "cusum.cambio_ha", ha);
  agregar("Área CUSUM", "cusum.area_ha", ha);
  // Sentinel-2: si no hay compuesto, el motivo tiene que verse. Antes el panel
  // quedaba mudo y parecia que el NDVI no se habia intentado.
  agregar("Sentinel-2", "optico.disponible", (valor) =>
    valor ? "sí" : "sin compuesto",
  );
  agregar("Motivo Sentinel-2", "optico.motivo", texto);
  agregar("Ítems Sentinel-2", "optico.items_post", (valor) =>
    `${Array.isArray(valor) ? valor.length : "?"} ítem(s)`,
  );
  agregar("NDVI confirma", "optico.verificado", (valor) =>
    valor ? "sí" : "no",
  );
  agregar("Persistencia", "temporal.disponible", (valor) =>
    valor ? "sí" : "no",
  );
  agregar("Recuperado", "temporal.recuperados_ha", ha);
  agregar("Cobertura NDVI", "optico.cobertura_valida_pct", pct);
  agregar("Focos FIRMS", "focos", texto);
  agregar("Algoritmo", "algoritmo", texto);
  agregar("Humedad media", "humedad_media", (valor) =>
    `${Number(valor).toFixed(3)} m³/m³`,
  );
  agregar("Humedad p10 / p90", "humedad_p10", (valor) =>
    `${Number(valor).toFixed(3)} / ${Number(_get(meta, "humedad_p90")).toFixed(3)} m³/m³`,
  );
  agregar("Incertidumbre media", "incertidumbre_media", (valor) =>
    `${Number(valor).toFixed(3)} m³/m³`,
  );
  agregar("Cobertura válida", "cobertura_valida_pct", pct);
  agregar("Calidad limpia", "calidad_limpia_pct", pct);
  agregar("Área válida", "area_valida_ha", ha);
  agregar("Modo", "modo", texto);
  agregar("Mediana DSG", "dsg_mediana", num);
  agregar("Mediana PMI", "pmi_mediana", num);
  agregar("Mediana TSR", "tsr_mediana", num);
  agregar("DSG limpio", "dsg_limpio_pct", pct);
  agregar("PMI limpio", "pmi_limpio_pct", pct);
  agregar("TSR limpio", "tsr_limpio_pct", pct);
  agregar("DSG-PMI bias (limpio)", "dsg_pmi_bias_limpio", num);
  agregar("DSG-PMI RMSE (limpio)", "dsg_pmi_rmse_limpio", num);
  agregar("DSG-PMI corr (limpio)", "dsg_pmi_corr_limpio", num);
  agregar("Recomendación", "recomendacion", texto);
  agregar("Par de fechas", "fecha_sec", (valor) =>
    `${_get(meta, "fecha_ref") ?? "?"} → ${valor}`,
  );
  agregar("Coherencia media", "coherencia_media", num);
  agregar("Coherencia p10 / p90", "coherencia_p10", (valor) =>
    `${Number(valor).toFixed(2)} / ${Number(_get(meta, "coherencia_p90")).toFixed(2)}`,
  );
  agregar("Fase p10 / p90", "fase_p10", (valor) =>
    `${Number(valor).toFixed(1)} / ${Number(_get(meta, "fase_p90")).toFixed(1)} rad`,
  );
  agregar("Desplaz. rel. p10 / p90", "desplazamiento_rel_p10_cm", (valor) =>
    `${Number(valor).toFixed(0)} / ${Number(_get(meta, "desplazamiento_rel_p90_cm")).toFixed(0)} cm`,
  );
  agregar("Franja (2π)", "franja_cm", (valor) =>
    `${Number(valor).toFixed(1)} cm LOS`,
  );
  agregar("Componentes", "componentes", texto);
  agregar("Mayor componente", "mayor_componente_pct", pct);
  agregar("Agua (escena)", "agua_pct_escena", pct);
  agregar("Resolución", "mpp", (valor) => `${Number(valor).toFixed(0)} m/px`);
  agregar("Resolución", "metros_por_px", (valor) => `${Number(valor).toFixed(0)} m/px`);
  agregar("Salida", "px", (valor) =>
    Array.isArray(valor) ? `${valor[0]} × ${valor[1]} px` : String(valor),
  );
  const multilook = _get(meta, "multilook");
  if (typeof multilook === "number" && multilook > 1) {
    const mpp = Number(_get(meta, "mpp"));
    filas.push({
      label: "Multilook",
      value:
        Number.isFinite(mpp) && mpp > 0
          ? `${multilook}×${multilook} (~${Math.round(multilook * mpp)} m)`
          : `${multilook}×${multilook}`,
    });
  }
  const detector = _get(meta, "detector");
  if (detector && typeof detector === "object" && !Array.isArray(detector)) {
    const det = detector as Record<string, unknown>;
    if (String(det.modo ?? "") === "ndvi") {
      if (typeof det.perdida_optica_ha === "number") {
        filas.push({ label: "Caída NDVI", value: ha(det.perdida_optica_ha) });
      }
      if (typeof det.corroborada_ha === "number") {
        filas.push({
          label: "Corroborada por radar",
          value: ha(det.corroborada_ha),
        });
      }
    }
    if (det.desacuerdo_optica === true) {
      filas.push({
        label: "Aviso",
        value:
          "cambio estructural sin caída NDVI (bosque seco o rebrote): probá detector radar",
      });
    }
  }
  agregar("EPSG", "epsg", texto);
  // Agua óptica Sentinel-2 (s2_agua): áreas de la máscara y del cambio.
  const km2 = (valor: unknown) =>
    `${num(valor)} km²`;
  agregar("Agua óptica antes", "areas_km2.agua_antes", km2);
  agregar("Agua óptica después", "areas_km2.agua_despues", km2);
  agregar("Agua nueva", "areas_km2.nueva", km2);
  agregar("Agua perdida", "areas_km2.perdida", km2);
  agregar("Agua estable", "areas_km2.estable", km2);
  agregar("Color real", "color_real.habilitado", (valor) =>
    valor ? "sí (máscara solapada)" : "no",
  );
  agregar("Color real (motivo)", "color_real.motivo", texto);
  // Fondo satelital del comparador de agua NISAR (Esri World Imagery/Maxar).
  agregar("Fondo satelital", "fondo_satelital.habilitado", (valor) =>
    valor ? "sí" : "no",
  );
  agregar("Fondo satelital (fuente)", "fondo_satelital.fuente", texto);
  agregar("Fondo satelital (motivo)", "fondo_satelital.motivo", texto);
  agregar("Umbral NDWI antes", "parametros.umbral_otus_antes", (valor) =>
    Number(valor).toFixed(3),
  );
  agregar("Umbral NDWI después", "parametros.umbral_otus_despues", (valor) =>
    Number(valor).toFixed(3),
  );
  agregar("Polarización", "polarizaciones", (valor) =>
    Array.isArray(valor) ? valor.join(" · ") : String(valor),
  );
  agregar("Polarización", "polarizacion", texto);
  agregar("Colección", "coleccion", texto);

  const clases = meta.clases;
  if (clases && typeof clases === "object" && !Array.isArray(clases)) {
    for (const [nombre, valor] of Object.entries(clases as Record<string, unknown>)) {
      filas.push({ label: nombre, value: ha(valor) });
    }
  }
  return filas;
}
