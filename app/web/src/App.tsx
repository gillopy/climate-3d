import { useCallback, useEffect, useState } from "react";
import {
  cancelJob,
  createJob,
  getCatalog,
  getDates,
  getJob,
  getJobs,
  revealJob,
  subscribeJob,
} from "./api";
import { JobPanel } from "./components/JobPanel";
import { NisarView } from "./components/NisarView";
import { Reloj } from "./components/controls/Clock";
import { RecipeForm } from "./components/RecipeForm";
import { ajustarFechas, valorAjustado } from "./opciones";
import type {
  CatalogResponse,
  DatesResponse,
  Job,
  JobSummary,
  Params,
  Product,
} from "./types";

const EN_MARCHA = (estado: JobSummary["status"]) =>
  estado === "queued" || estado === "running";

const STORAGE_VISTA = "climate3d:vista";
const STORAGE_PRODUCTO = "climate3d:producto";
const STORAGE_PARAMS_PREFIX = "climate3d:params:";

function valoresIniciales(producto: Product): Params {
  const salida: Params = {};
  for (const spec of producto.params) {
    salida[spec.name] = spec.default as Params[string];
  }
  return salida;
}

function leerParamsGuardados(producto: Product): Params {
  const base = valoresIniciales(producto);
  try {
    const crudo = window.localStorage.getItem(`${STORAGE_PARAMS_PREFIX}${producto.id}`);
    if (!crudo) return base;
    const guardado = JSON.parse(crudo) as Record<string, unknown>;
    if (!guardado || typeof guardado !== "object") return base;
    for (const spec of producto.params) {
      if (spec.name in guardado && guardado[spec.name] !== undefined) {
        base[spec.name] = guardado[spec.name] as Params[string];
      }
    }
    for (const spec of producto.params) {
      const ajustado = valorAjustado(spec, base);
      if (ajustado !== null) base[spec.name] = ajustado;
    }
    return ajustarFechas(base);
  } catch {
    return base;
  }
}

function guardarParams(productId: string, params: Params) {
  try {
    window.localStorage.setItem(
      `${STORAGE_PARAMS_PREFIX}${productId}`,
      JSON.stringify(params),
    );
  } catch {
    // localStorage deshabilitado o lleno: sigue en memoria.
  }
}

