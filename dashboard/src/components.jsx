import React, { useEffect, useRef, useState } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import { api } from "./api.js";
import { number, alignObserved } from "./data.mjs";

const paths = {
  cloud: "M7 18h11a4 4 0 0 0 .4-8A6 6 0 0 0 7 7a5.5 5.5 0 0 0 0 11Z",
  integrations: "M7 18h11a4 4 0 0 0 .4-8A6 6 0 0 0 7 7a5.5 5.5 0 0 0 0 11Z",
  overview: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  infrastructure:
    "M8 3h8v6H8zM3 16h7v5H3zM14 16h7v5h-7zM12 9v4M6 13h12M6 13v3M18 13v3",
  scaling: "M4 19V5M4 19h16M7 15l4-5 4 2 5-8M16 4h4v4",
  routing: "M3 12h6M9 12l5-7h6M9 12l5 7h6M17 2l3 3-3 3M17 16l3 3-3 3",
  incidents: "M12 3 3 7v5c0 5 9 9 9 9s9-4 9-9V7l-9-4ZM12 8v5M12 16v1",
  testing: "M9 3h6M10 3v6L4 19c-.5 1 .3 2 1 2h14c.7 0 1.5-1 1-2L14 9V3M8 14h8",
  evaluation: "M4 20V4M4 20h16M8 16v-5M12 16V7M16 16v-9",
  refresh:
    "M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-2l2 2M4 17l2 2a7 7 0 0 0 12-2",
  arrow: "m9 5 7 7-7 7",
  close: "m6 6 12 12M6 18 18 6",
  check: "m5 12 4 4L19 6",
  logout: "M9 4H4v16h5M13 8l4 4-4 4M8 12h13",
  activity: "M2 12h5l3-8 4 16 3-8h5",
};
export function Icon({ name, size = 18 }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name] || paths.activity} />
    </svg>
  );
}
export function Badge({ tone = "neutral", children }) {
  return (
    <span className={`badge ${tone}`}>
      <i />
      {children}
    </span>
  );
}
export function Panel({ title, subtitle, action, children, className = "" }) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-head">
        <div>
          <h2>{title}</h2>
          {subtitle && <p>{subtitle}</p>}
        </div>
        {action}
      </div>
      {children}
    </section>
  );
}
export function Empty({ title = "No observations yet", children }) {
  return (
    <div className="empty">
      <span className="empty-icon">
        <Icon name="activity" size={24} />
      </span>
      <h3>{title}</h3>
      <p>
        {children || "Recorded observations will appear here when available."}
      </p>
    </div>
  );
}
export function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  );
}
export function Stat({ label, value, detail, tone }) {
  return (
    <div className={`stat ${tone || ""}`}>
      <div className="stat-label">{label}</div>
      <strong>{value}</strong>
      <small>{detail}</small>
    </div>
  );
}
export function Confirm({ value, onCancel, onConfirm, busy, offline }) {
  if (!value) return null;
  return (
    <div className="modal-backdrop">
      <section
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="confirm-title"
      >
        <div className="modal-icon">
          <Icon name="incidents" size={25} />
        </div>
        <h2 id="confirm-title">{value.title}</h2>
        <p>{value.description}</p>
        <div className="notice">
          {offline && !busy
            ? "The connection is unavailable. Cancel or wait for a fresh observation."
            : "This changes the running local CloudOps infrastructure. Operations remain limited to project resources."}
        </div>
        <div className="modal-actions">
          <button
            className="button secondary"
            disabled={busy}
            onClick={onCancel}
          >
            Cancel
          </button>
          <button
            className={`button ${value.danger ? "danger" : ""}`}
            disabled={busy || offline}
            onClick={onConfirm}
          >
            {busy ? "Applying…" : "Confirm change"}
          </button>
        </div>
      </section>
    </div>
  );
}
export function useRemote(path, interval = 10000, dependency = 0) {
  const [result, setResult] = useState({
    loading: true,
    data: null,
    error: null,
  });
  useEffect(() => {
    if (!path) return;
    setResult({ loading: true, data: null, error: null });
    let active = true;
    const controller = new AbortController();
    const load = async () => {
      try {
        const value = await api(path, { signal: controller.signal });
        if (active)
          setResult({
            loading: false,
            data: value.data,
            error: null,
            available: value.available,
            reason: value.reason,
            observed_at: value.observed_at,
          });
      } catch (e) {
        if (active && e.name !== "AbortError")
          setResult((old) => ({ ...old, loading: false, error: e.message }));
      }
    };
    load();
    const timer = setInterval(load, interval);
    return () => {
      active = false;
      controller.abort();
      clearInterval(timer);
    };
  }, [path, interval, dependency]);
  return result;
}
export function Chart({
  metric,
  title,
  unit = "",
  color = "#527cc0",
  height = 182,
  comparison = false,
  factor = 1,
}) {
  const remote = useRemote(
    `/metrics/history?metric=${metric}&minutes=15`,
    15000,
  );
  const secondary = useRemote(
    comparison ? "/metrics/history?metric=replicas&minutes=15" : null,
    15000,
  );
  const host = useRef(null);
  const plot = useRef(null);
  const values = (remote.data?.series?.[0]?.values || []).map(([t, v]) => [
    t,
    v === null ? null : v * factor,
  ]);
  const other = secondary.data?.series?.[0]?.values || [];
  useEffect(() => {
    if (!host.current || !values.length) return;
    const data = comparison
      ? alignObserved(values, other)
      : [values.map((v) => v[0]), values.map((v) => v[1])];
    const instance = new uPlot(
      {
        width: host.current.clientWidth,
        height,
        legend: { show: comparison },
        cursor: { drag: { x: false, y: false } },
        padding: [12, 12, 0, 0],
        scales: {
          x: { time: true },
          y: { auto: true },
          replicas: { auto: true },
        },
        series: [
          {},
          {
            label: title,
            stroke: color,
            width: 1.8,
            fill: comparison ? undefined : color + "0d",
            points: { show: false },
            spanGaps: false,
            value: (_, v) =>
              v == null ? "Unavailable" : number(v, 3) + " " + unit,
          },
          ...(comparison
            ? [
                {
                  label: "Ready replicas · observed",
                  scale: "replicas",
                  stroke: "#7a8a9e",
                  width: 1.6,
                  points: { show: false },
                  spanGaps: false,
                  paths: uPlot.paths.stepped({ align: 1 }),
                },
              ]
            : []),
        ],
        axes: [
          {
            stroke: "#8290a3",
            grid: { show: false },
            font: "11px Segoe UI",
            ticks: { show: false },
            gap: 10,
          },
          {
            stroke: "#8290a3",
            grid: { stroke: "#edf0f5", width: 1 },
            font: "11px Segoe UI",
            ticks: { show: false },
            size: 50,
            values: (_, ticks) => ticks.map((v) => number(v, 2)),
          },
          ...(comparison
            ? [
                {
                  scale: "replicas",
                  side: 1,
                  stroke: "#8290a3",
                  grid: { show: false },
                  ticks: { show: false },
                  size: 34,
                  values: (_, ticks) => ticks.map((v) => number(v, 0)),
                },
              ]
            : []),
        ],
      },
      data,
      host.current,
    );
    plot.current = instance;
    let resizeFrame;
    let lastWidth = Math.floor(host.current.clientWidth);
    const resize = new ResizeObserver(() => {
      const width = Math.floor(host.current?.clientWidth || 0);
      if (!width || width === lastWidth) return;
      lastWidth = width;
      cancelAnimationFrame(resizeFrame);
      resizeFrame = requestAnimationFrame(() =>
        instance.setSize({ width, height }),
      );
    });
    resize.observe(host.current);
    return () => {
      resize.disconnect();
      cancelAnimationFrame(resizeFrame);
      instance.destroy();
      plot.current = null;
    };
  }, [
    remote.data,
    secondary.data,
    comparison,
    height,
    title,
    unit,
    color,
    factor,
  ]);
  return (
    <div className="chart-block">
      <div className="chart-label">
        <span>{title}</span>
        <small>{unit}</small>
      </div>
      {remote.loading ? (
        <div className="chart-loading">Collecting chart observations…</div>
      ) : remote.error ? (
        <div className="chart-error" role="alert">
          {remote.error}
        </div>
      ) : !values.some((v) => v[1] !== null) ? (
        <div className="chart-loading">
          No finite observations in this window
        </div>
      ) : (
        <div
          ref={host}
          className="chart"
          role="img"
          aria-label={`${title}: ${values.length} actual observations over 15 minutes`}
        />
      )}
    </div>
  );
}
