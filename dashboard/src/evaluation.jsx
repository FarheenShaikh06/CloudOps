import React, { useEffect, useMemo, useRef, useState } from "react";
import "./evaluation.css";
import { api } from "./api.js";
import { benchmarkEvents, finite, date, memory, number, words } from "./data.mjs";
import {
  Badge,
  Chart,
  Empty,
  Icon,
  Panel,
  Stat,
  useRemote,
} from "./components.jsx";

const METRICS = [
  ["average_latency_ms", "Mean latency", "latency"],
  ["median_latency_ms", "Median latency", "latency"],
  ["p95_latency_ms", "p95 latency", "latency"],
  ["p99_latency_ms", "p99 latency", "latency"],
  ["throughput_rps", "Throughput", "rate"],
  ["request_failure_rate", "Failure rate", "percent"],
  ["successful_requests", "Successful requests", "count"],
  ["failed_requests", "Failed requests", "count"],
  ["availability_probe_success_fraction", "Availability probe success", "percent"],
  ["readiness_sample_fraction", "Samples at desired readiness", "percent"],
  ["average_cpu_cores", "Average CPU", "cpu"],
  ["average_memory_bytes", "Average memory", "memory"],
  ["average_replicas", "Average desired replicas", "replicas"],
  ["maximum_replicas", "Maximum desired replicas", "replicas"],
  ["total_replica_seconds", "Desired replica-seconds", "replica-seconds"],
  ["first_scale_up_from_workload_start_seconds", "First scale-up from workload start", "seconds"],
  ["scale_down_to_two_after_quiet_seconds", "Return to two replicas after quiet", "seconds"],
  ["failure_detection_seconds", "Failure detection", "seconds"],
  ["recovery_seconds", "Recovery duration", "seconds"],
  ["successful_recovery_actions", "Verified recovery actions", "count"],
  ["unsuccessful_recovery_actions", "Failed recovery actions", "count"],
];

const COMPARISON_METRICS = [
  "median_latency_ms",
  "p95_latency_ms",
  "throughput_rps",
  "request_failure_rate",
  "average_replicas",
  "recovery_seconds",
];

const metricNames = Object.fromEntries(METRICS.map(([key, label]) => [key, label]));

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function metricValue(value, kind) {
  if (!finite(value)) return "Unavailable";
  if (kind === "latency") return `${number(value, 1)} ms`;
  if (kind === "rate") return `${number(value, 2)} req/s`;
  if (kind === "percent") return `${number(Number(value) * 100, 2)}%`;
  if (kind === "count") return number(value, 0);
  if (kind === "cpu") return `${number(value, 3)} cores`;
  if (kind === "memory") return memory(value);
  if (kind === "replicas") return `${number(value, 2)} pods`;
  if (kind === "replica-seconds") return `${number(value, 2)} pod-s`;
  return `${number(value, 2)} s`;
}

function metricUnavailable(value, report) {
  if (finite(value)) return null;
  if (report?.status && report.status !== "completed") {
    return `Not available for ${words(report.status).toLowerCase()} run`;
  }
  return "No finite observation was recorded";
}

export function MetricValue({ metric, value, report, compact = false }) {
  const definition = METRICS.find(([key]) => key === metric);
  const kind = definition?.[2] || "number";
  const missing = metricUnavailable(value, report);
  const censoredAt = report?.fault?.automatic_recovery_censored_at_seconds;
  if (metric === "recovery_seconds" && missing && finite(censoredAt)) {
    return (
      <span className="evaluation-value is-missing" title="Automatic recovery was unobserved before operator cleanup.">
        Right-censored at {number(censoredAt, 2)} s
      </span>
    );
  }
  return (
    <span
      className={`evaluation-value ${missing ? "is-missing" : ""} ${compact ? "compact" : ""}`}
      title={missing || undefined}
    >
      {metricValue(value, kind)}
    </span>
  );
}

function statusTone(status) {
  if (status === "completed") return "success";
  if (["failed", "interrupted"].includes(status)) return "danger";
  if (["running", "available"].includes(status)) return "blue";
  if (["censored", "not_completed", "partial"].includes(status)) return "warning";
  return "neutral";
}