export default function App() {
  const [catalogo, setCatalogo] = useState<CatalogResponse | null>(null);
  const [producto, setProducto] = useState<Product | null>(null);
  const [params, setParams] = useState<Params>({});
  const [fechas, setFechas] = useState<DatesResponse | null>(null);

  // La cola y el historial viven aparte del detalle: la lista se refresca por
  // sondeo (y es liviana), el detalle se pide completo una sola vez y despues
  // lo mantiene vivo el stream.
  const [corridas, setCorridas] = useState<JobSummary[]>([]);
  const [detalle, setDetalle] = useState<Job | null>(null);
  const [activa, setActiva] = useState<string | null>(null);
  // Relanzar la misma receta reusa el id del job: esto fuerza la resuscripcion.
  const [reintento, setReintento] = useState(0);
  const [enviando, setEnviando] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [filtro, setFiltro] = useState("");
  const [familiaFiltro, setFamiliaFiltro] = useState<string>("todos");
  // Dos vistas en la misma app: la consola de recetas y el visor NISAR.
  const [vista, setVista] = useState<"consola" | "nisar">(() => {
    try {
      return window.localStorage.getItem(STORAGE_VISTA) === "nisar"
        ? "nisar"
        : "consola";
    } catch {
      return "consola";
    }
  });

  const satelite = typeof params.satelite === "string" ? params.satelite : "";
  const banda = typeof params.banda === "string" ? params.banda : "";

  const refrescarCorridas = useCallback(async () => {
    try {
      const lista = (await getJobs()).filter(
        (j) => !j.product_id.startsWith("nisar"),
      );
      setCorridas(lista);
    } catch {
      // El sondeo no discute: si falla, se reintenta en el proximo tic.
    }
  }, []);

  useEffect(() => {
    void refrescarCorridas();
  }, [refrescarCorridas]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_VISTA, vista);
    } catch {
      // Ignorado si localStorage no está disponible.
    }
  }, [vista]);

  useEffect(() => {
    getCatalog()
      .then((datos) => {
        setCatalogo(datos);
        if (datos.products.length > 0) {
          let inicial = datos.products[0];
          try {
            const guardadoId = window.localStorage.getItem(STORAGE_PRODUCTO);
            const encontrado = datos.products.find((p) => p.id === guardadoId);
            if (encontrado) inicial = encontrado;
          } catch {
            // Usa el primero si falla localStorage.
          }
          elegir(inicial);
        }
      })
      .catch((exc: unknown) => {
        setError(exc instanceof Error ? exc.message : "no se pudo leer el catalogo");
      });
    // Un solo fetch al montar.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Las fechas dependen del producto y, en GOES, tambien del satelite y la banda.
  useEffect(() => {
    if (!producto) return;
    let vigente = true;
    const extra = satelite || banda ? { satelite, banda } : undefined;
    getDates(producto.id, extra)
      .then((datos) => {
        if (vigente) setFechas(datos);
      })
      .catch(() => {
        if (vigente) setFechas(null);
      });
    return () => {
      vigente = false;
    };
  }, [producto, satelite, banda]);

  // Con historial y sin seleccion, se abre la corrida mas nueva.
  useEffect(() => {
    if (activa && corridas.some((corrida) => corrida.id === activa)) return;
    if (corridas.length > 0) setActiva(corridas[0].id);
  }, [corridas, activa]);

  // Mientras haya algo en cola o corriendo, la lista se refresca sola.
  const enMarcha = corridas.some((corrida) => EN_MARCHA(corrida.status));
  useEffect(() => {
    if (!enMarcha) return;
    const tic = window.setInterval(() => void refrescarCorridas(), 2500);
    return () => window.clearInterval(tic);
  }, [enMarcha, refrescarCorridas]);

  // La corrida elegida: snapshot completo una vez y despues lo mantiene el stream.
  useEffect(() => {
    if (!activa) {
      setDetalle(null);
      return;
    }
    let vigente = true;
    let llegado = false;

    getJob(activa)
      .then((job) => {
        // El stream manda: si ya llego su snapshot, este no lo pisa.
        if (vigente && !llegado) setDetalle(job);
      })
      .catch((exc: unknown) => {
        if (vigente) {
          setError(exc instanceof Error ? exc.message : "no se pudo leer la corrida");
        }
      });

    const corte = subscribeJob(activa, {
      onSnapshot: (job) => {
        llegado = true;
        if (vigente) setDetalle(job);
      },
      onLog: (linea) =>
        setDetalle((previo) =>
          previo && previo.id === activa
            ? { ...previo, logs: [...previo.logs, linea] }
            : previo,
        ),
      onProgress: (progress, stage) =>
        setDetalle((previo) =>
          previo && previo.id === activa ? { ...previo, progress, stage } : previo,
        ),
      onArtifact: (artefacto) =>
        setDetalle((previo) => {
          if (!previo || previo.id !== activa) return previo;
          if (previo.artifacts.some((arte) => arte.url === artefacto.url)) {
            return previo;
          }
          return { ...previo, artifacts: [...previo.artifacts, artefacto] };
        }),
      onFinal: () => void refrescarCorridas(),
      onFallo: (mensaje) => {
        if (vigente) setError(mensaje);
      },
    });

    return () => {
      vigente = false;
      corte();
    };
  }, [activa, reintento, refrescarCorridas]);

  // Solo se muestra el detalle de la corrida elegida: mientras llega, el panel
  // no muestra la anterior como si fuera la nueva.
  const actual = detalle && detalle.id === activa ? detalle : null;

  function elegir(siguiente: Product) {
    setProducto(siguiente);
    setParams(leerParamsGuardados(siguiente));
    setError(null);
    try {
      window.localStorage.setItem(STORAGE_PRODUCTO, siguiente.id);
    } catch {
      // Ignorado si localStorage no está disponible.
    }
  }

  function restablecerProductoActual() {
    if (!producto) return;
    const limpios = valoresIniciales(producto);
    setParams(limpios);
    try {
      window.localStorage.removeItem(`${STORAGE_PARAMS_PREFIX}${producto.id}`);
    } catch {
      // Ignorado.
    }
  }

  function elegirCorrida(id: string) {
    setActiva(id);
  }

  async function generar() {
    if (!producto) return;
    setEnviando(true);
    setError(null);
    try {
      const nuevo = await createJob(producto.id, params);
      setDetalle(nuevo);
      setActiva(nuevo.id);
      // Misma receta = mismo id de job: hay que volver a suscribirse igual.
      setReintento((numero) => numero + 1);
      void refrescarCorridas();
    } catch (exc: unknown) {
      setError(exc instanceof Error ? exc.message : "no se pudo crear el job");
    } finally {
      setEnviando(false);
    }
  }

  async function cancelar() {
    if (!actual) return;
    try {
      const actualizado = await cancelJob(actual.id);
      setDetalle(actualizado);
      void refrescarCorridas();
    } catch (exc: unknown) {
      setError(exc instanceof Error ? exc.message : "no se pudo cancelar");
    }
  }

  async function revelar() {
    if (!actual) return;
    try {
      await revealJob(actual.id);
    } catch (exc: unknown) {
      setError(exc instanceof Error ? exc.message : "no se pudo abrir la carpeta");
    }
  }

  const listo = catalogo?.repo_ready === true;
  const consulta = filtro.trim().toLowerCase();
  const familiasDisponibles = Array.from(
    new Set((catalogo?.products ?? []).map((item) => item.group)),
  );
  // El filtro busca en lo que la persona ve, en la familia elegida y en el id técnico del producto.
  const coincidencias = (catalogo?.products ?? []).filter((item) => {
    if (familiaFiltro !== "todos" && item.group !== familiaFiltro) return false;
    return (
      !consulta ||
      `${item.name} ${item.summary} ${item.group} ${item.id}`
        .toLowerCase()
        .includes(consulta)
    );
  });
  // Agrupa por nombre conservando el orden en que el catalogo los presenta.
  const grupos: { nombre: string; items: Product[] }[] = [];
  const porGrupo = new Map<string, Product[]>();
  for (const item of coincidencias) {
    const lista = porGrupo.get(item.group);
    if (lista) {
      lista.push(item);
    } else {
      const nueva = [item];
      porGrupo.set(item.group, nueva);
      grupos.push({ nombre: item.group, items: nueva });
    }
  }

  return (
    <div
      className="shell"
      data-group={vista === "nisar" ? "radar" : (producto?.group ?? "satelite")}
    >
      <header className="topbar">
        <div className="brand">
          <span className="brand__mark" aria-hidden="true">
            <svg width="15" height="15" viewBox="0 0 16 16" fill="none">
              <circle cx="8" cy="8" r="5.2" stroke="currentColor" strokeWidth="1.3" />
              <path d="M2.4 10.2h11.2" stroke="currentColor" strokeWidth="1.3" />
              <path d="M6.4 10.2 8 12l1.6-1.8" stroke="currentColor" strokeWidth="1.3" />
            </svg>
          </span>
          <span className="brand__txt">
            <h1>Climate 3D</h1>
            <span className="brand__sub">earth observation workbench</span>
          </span>
          {vista === "consola" && producto ? (
            <span className="topbar__active" data-group={producto.group}>
              <span className="topbar__active-dot" aria-hidden="true" />
              <span className="topbar__active-group">{producto.group}</span>
              <span className="topbar__active-sep">·</span>
              <span className="topbar__active-name">{producto.name}</span>
            </span>
          ) : null}
          {vista === "nisar" ? (
            <span className="topbar__active" data-group="radar">
              <span className="topbar__active-dot" aria-hidden="true" />
              <span className="topbar__active-group">radar</span>
              <span className="topbar__active-sep">·</span>
              <span className="topbar__active-name">NISAR L-Band SAR</span>
            </span>
          ) : null}
        </div>
        <nav className="vista-switch" aria-label="Vista">
          <button
            type="button"
            className={`vista-switch__btn${
              vista === "consola" ? " vista-switch__btn--on" : ""
            }`}
            aria-pressed={vista === "consola"}
            onClick={() => setVista("consola")}
          >
            Consola de datasets
          </button>
          <button
            type="button"
            className={`vista-switch__btn${
              vista === "nisar" ? " vista-switch__btn--on" : ""
            }`}
            aria-pressed={vista === "nisar"}
            onClick={() => setVista("nisar")}
          >
            Visor NISAR SAR
          </button>
        </nav>
        <div className="health">
          <span
            className={`health__item ${
              listo ? "health__item--ok" : "health__item--warn"
            }`}
          >
            <span className="health__swatch" aria-hidden="true" />
            {listo ? "pipeline listo" : "modo vista previa"}
          </span>
          <Reloj />
        </div>
      </header>

      {error ? (
        <p className="notice" role="alert">
          <strong>Aviso</strong>
          {error}
        </p>
      ) : null}

      {vista === "nisar" ? (
        <NisarView />
      ) : (
        <main className="layout">
        <section className="rail" aria-label="Productos disponibles">
          <div className="rail__head">
            <div className="rail__top">
              <h2 className="rail__title" id="productos-titulo">
                Productos
              </h2>
              <span className="rail__count" aria-live="polite">
                {catalogo
                  ? consulta
                    ? `${String(coincidencias.length).padStart(2, "0")} / ${catalogo.products.length}`
                    : String(catalogo.products.length).padStart(2, "0")
                  : "—"}
              </span>
            </div>
            <search className="rail__search">
              <svg
                width="13"
                height="13"
                viewBox="0 0 16 16"
                fill="none"
                aria-hidden="true"
              >
                <circle cx="7" cy="7" r="4.4" stroke="currentColor" strokeWidth="1.3" />
                <path d="m10.4 10.4 3 3" stroke="currentColor" strokeWidth="1.3" />
              </svg>
              <input
                type="search"
                value={filtro}
                placeholder="Filtrar datasets (GOES, ECMWF, PACE…)"
                aria-label="Filtrar productos por nombre, grupo o resumen"
                autoComplete="off"
                autoCorrect="off"
                autoCapitalize="none"
                spellCheck={false}
                onChange={(evento) => setFiltro(evento.target.value)}
              />
              {filtro ? (
                <button
                  type="button"
                  className="rail__clear"
                  aria-label="Limpiar filtro"
                  onClick={() => setFiltro("")}
                >
                  <svg width="11" height="11" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                    <path d="m4 4 8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" />
                  </svg>
                </button>
              ) : null}
            </search>
            {familiasDisponibles.length > 1 ? (
              <div className="rail__families" role="group" aria-label="Filtrar por familia de sensor">
                <button
                  type="button"
                  className={`rail__family-pill${
                    familiaFiltro === "todos" ? " rail__family-pill--on" : ""
                  }`}
                  aria-pressed={familiaFiltro === "todos"}
                  onClick={() => setFamiliaFiltro("todos")}
                >
                  Todos
                </button>
                {familiasDisponibles.map((fam) => (
                  <button
                    key={fam}
                    type="button"
                    data-group={fam}
                    className={`rail__family-pill${
                      familiaFiltro === fam ? " rail__family-pill--on" : ""
                    }`}
                    aria-pressed={familiaFiltro === fam}
                    onClick={() =>
                      setFamiliaFiltro((actualFam) =>
                        actualFam === fam ? "todos" : fam,
                      )
                    }
                  >
                    <span className="rail__family-dot" aria-hidden="true" />
                    {fam}
                  </button>
                ))}
              </div>
            ) : null}
          </div>
          <ul className="catalog" aria-labelledby="productos-titulo">
            {grupos.map((grupo) => (
              <li
                key={grupo.nombre}
                className="catalog__grupo"
                data-group={grupo.nombre}
              >
                <p className="catalog__grupo-nombre" id={`grupo-${grupo.nombre}`}>
                  <span className="catalog__grupo-dot" aria-hidden="true" />
                  {grupo.nombre}
                  <span className="catalog__grupo-count">{grupo.items.length}</span>
                </p>
                <ul className="catalog__lista" aria-labelledby={`grupo-${grupo.nombre}`}>
                  {grupo.items.map((item) => {
                    const activo = producto?.id === item.id;
                    return (
                      <li key={item.id}>
                        <button
                          type="button"
                          className="catalog__item"
                          data-group={item.group}
                          aria-current={activo ? "true" : undefined}
                          onClick={() => elegir(item)}
                        >
                          {item.preview ? (
                            <img
                              className="catalog__thumb"
                              src={item.preview}
                              alt=""
                              loading="lazy"
                            />
                          ) : (
                            <span className="catalog__thumb" aria-hidden="true" />
                          )}
                          <span className="catalog__body">
                            <span className="catalog__name">{item.name}</span>
                            <span className="catalog__desc">{item.summary}</span>
                            <span className="catalog__meta">
                              <span className="catalog__tag">{item.group}</span>
                              <span className="catalog__params">
                                {item.params.length} params
                              </span>
                            </span>
                          </span>
                          <span className="catalog__mark" aria-hidden="true" />
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </li>
            ))}
          </ul>
          {consulta && coincidencias.length === 0 && catalogo ? (
            <p className="rail__empty">
              Sin coincidencias para «{filtro.trim()}».
            </p>
          ) : null}
          {catalogo === null && !error ? (
            <p className="rail__empty">Leyendo el catalogo…</p>
          ) : null}
        </section>

        <section className="work" aria-label="Receta del producto">
          {producto ? (
            <RecipeForm
              product={producto}
              params={params}
              dates={fechas}
              busy={enviando}
              error={null}
              onChange={(nombre, valor) =>
                setParams((previo) => {
                  const siguiente = { ...previo, [nombre]: valor };
                  // Coherencia entre interruptores mutuamente excluyentes:
                  // - Activar `snapshot` apaga `ultimos` y `animar`.
                  // - Apagar `snapshot` apaga `ultimo` (que solo aplica en snapshot).
                  // - Activar `ultimos` apaga `snapshot` y `ultimo`.
                  if (nombre === "snapshot") {
                    if (valor === true) {
                      if ("ultimos" in siguiente) siguiente.ultimos = false;
                      if ("animar" in siguiente) siguiente.animar = false;
                    } else if ("ultimo" in siguiente) {
                      siguiente.ultimo = false;
                    }
                  } else if (nombre === "ultimos" && valor === true) {
                    if ("snapshot" in siguiente) siguiente.snapshot = false;
                    if ("ultimo" in siguiente) siguiente.ultimo = false;
                  } else if (nombre === "ficha" && valor === true) {
                    // La ficha ya dibuja el contorno: el toggle sobra.
                    if ("borde" in siguiente) siguiente.borde = false;
                  } else if (nombre === "borde" && valor === true) {
                    // El contorno limpio y la ficha son excluyentes.
                    if ("ficha" in siguiente) siguiente.ficha = false;
                  }
                  // Cambiar la banda puede dejar la paleta elegida fuera de la
                  // lista: cae en la primera que siga disponible.
                  for (const spec of producto.params) {
                    const ajustado = valorAjustado(spec, siguiente);
                    if (ajustado !== null) siguiente[spec.name] = ajustado;
                  }
                  // Y si el satélite nuevo no cubre la fecha elegida, se corre sola.
                  const final = ajustarFechas(siguiente);
                  guardarParams(producto.id, final);
                  return final;
                })
              }
              onReset={restablecerProductoActual}
              onSubmit={generar}
            />
          ) : (
            <p className="rail__empty">Elegi un producto para empezar.</p>
          )}
        </section>

        <JobPanel
          job={actual}
          corridas={corridas}
          onSelect={elegirCorrida}
          onCancel={cancelar}
          onReveal={revelar}
        />
        </main>
      )}
    </div>
  );
}
