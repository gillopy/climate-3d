import { useState } from "react";

import {
  consultaDeParcela,
  getCuentaOficial,
  getExpedienteOficial,
} from "../catastro";
import type {
  CuentaOficial,
  ExpedienteOficial,
  MovimientoOficial,
  ParcelaProps,
} from "../catastro";

/**
 * Titular y expedientes del SNC para una parcela.
 *
 * El fetch va en el click: una lista de inmuebles afectados puede traer cientos
 * de filas y el SNC no tiene endpoint masivo. Se comparte entre el panel de
 * catastro y el cruce de pérdida de un trabajo.
 */
export function OficialParcela({ props }: { props: ParcelaProps }) {
  const consulta = consultaDeParcela(props);
  const [abierto, setAbierto] = useState(false);
  const [datos, setDatos] = useState<CuentaOficial | null>(null);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!consulta) return null;

  const alternar = () => {
    const siguiente = !abierto;
    setAbierto(siguiente);
    if (!siguiente || datos || cargando) return;
    setCargando(true);
    setError(null);
    void getCuentaOficial(consulta)
      .then(setDatos)
      .catch((exc: unknown) => {
        setError(
          exc instanceof Error ? exc.message : "No se pudo consultar el SNC.",
        );
      })
      .finally(() => setCargando(false));
  };

  return (
    <div className="catastro__oficial">
      <button
        type="button"
        className="catastro__oficial-btn"
        aria-expanded={abierto}
        onClick={alternar}
      >
        {cargando
          ? "Consultando el SNC…"
          : abierto
            ? "Ocultar datos oficiales"
            : "Titular y expedientes"}
      </button>
      {abierto ? (
        cargando ? (
          <p className="catastro__nota">Consultando el SNC…</p>
        ) : error ? (
          <p className="capas-amb__error">{error}</p>
        ) : datos ? (
          <OficialCuenta datos={datos} />
        ) : null
      ) : null}
    </div>
  );
}

function OficialCuenta({ datos }: { datos: CuentaOficial }) {
  return (
    <div className="catastro__oficial-datos">
      {!datos.disponible ? (
        <p className="capas-amb__error">
          {datos.error ?? "El SNC no respondió."}
        </p>
      ) : null}

      {datos.titulares.length ? (
        <dl className="catastro__titulares">
          {datos.titulares.map((titular, indice) => (
            <div key={`${titular.nombre}-${indice}`}>
              <dt>Titular</dt>
              <dd>
                {[titular.nombre, titular.documento ? `doc. ${titular.documento}` : ""]
                  .filter(Boolean)
                  .join(" · ")}
              </dd>
            </div>
          ))}
        </dl>
      ) : datos.aviso ? (
        <p className="catastro__nota">{datos.aviso}</p>
      ) : null}

      {datos.expedientes.length ? (
        <>
          <p className="catastro__nota">
            Expedientes ({datos.expedientes.length})
          </p>
          {datos.expedientes.map((expediente) => (
            <OficialExpediente
              key={`${expediente.numero}-${expediente.anho}`}
              expediente={expediente}
            />
          ))}
        </>
      ) : null}

      <p className="catastro__nota">Fuente: {datos.fuente}</p>
    </div>
  );
}

function OficialExpediente({ expediente }: { expediente: ExpedienteOficial }) {
  const [detalle, setDetalle] = useState<{
    movimientos: MovimientoOficial[];
  } | null>(null);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const cargar = () => {
    if (detalle || cargando) return;
    setCargando(true);
    setError(null);
    void getExpedienteOficial(expediente.numero, expediente.anho)
      .then((datos) => {
        if (datos.disponible) setDetalle({ movimientos: datos.movimientos });
        else setError(datos.error ?? "No se pudo leer el expediente.");
      })
      .catch(() => setError("No se pudo leer el expediente."))
      .finally(() => setCargando(false));
  };

  return (
    <details
      className="catastro__expediente"
      onToggle={(evento) => {
        if ((evento.target as HTMLDetailsElement).open) cargar();
      }}
    >
      <summary>
        {expediente.clase || "Expediente"} · {expediente.numero}/{expediente.anho}
      </summary>
      <p className="catastro__nota">
        {[
          expediente.certificado ? `cert. ${expediente.certificado}` : "",
          expediente.fecha_ingreso ? `ingreso ${expediente.fecha_ingreso}` : "",
          expediente.fecha_egreso ? `egreso ${expediente.fecha_egreso}` : "",
          expediente.situacion ? `situación ${expediente.situacion}` : "",
        ]
          .filter(Boolean)
          .join(" · ") || "Sin datos adicionales"}
      </p>
      {cargando ? <p className="catastro__nota">Cargando movimientos…</p> : null}
      {error ? <p className="capas-amb__error">{error}</p> : null}
      {detalle ? (
        detalle.movimientos.length ? (
          detalle.movimientos.map((movimiento, indice) => (
            <p
              key={`${movimiento.fecha}-${movimiento.hora}-${indice}`}
              className="catastro__movimiento"
            >
              {[
                [movimiento.fecha, movimiento.hora].filter(Boolean).join(" "),
                movimiento.dependencia,
                movimiento.actividad,
                movimiento.observacion,
                movimiento.requerimiento
                  ? `requiere: ${movimiento.requerimiento}`
                  : "",
              ]
                .filter(Boolean)
                .join(" · ")}
            </p>
          ))
        ) : (
          <p className="catastro__nota">Sin movimientos publicados.</p>
        )
      ) : null}
    </details>
  );
}