function RunStatus({ status }) {
  return <Badge tone={statusTone(status)}>{words(status || "unknown")}</Badge>;
}

function SummaryMetric({ metric, report }) {
  return (
    <div className="evaluation-metric" key={metric}>
      <span>{metricNames[metric] || words(metric)}</span>
      <strong>
        <MetricValue metric={metric} value={report?.metrics?.[metric]} report={report} />
      </strong>
    </div>
  );
}

function GroupMetric({ metric, group }) {
  const item = group?.metrics?.[metric];
  const definition = METRICS.find(([key]) => key === metric);
  return (
    <div className="evaluation-group-metric" title={item?.n ? `n=${item.n}` : "No finite run values"}>
      <MetricValue metric={metric} value={item?.mean} report={{ status: item?.n ? "completed" : "not_completed" }} compact />
      {item?.n ? <small>n={item.n} · SD {metricValue(item.sd, definition?.[2] || "number")}</small> : <small>n=0 finite values</small>}
    </div>
  );
}

function artifactUrl(base, id, name) {
  const root = String(base || "/api/v1/benchmarks").replace(/\/$/, "");
  return `${root}/${encodeURIComponent(id)}/artifacts/${encodeURIComponent(name)}`;
}

function ArtifactList({ report, base }) {
  const artifacts = asArray(report?.artifact_manifest);
  if (!artifacts.length) {
    return <p className="evaluation-unavailable">No artifact manifest was recorded for this run.</p>;
  }
  return (
    <div className="evaluation-artifacts">
      {artifacts.map((artifact) => (
        <a
          className="evaluation-artifact"
          href={artifactUrl(base, report.id, artifact.name)}
          key={artifact.name}
          target="_blank"
          rel="noreferrer"
        >
          <span>
            <Icon name="arrow" size={13} />
            <strong>{artifact.name}</strong>
          </span>
          <small>
            {finite(artifact.size) ? `${number(artifact.size / 1024, 1)} KiB` : "Size unavailable"}
            {artifact.sha256 ? ` · ${String(artifact.sha256).slice(0, 12)}…` : ""}
          </small>
        </a>
      ))}
    </div>
  );
}

function segments(points) {
  const output = [];
  let current = [];
  points.forEach((point) => {
    if (!point) {
      if (current.length) output.push(current);
      current = [];
    } else {
      current.push(point);
    }
  });
  if (current.length) output.push(current);
  return output;
}

export function BenchmarkPlot({ rows, series, title, unit = "", height = 190 }) {
  const values = asArray(rows)
    .map((row) => {
      const x = row?.elapsed_seconds;
      const y = row?.[series.key];
      return finite(x) && finite(y) ? { x:Number(x), y:Number(y) } : null;
    });
  const finiteValues = values.filter(Boolean).map((point) => point.y);
  if (!finiteValues.length) {
    return (
      <div className="evaluation-plot is-empty">
        <div className="evaluation-plot-heading"><strong>{title}</strong><small>{unit}</small></div>
        <span>Unavailable: no finite observations in the saved timeline.</span>
      </div>
    );
  }
  // Use the same time axis even when a series lacks its first or last reading.
  const xValues = asArray(rows).map((row) => row?.elapsed_seconds).filter(finite).map(Number);
  const xMin = Math.min(...xValues);
  const xMax = Math.max(...xValues);
  const yMin = Math.min(...finiteValues);
  const yMax = Math.max(...finiteValues);
  const span = yMax - yMin || Math.max(Math.abs(yMax) * 0.2, 1);
  const low = Math.max(0, yMin - span * 0.12);
  const high = yMax + span * 0.12 || 1;
  const width = 560;
  const padding = { top: 20, right: 14, bottom: 24, left: 45 };
  const plotWidth = width - padding.left - padding.right;
  const plotHeight = height - padding.top - padding.bottom;
  const point = (row) => ({
    x: padding.left + (xMax === xMin ? 0.5 : (row.x - xMin) / (xMax - xMin)) * plotWidth,
    y: padding.top + (1 - (row.y - low) / (high - low || 1)) * plotHeight,
  });
  const plotted = values.map((value) => (value ? point(value) : null));
  const line = segments(plotted)
    .map((segment) => segment.map(({ x, y }) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" "))
    .filter(Boolean);
  const ticks = [0, 0.5, 1].map((fraction) => ({
    y: padding.top + fraction * plotHeight,
    value: high - fraction * (high - low),
  }));
  const first = `${number(xMin, 0)} s`;
  const last = `${number(xMax, 0)} s`;
  return (
    <div className="evaluation-plot">
      <div className="evaluation-plot-heading"><strong>{title}</strong><small>{unit || "Observed values"}</small></div>
      <svg className="evaluation-svg" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`${title} over the saved benchmark timeline`}>
        {ticks.map((tick) => (
          <g key={tick.y}>
            <line x1={padding.left} x2={width - padding.right} y1={tick.y} y2={tick.y} className="evaluation-gridline" />
            <text x={padding.left - 8} y={tick.y + 3} textAnchor="end" className="evaluation-axis-label">{number(tick.value, 2)}</text>
          </g>
        ))}
        {line.map((points, index) => <polyline key={index} points={points} className="evaluation-line" stroke={series.color} />)}
        {plotted.filter(Boolean).map((value, index) => (
          <circle key={index} cx={value.x} cy={value.y} r="2.4" fill={series.color} className="evaluation-point" />
        ))}
        {xMin === xMax ? (
          <text x={padding.left + plotWidth / 2} y={height - 6} textAnchor="middle" className="evaluation-axis-label">{first}</text>
        ) : (
          <>
            <text x={padding.left} y={height - 6} className="evaluation-axis-label">{first}</text>
            <text x={width - padding.right} y={height - 6} textAnchor="end" className="evaluation-axis-label">{last}</text>
          </>
        )}
      </svg>
      <div className="evaluation-plot-footnote">Elapsed seconds from workload start, including warm-up where recorded.</div>
    </div>
  );
}

function EventRows({ events }) {
  const [expanded, setExpanded] = useState(false);
  const rows = useMemo(() => benchmarkEvents(events), [events]);
  if (!rows.length) return <p className="evaluation-unavailable">No incident, action, decision, or event rows were captured.</p>;
  return (
    <div className="evaluation-events">
      {(expanded ? rows : rows.slice(0, 80)).map(({ kind, index, event, timestamp }) => {
        const label = event?.kind || event?.action || event?.data?.type || kind;
        const status = event?.outcome || event?.status;
        const actor = event?.data?.recovery_actor || event?.actor;
        return (
          <div className="evaluation-event" key={`${kind}-${event?.id || index}`}>
            <span className="evaluation-event-dot" />
            <div>
              <strong>{words(label)}</strong>
              <small>{date(timestamp)}{status ? ` · ${words(status)}` : ""}{actor ? ` · ${words(actor)}` : ""}</small>
            </div>
            <code>{event?.id ?? "Observed"}</code>
          </div>
        );
      })}
      {rows.length > 80 && (
        <button className="text-link" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show first 80 events" : `Show all ${rows.length} saved events`}
        </button>
      )}
    </div>
  );
}

function JSONDetails({ title, value }) {
  if (value == null) return null;
  return (
    <details className="evaluation-json">
      <summary>{title}</summary>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </details>
  );
}

function Distribution({ report }) {
  const distribution = report?.per_pod_distribution;
  if (!distribution || typeof distribution !== "object" || !Object.keys(distribution).length) {
    return <p className="evaluation-unavailable">Per-pod distribution was not recorded for this run.</p>;
  }
  const rows = Object.entries(distribution).sort((a, b) => Number(b[1]) - Number(a[1]));
  return (
    <div className="table-scroll">
      <table className="evaluation-table">
        <thead><tr><th>Backend pod</th><th>Requests</th><th>Share</th></tr></thead>
        <tbody>
          {rows.map(([pod, count]) => (
            <tr key={pod}>
              <td className="mono">{pod}</td>
              <td>{finite(count) ? number(count, 0) : "Unavailable"}</td>
              <td>{finite(count) && finite(report?.metrics?.requests) && Number(report.metrics.requests) > 0 ? `${number((Number(count) / Number(report.metrics.requests)) * 100, 1)}%` : "Unavailable"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Coverage({ report }) {
  const coverage = report?.coverage;
  if (!coverage || typeof coverage !== "object") return <p className="evaluation-unavailable">Resource coverage was not recorded.</p>;
  const rows = Object.entries(coverage);
  return (
    <div className="evaluation-coverage">
      {rows.map(([key, value]) => (
        <div key={key}>
          <span>{words(key)}</span>
          <strong>{finite(value?.coverage_fraction) ? `${number(Number(value.coverage_fraction) * 100, 1)}%` : "Unavailable"}</strong>
          <small>{finite(value?.coverage_seconds) ? `${number(value.coverage_seconds, 1)} s observed` : "Coverage unavailable"}</small>
        </div>
      ))}
    </div>
  );
}

function focusDetail(section) {
  section.current?.focus({ preventScroll: true });
  section.current?.scrollIntoView({ block: "start" });
}

function DetailPanel({ id, base, onClose, section }) {
  const [attempt, setAttempt] = useState(0);
  const { data: report, loading, error } = useBenchmarkDetail(id, attempt);
  useEffect(() => focusDetail(section), [id, section]);
  const rows = asArray(report?.timeseries);
  const conditions = report?.conditions || {};
  const close = (
    <button className="icon-button" aria-label="Close benchmark detail" onClick={onClose}>
      <Icon name="close" />
    </button>
  );
  return (
    <section ref={section} tabIndex={-1} className="evaluation-detail" aria-label="Benchmark run detail" aria-busy={loading}>
      {!report ? (
        <Panel title="Benchmark run detail" subtitle={id} action={close}>
          {loading ? (
            <Empty title="Loading saved run detail">Reading the persisted report and artifact manifest.</Empty>
          ) : (
            <div className="inline-error" role="alert">
              {error || "Selected run detail is unavailable."}{" "}
              <button className="text-link" onClick={() => setAttempt((value) => value + 1)}>Retry detail</button>
            </div>
          )}
        </Panel>
      ) : (
        <Panel
        title={`${words(report.scenario)} · ${words(report.configuration)}`}
        subtitle={`${report.id || "Unnamed run"} · repetition ${report.repetition ?? "Unavailable"}`}
        action={close}
      >
        <div className="evaluation-detail-head">
          <div><RunStatus status={report.status} /><small>Started {date(report.started_at)} · ended {date(report.ended_at)}</small></div>
          <div className="evaluation-detail-flags">
            <span>Healing {conditions.healing_enabled == null ? "unrecorded" : conditions.healing_enabled ? "enabled" : "disabled"}</span>
            <span>Local cloud {conditions.local_cloud_enabled == null ? "unrecorded" : conditions.local_cloud_enabled ? "enabled" : "disabled"}</span>
          </div>
        </div>
        {typeof report.error === "string" && report.error && <p className="inline-error">{report.error}</p>}
        <div className="evaluation-metric-grid detail-metrics">
          {COMPARISON_METRICS.map((metric) => <SummaryMetric metric={metric} report={report} key={metric} />)}
        </div>
        {rows.length ? (
          <div className="evaluation-plots">
            <BenchmarkPlot rows={rows} series={{ key: "desired_replicas", color: "#527cc0" }} title="Desired replicas" unit="pods" />
            <BenchmarkPlot rows={rows} series={{ key: "ready_replicas", color: "#4b8a73" }} title="Ready replicas" unit="pods" />
            <BenchmarkPlot rows={rows} series={{ key: "rps", color: "#a27d39" }} title="Observed incoming rate" unit="requests / second" />
            <BenchmarkPlot rows={rows} series={{ key: "application_cpu_cores", color: "#a85664" }} title="Application CPU" unit="cores" />
          </div>
        ) : <Empty title="No timeline observations saved">This run has no time-series rows to plot.</Empty>}
        <div className="evaluation-detail-columns">
          <div>
            <h3>Measured metrics</h3>
            <div className="evaluation-metric-list">
              {METRICS.map(([metric]) => <SummaryMetric metric={metric} report={report} key={metric} />)}
            </div>
          </div>
          <div>
            <h3>Resource coverage</h3>
            <Coverage report={report} />
            <h3 className="evaluation-subheading">Per-pod request distribution</h3>
            <Distribution report={report} />
          </div>
        </div>
        <div className="evaluation-detail-columns">
          <div>
            <h3>Conditions</h3>
            <dl className="evaluation-definition-list">
              <dt>Source revision</dt><dd className="mono">{conditions.source_revision || "Unavailable"}</dd>
              <dt>Workload path</dt><dd className="mono break">{conditions.load?.path || "Unavailable"}</dd>
              <dt>Stage schedule</dt><dd>{asArray(conditions.load?.stages).map((stage) => `${stage.name} ${stage.seconds}s / ${stage.users} users`).join(" · ") || "Unavailable"}</dd>
              <dt>Planned measurement</dt><dd>{finite(report.duration_seconds) ? `${number(report.duration_seconds, 1)} s` : "Unavailable"}</dd>
            </dl>
            <JSONDetails title="Full conditions" value={conditions} />
            <JSONDetails title="Runner validation" value={report.validation} />
          </div>
          <div>
            <h3>Artifacts</h3>
            <ArtifactList report={report} base={base} />
            <h3 className="evaluation-subheading">Limitations recorded by runner</h3>
            {asArray(report.limitations).length ? <ul className="evaluation-list">{report.limitations.map((item, index) => <li key={index}>{item}</li>)}</ul> : <p className="evaluation-unavailable">No limitations were recorded.</p>}
          </div>
        </div>
        <Panel title="Incident and action timeline" subtitle="Recorded times in PKT · includes decisions and engine events">
          <EventRows events={report.events} />
        </Panel>
        </Panel>
      )}
    </section>
  );
}

function useBenchmarkDetail(id, revision) {
  const [result, setResult] = useState({ loading: true, data: null, error: null });
  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    setResult({ loading: true, data: null, error: null });
    api(`/benchmarks/${encodeURIComponent(id)}`, { signal: controller.signal })
      .then((value) => {
        if (value.data?.id !== id) throw new Error("The saved report did not match the selected run.");
        if (active) setResult({ loading: false, data: value.data, error: null });
      })
      .catch((error) => {
        if (active && error.name !== "AbortError") setResult({ loading: false, data: null, error: error.message });
      });
    return () => {
      active = false;
      controller.abort();
    };
  }, [id, revision]);
  return result;
}

function SavedFigure({ figure }) {
  const [unavailable, setUnavailable] = useState(false);
  const label = words(figure.name.replace(/\.png$/, "").replaceAll("-", " "));
  if (unavailable) {
    return <p className="inline-error" role="alert">{label} could not load. Refresh the benchmark index to retry.</p>;
  }
  return (
    <a href={figure.url} target="_blank" rel="noreferrer">
      <img src={figure.url} alt={label} loading="lazy" onError={() => setUnavailable(true)} />
      <span>Open full-size measured figure</span>
    </a>
  );
}

export function Evaluation() {
  const [revision, setRevision] = useState(0);
  const [selectedId, setSelectedId] = useState(null);
  const opener = useRef(null);
  const detailSection = useRef(null);
  const [scenario, setScenario] = useState("all");
  const [configuration, setConfiguration] = useState("all");
  const [status, setStatus] = useState("all");
  const [query, setQuery] = useState("");
  const remote = useRemote("/benchmarks", 30000, revision);
  const data = remote.data;
  const items = asArray(data?.items);
  const scenarios = useMemo(() => [...new Set(items.map((item) => item.scenario).filter(Boolean))].sort(), [items]);
  const configurations = useMemo(() => [...new Set(items.map((item) => item.configuration).filter(Boolean))].sort(), [items]);
  const filtered = useMemo(() => {
    const term = query.trim().toLowerCase().replaceAll("_", " ");
    return items.filter((item) => {
      if (scenario !== "all" && item.scenario !== scenario) return false;
      if (configuration !== "all" && item.configuration !== configuration) return false;
      if (status !== "all" && item.status !== status) return false;
      if (term && ![item.id, item.scenario, item.configuration, item.status].some((value) => String(value || "").toLowerCase().replaceAll("_", " ").includes(term))) return false;
      return true;
    });
  }, [items, scenario, configuration, status, query]);
  useEffect(() => {
    if (selectedId && data && !filtered.some((item) => item.id === selectedId)) {
      setSelectedId(null);
    }
  }, [data, filtered, selectedId]);
  const inspect = (event, id) => {
    opener.current = event.currentTarget;
    setSelectedId(id);
    if (selectedId === id) focusDetail(detailSection);
  };
  const closeDetail = () => {
    setSelectedId(null);
    opener.current?.focus();
  };
  const groups = asArray(data?.groups);
  const available = data?.state === "available" || items.length > 0;
  const completed = items.filter((item) => item.status === "completed").length;
  const incomplete = items.length - completed;
  const refresh = () => setRevision((value) => value + 1);
  const base = data?.artifacts_base || "/api/v1/benchmarks";

  if (remote.loading && !data) {
    return <Panel title="Performance evaluation" subtitle="Reading persisted benchmark summaries"><Empty title="Loading benchmark evidence">Checking the local benchmark result index.</Empty></Panel>;
  }
  if (!data && remote.error) {
    return (
      <Panel title="Performance evaluation" action={<button className="button secondary compact" onClick={refresh}>Retry index</button>}>
        <p className="inline-error" role="alert">{remote.error}</p>
      </Panel>
    );
  }

  return (
    <div className="evaluation-page">
      <div className="notice evaluation-notice">
        <Icon name="evaluation" />
        <span><strong>Saved experiment results.</strong> Inspect a run for Locust measurements, Kubernetes and Prometheus observations, incident history and files. A completed run can include failed requests or censored recovery.</span>
      </div>
      <Panel
        title="Performance evaluation"
        subtitle="Up to 100 recent imports, including pilots when present"
        action={<div className="evaluation-panel-actions"><Badge tone={available ? "success" : "neutral"}>{available ? "Evidence available" : "Not run"}</Badge><button className="button secondary compact" onClick={refresh}><Icon name="refresh" size={14} /> Refresh</button></div>}
      >
        {remote.error && <p className="inline-error" role="alert">Refresh failed. Showing the last saved index. {remote.error}</p>}
        {!available ? (
          <Empty title="No benchmark experiments yet">The result API has no saved run summaries. Functional verification is not comparative performance evidence.</Empty>
        ) : (
          <div className="stats-grid evaluation-stats">
            <Stat label="Saved attempts" value={number(items.length, 0)} detail="All statuses in the index" />
            <Stat label="Completed runs" value={number(completed, 0)} detail="Completed experiment schedules" tone={completed ? "" : "warning"} />
            <Stat label="Incomplete runs" value={number(incomplete, 0)} detail="Failed or interrupted attempts" tone={incomplete ? "warning" : ""} />
            <Stat label="Scenarios" value={number(scenarios.length, 0)} detail="Distinct scenarios in the index" />
          </div>
        )}
      </Panel>
      {available && (
        <>
          {asArray(data.figures).length > 0 && (
            <Panel title="Measured comparison graphs" subtitle="Saved figures from the experiment collection">
              <div className="evaluation-figures">
                {data.figures.map((figure) => <SavedFigure figure={figure} key={figure.url} />)}
              </div>
            </Panel>
          )}
          <Panel
            title="Configuration comparison"
            subtitle="All retained non-pilot attempts count. Means and sample SD use finite observations from completed runs. Each n counts the runs contributing to that metric."
          >
            {groups.length ? (
              <div className="table-scroll">
                <table className="evaluation-table comparison-table">
                  <thead>
                    <tr>
                      <th>Scenario</th><th>Configuration</th><th>Attempts</th><th>Completed</th><th>Incomplete</th>
                      {COMPARISON_METRICS.map((metric) => <th key={metric}>{metricNames[metric]}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {groups.map((group) => (
                      <tr key={`${group.scenario}-${group.configuration}`}>
                        <td><strong>{words(group.scenario)}</strong></td>
                        <td><Badge>{words(group.configuration)}</Badge></td>
                        <td>{number(group.attempts, 0)}</td>
                        <td>{number(group.completed_runs, 0)}</td>
                        <td>{number(group.incomplete_runs, 0)}</td>
                        {COMPARISON_METRICS.map((metric) => (
                          <td key={metric}><GroupMetric metric={metric} group={group} /></td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="No comparison groups available">Pilot runs are excluded from configuration comparisons.</Empty>
            )}
          </Panel>
          <Panel title="Saved benchmark runs" subtitle={`${filtered.length} of ${items.length} indexed attempts · filters apply to this list only`}>
            <div className="evaluation-filter-row">
              <label>
                <span>Scenario</span>
                <select value={scenario} onChange={(event) => setScenario(event.target.value)}>
                  <option value="all">All scenarios</option>
                  {scenarios.map((value) => <option value={value} key={value}>{words(value)}</option>)}
                </select>
              </label>
              <label>
                <span>Configuration</span>
                <select value={configuration} onChange={(event) => setConfiguration(event.target.value)}>
                  <option value="all">All configurations</option>
                  {configurations.map((value) => <option value={value} key={value}>{words(value)}</option>)}
                </select>
              </label>
              <label>
                <span>Status</span>
                <select value={status} onChange={(event) => setStatus(event.target.value)}>
                  <option value="all">All statuses</option>
                  {[...new Set(items.map((item) => item.status).filter(Boolean))].sort().map((value) => (
                    <option value={value} key={value}>{words(value)}</option>
                  ))}
                </select>
              </label>
              <label className="evaluation-search">
                <span>Find a run</span>
                <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="ID, scenario, status…" />
              </label>
            </div>
            {filtered.length ? (
              <div className="table-scroll">
                <table className="evaluation-table run-table">
                  <thead>
                    <tr>
                      <th>Run</th><th>Scenario</th><th>Status</th><th>Started · PKT</th>
                      <th>Median</th><th>p95</th><th>Throughput</th><th>Failure rate</th><th />
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.map((item) => (
                      <tr key={item.id} className={selectedId === item.id ? "is-selected" : ""}>
                        <td>
                          <strong className="mono">{item.id}</strong>
                          <small className="cell-sub">Repetition {item.repetition ?? "Unavailable"}</small>
                        </td>
                        <td>{words(item.scenario)}<small className="cell-sub">{words(item.configuration)}</small></td>
                        <td><RunStatus status={item.status} /></td>
                        <td className="nowrap">{date(item.started_at)}</td>
                        {["median_latency_ms", "p95_latency_ms", "throughput_rps", "request_failure_rate"].map((metric) => (
                          <td key={metric}><MetricValue metric={metric} value={item.metrics?.[metric]} report={item} compact /></td>
                        ))}
                        <td>
                          <button className="text-link" onClick={(event) => inspect(event, item.id)} aria-label={`Inspect ${item.id}`}>
                            Inspect <Icon name="arrow" size={12} />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty title="No runs match these filters">Clear a filter or search term to inspect the retained attempts.</Empty>
            )}
          </Panel>
          {selectedId && (
            <DetailPanel key={selectedId} id={selectedId} section={detailSection} base={base} onClose={closeDetail} />
          )}
          <Panel title="Current telemetry context" subtitle="Live readiness from recent Kubernetes observations">
            <div className="evaluation-live-chart">
              <Chart metric="replicas" title="Ready replicas · current 15-minute window" unit="pods" />
            </div>
            <p className="evaluation-caption">Use the saved run detail timeline for benchmark measurements.</p>
          </Panel>
          {data.definitions && (
            <Panel title="Metric definitions" subtitle="Definitions and storage units from the benchmark API">
              <div className="evaluation-definitions">
                {Object.entries(data.definitions).map(([key, value]) => (
                  <div key={key}>
                    <strong>{words(key)}{value?.unit ? ` · ${value.unit}` : ""}</strong>
                    <span>{typeof value === "string" ? value : value?.description ?? "Unavailable"}</span>
                  </div>
                ))}
              </div>
            </Panel>
          )}
        </>
      )}
    </div>
  );
}
