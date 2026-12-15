import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import {
  Badge,
  Chart,
  Empty,
  Field,
  Icon,
  Panel,
  Stat,
  useRemote,
} from "./components.jsx";
import {
  date,
  time,
  number,
  memory,
  milliseconds,
  percent,
  totalUsage,
  words,
  finite,
  faultProgress,
  trafficDuration,
} from "./data.mjs";

const modeNames = {
  fixed: "Fixed replicas",
  hpa: "Kubernetes HPA",
  custom: "CloudOps custom",
};
const strategyNames = {
  round_robin: "Round Robin",
  least_connections: "Least Connections",
  adaptive: "Adaptive",
};
const metric = (data, key) => data.metrics?.[key]?.value;

export function Overview({ data }) {
  const infra = data.infrastructure,
    dep = infra.deployment,
    nodes = infra.nodes,
    pods = infra.pods;
  const workers = nodes.filter((n) => n.roles.includes("worker"));
  const nodesUnavailable = infra.errors.includes("nodes_unavailable");
  const podsUnavailable = infra.errors.includes("pods_unavailable");
  const successes = metric(data, "successes"),
    failures = metric(data, "failures");
  const rate =
    finite(successes) && finite(failures) && successes + failures > 0
      ? (100 * successes) / (successes + failures)
      : null;
  return (
    <>
      <div className="stats-grid">
        <Stat
          label="Worker nodes"
          value={nodesUnavailable ? "Unavailable" : `${workers.filter((n) => n.ready).length} / ${workers.length}`}
          detail={nodesUnavailable ? "Kubernetes node query failed" : "Ready · shared local VM"}
        />
        <Stat
          label="Application pods"
          value={podsUnavailable ? "Unavailable" : `${pods.filter((p) => p.ready).length} / ${dep?.desired ?? "—"}`}
          detail={podsUnavailable ? "Kubernetes pod query failed" : "Ready / desired replicas"}
        />
        <Stat
          label="Incoming traffic"
          value={
            <>
              {number(metric(data, "rps"), 2)} <em>req/s</em>
            </>
          }
          detail="Proxy arrivals · 30-second rate"
        />
        <Stat
          label="Active incidents"
          value={number(data.active_incidents, 0)}
          detail={
            data.active_incidents
              ? "Recovery is being observed"
              : "No active recorded incidents"
          }
          tone={data.active_incidents ? "warning" : ""}
        />
      </div>
      <div className="metric-strip">
        <div>
          <small>Application CPU</small>
          <strong>
            {finite(totalUsage(pods, "cpu_cores"))
              ? `${number(totalUsage(pods, "cpu_cores") * 1000)} mCPU`
              : "—"}
          </strong>
        </div>
        <div>
          <small>Application memory</small>
          <strong>{memory(totalUsage(pods, "memory_bytes"))}</strong>
        </div>
        <div>
          <small>Average latency</small>
          <strong>{milliseconds(metric(data, "latency"))}</strong>
        </div>
        <div>
          <small>p95 latency</small>
          <strong>{milliseconds(metric(data, "p95"))}</strong>
        </div>
        <div>
          <small>Proxy success rate</small>
          <strong>{percent(rate)}</strong>
        </div>
        <div>
          <small>Active requests</small>
          <strong>{number(metric(data, "active"), 0)}</strong>
        </div>
      </div>
      <div className="two-column">
        <Panel
          title="Traffic & replicas"
          subtitle="Actual observations · last 15 minutes"
        >
          <Chart
            metric="rps"
            title="Incoming traffic"
            unit="req/s"
            comparison
          />
        </Panel>
        <Panel
          title="Response latency"
          subtitle="No recent requests produce unavailable latency, not zero"
        >
          <Chart
            metric="latency"
            title="Average response latency"
            unit="ms"
            factor={1000}
          />
        </Panel>
      </div>
      <div className="two-column">
        <Panel
          title="Application resources"
          subtitle="CPU and memory measured from the running workload"
        >
          <div className="resource-charts">
            <Chart
              metric="cpu"
              title="CPU usage"
              unit="mCPU"
              factor={1000}
              color="#7d76b1"
              height={155}
            />
            <Chart
              metric="memory"
              title="Working memory"
              unit="MiB"
              factor={1 / 1048576}
              color="#419a94"
              height={155}
            />
          </div>
        </Panel>
        <Panel
          title="Management activity"
          subtitle="Recent recorded engine events"
          action={
            <a className="text-link" href="#incidents">
              View incidents <Icon name="arrow" size={13} />
            </a>
          }
        >
          <div className="event-list">
            {data.recent_events.slice(0, 6).map((e) => (
              <div className="event-row" key={e.id}>
                <span className="event-dot" />
                <div>
                  <strong>{words(e.kind)}</strong>
                  <small>
                    {e.payload?.actor ||
                      e.payload?.pod ||
                      "CloudOps management engine"}
                  </small>
                </div>
                <time>{time(e.created_at)}</time>
              </div>
            ))}
            {!data.recent_events.length && <Empty title="No recorded events" />}
          </div>
        </Panel>
      </div>
      <div className="context-bar">
        <span>
          <Icon name="scaling" /> Scaling{" "}
          <strong>{modeNames[data.scaling.policy.mode]}</strong>
        </span>
        <span>
          <Icon name="routing" /> Routing{" "}
          <strong>
            {strategyNames[data.routing?.strategy] || "Unavailable"}
          </strong>
        </span>
        <span>
          <Icon name="incidents" /> Recovery{" "}
          <strong>
            {data.healing_enabled ? "CloudOps-assisted" : "Native observation"}
          </strong>
        </span>
      </div>
    </>
  );
}

export function Infrastructure({ data }) {
  const [selected, setSelected] = useState(null),
    [search, setSearch] = useState("");
  const { nodes, pods, deployment } = data.infrastructure;
  const control = nodes.find((n) => n.roles.includes("control-plane"));
  const podsUnavailable = data.infrastructure.errors.includes("pods_unavailable");
  const workers = nodes.filter((n) => n !== control);
  const filtered = pods.filter((p) =>
    (p.name + " " + p.node).toLowerCase().includes(search.toLowerCase()),
  );
  const nodeCard = (node) => (
    <button
      className="node-card"
      key={node.name}
      onClick={() => setSelected({ kind: "Node", ...node, observedAt: data.infrastructure.observed_at })}
    >
      <div className="node-card-top">
        <span className="node-icon">
          <Icon name="infrastructure" size={20} />
        </span>
        <Badge tone={node.ready ? "success" : "danger"}>
          {node.ready ? "Ready" : "Not Ready"}
        </Badge>
      </div>
      <strong>{node.name}</strong>
      <small>
        {node.roles.join(", ")} · {node.kubelet_version}
      </small>
      <div className="node-resources">
        <span>
          CPU <b>{percent(node.usage.cpu_percent_of_capacity)}</b>
        </span>
        <span>
          Memory <b>{percent(node.usage.memory_percent_of_capacity)}</b>
        </span>
      </div>
      <div className="node-pods">
        {pods
          .filter((p) => p.node === node.name)
          .map((p) => (
            <span key={p.uid}>
              <i className={p.ready ? "ready-dot" : "warning-dot"} />
              {p.name}
            </span>
          ))}
        {!pods.some((p) => p.node === node.name) && (
          <span className="muted">{podsUnavailable ? "Pod placement unavailable" : "No application pods"}</span>
        )}
      </div>
    </button>
  );
  return (
    <>
      <Panel
        title="Cluster topology"
        subtitle="Live application placement · all three nodes share one physical laptop"
        action={<Badge tone="blue">kind / cloudops</Badge>}
      >
        <div className="topology">
          {!nodes.length && (
            <Empty title="Node topology unavailable">Kubernetes returned no node observations.</Empty>
          )}
          {control && <div className="control-node">{nodeCard(control)}</div>}
          {control && workers.length > 0 && <div className="topology-connector" aria-hidden="true" />}
          <div className="worker-nodes">{workers.map(nodeCard)}</div>
        </div>
      </Panel>
      <Panel
        title="Application pods"
        subtitle="Current namespace: cloudops"
        action={
          <input
            className="search"
            aria-label="Search pods"
            placeholder="Filter pods or workers…"
            disabled={podsUnavailable}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        }
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Pod</th>
                <th>Worker</th>
                <th>Health</th>
                <th>Restarts</th>
                <th>CPU</th>
                <th>Memory</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {filtered.map((p) => (
                <tr key={p.uid}>
                  <td className="mono">{p.name}</td>
                  <td>{p.node}</td>
                  <td>
                    <Badge tone={p.ready ? "success" : "warning"}>
                      {p.ready ? "Ready" : p.phase}
                    </Badge>
                  </td>
                  <td>{p.restart_count}</td>
                  <td>
                    {p.usage.available
                      ? `${number(p.usage.cpu_cores * 1000)} mCPU`
                      : "—"}
                  </td>
                  <td>{memory(p.usage.memory_bytes)}</td>
                  <td>
                    <button
                      className="text-link"
                      onClick={() => setSelected({ kind: "Pod", ...p, observedAt: data.infrastructure.observed_at })}
                    >
                      Inspect <Icon name="arrow" size={13} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {podsUnavailable ? (
            <Empty title="Application pods unavailable">The Kubernetes pod query failed.</Empty>
          ) : !filtered.length && <Empty title="No matching application pods" />}
        </div>
      </Panel>
      <Panel
        title="Deployment"
        subtitle="Authoritative Kubernetes desired and observed state"
      >
        <div className="deployment-summary">
          <div>
            <small>Name</small>
            <strong className="mono">
              {deployment?.name || "Unavailable"}
            </strong>
          </div>
          {["desired", "current", "ready", "available", "generation"].map(
            (k) => (
              <div key={k}>
                <small>{words(k)}</small>
                <strong>{number(deployment?.[k], 0)}</strong>
              </div>
            ),
          )}
        </div>
      </Panel>
      {selected && (
        <div className="drawer-backdrop" onClick={() => setSelected(null)}>
          <aside
            className="drawer"
            aria-label="Component details"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="drawer-title">
              <div>
                <small>{selected.kind}</small>
                <h2>{selected.name}</h2>
              </div>
              <button
                className="icon-button"
                aria-label="Close component details"
                onClick={() => setSelected(null)}
              >
                <Icon name="close" />
              </button>
            </div>
            <dl>
              <dt>Snapshot · PKT</dt>
              <dd>{date(selected.observedAt)} · reopen to refresh</dd>
              <dt>UID</dt>
              <dd className="mono break">{selected.uid}</dd>
              <dt>Readiness</dt>
              <dd>{selected.ready ? "Ready" : "Not Ready"}</dd>
              {selected.node && (
                <>
                  <dt>Placed on</dt>
                  <dd>{selected.node}</dd>
                </>
              )}
              <dt>Observed CPU</dt>
              <dd>
                {finite(selected.usage.cpu_cores)
                  ? `${number(selected.usage.cpu_cores * 1000)} mCPU`
                  : "Unavailable"}
              </dd>
              <dt>Working memory</dt>
              <dd>{memory(selected.usage.memory_bytes)}</dd>
              {selected.capacity_cpu_cores && (
                <>
                  <dt>Advertised CPU capacity</dt>
                  <dd>{selected.capacity_cpu_cores} cores · shared VM</dd>
                  <dt>Advertised memory</dt>
                  <dd>{memory(selected.capacity_memory_bytes)}</dd>
                </>
              )}
            </dl>
            {selected.conditions && (
              <div className="condition-list">
                {Object.entries(selected.conditions).map(([k, v]) => (
                  <div key={k}>
                    <span>{k}</span>
                    <b>{v}</b>
                  </div>
                ))}
              </div>
            )}
            <p className="muted">
              Resource values are unavailable when the source is missing or
              stale. Node capacities share the same underlying VM.
            </p>
          </aside>
        </div>
      )}
    </>
  );
}

export function Scaling({ data, run, refresh, busy }) {
  const [policy, setPolicy] = useState(data.scaling.policy),
    [dirty, setDirty] = useState(false);
  const decisions = useRemote("/history/decisions?limit=20", 10000);
  useEffect(() => {
    if (!dirty) setPolicy(data.scaling.policy);
  }, [data.scaling.policy, dirty]);
  const set = (key, value) => {
    setPolicy((p) => ({ ...p, [key]: value }));
    setDirty(true);
  };
  const numeric = (key, label, min, max, step = 1, hint) => (
    <Field key={key} label={label} hint={hint}>
      <input
        type="number"
        value={policy[key]}
        min={min}
        max={max}
        step={step}
        onChange={(e) =>
          set(key, e.target.value === "" ? "" : Number(e.target.value))
        }
        required
      />
    </Field>
  );
  const apply = (e) => {
    e.preventDefault();
    const count = policy.mode === "fixed"
      ? policy.fixed_replicas
      : `${policy.min_replicas}–${policy.max_replicas}`;
    run({
      title: "Apply scaling policy?",
      description: `Apply ${modeNames[policy.mode]} with ${count} replicas. The engine serializes ownership and verifies requested changes.`,
      action: async () => {
        await api("/scaling", { method: "PUT", body: policy });
        setDirty(false);
        await refresh();
      },
    });
  };
  const dep = data.scaling.deployment;
  return (
    <>
      <div className="stats-grid">
        <Stat
          label="Observed replicas"
          value={number(dep?.current, 0)}
          detail={`${number(dep?.ready, 0)} ready and ${number(dep?.available, 0)} available`}
        />
        <Stat
          label="Desired replicas"
          value={number(dep?.desired, 0)}
          detail="Kubernetes Deployment specification"
        />
        <Stat
          label="Scaling mode"
          value={modeNames[data.scaling.policy.mode]}
          detail={
            data.scaling.leader ? "Manager Lease held" : "Lease unavailable"
          }
        />
        <Stat
          label="Scale-up cooldown"
          value={`${number(data.scaling.scale_up_cooldown_remaining, 0)} s`}
          detail={`Scale-down: ${number(data.scaling.scale_down_cooldown_remaining, 0)} s remaining`}
        />
      </div>
      <div className="settings-layout">
        <Panel
          title="Scaling policy"
          subtitle="Exactly one scaling mode controls the Deployment"
        >
          <form onSubmit={apply}>
            <div className="form-grid">
              <Field label="Scaling mode">
                <select
                  value={policy.mode}
                  onChange={(e) => set("mode", e.target.value)}
                >
                  <option value="fixed">Fixed replicas</option>
                  <option value="hpa">Kubernetes CPU HPA</option>
                  <option value="custom">CloudOps multi-metric</option>
                </select>
              </Field>
              {numeric("fixed_replicas", "Fixed replica count", 2, 4)}
              {numeric("min_replicas", "Minimum replicas", 2, 4)}
              {numeric("max_replicas", "Maximum replicas", 2, 4)}
              {numeric(
                "cpu_target_percent",
                "CPU target (% of request)",
                20,
                95,
              )}
              {numeric(
                "memory_target_fraction",
                "Memory target (fraction of limit)",
                0.5,
                0.9,
                0.05,
              )}
              {numeric(
                "rps_per_pod",
                "Requests per second / pod",
                0.5,
                100,
                0.5,
              )}
              {numeric(
                "latency_target_seconds",
                "Latency threshold (seconds)",
                0.05,
                2,
                0.05,
              )}
              {numeric(
                "failure_target_fraction",
                "Failure threshold (fraction)",
                0.01,
                0.5,
                0.01,
              )}
              {numeric(
                "scale_up_cooldown",
                "Scale-up cooldown (seconds)",
                5,
                300,
              )}
              {numeric(
                "scale_down_cooldown",
                "Scale-down cooldown (seconds)",
                10,
                600,
              )}
              {numeric(
                "stabilization_seconds",
                "Stabilization window (seconds)",
                20,
                600,
              )}
            </div>
            <div className="form-footer">
              <small>
                Current laptop safety bounds: 2–4 replicas. Custom mode requires
                fresh telemetry and available capacity.
              </small>
              <button className="button" disabled={busy || !dirty}>
                Apply policy
              </button>
            </div>
          </form>
        </Panel>
        <div>
          <Panel
            title="Workload & scaling"
            subtitle="Ready replicas are sampled from Kubernetes, never backfilled"
          >
            <Chart
              metric="rps"
              title="Incoming requests"
              unit="req/s"
              height={220}
              comparison
            />
          </Panel>
          <div className="info-box">
            <Icon name="incidents" />
            <p>
              HPA uses native CPU scaling. CloudOps custom mode uses CPU,
              memory, traffic, latency, failures and workload trends. Switching
              modes removes the previous owner before activating the next.
            </p>
          </div>
        </div>
      </div>
      <Panel
        title="Scaling decisions"
        subtitle="Latest 20 recorded decisions, reasons and verification outcomes"
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Time · PKT</th>
                <th>Actor / mode</th>
                <th>Replicas</th>
                <th>Decision reason</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {decisions.data?.items.map((d) => (
                <tr key={d.id}>
                  <td className="nowrap">{time(d.created_at)}</td>
                  <td>
                    {d.actor}
                    <small className="cell-sub">
                      {modeNames[d.mode] || d.mode}
                    </small>
                  </td>
                  <td className="nowrap">
                    {d.current} → {d.desired}
                  </td>
                  <td className="reason-cell">{d.reason}</td>
                  <td>
                    <Badge
                      tone={
                        d.outcome === "verified_ready"
                          ? "success"
                          : d.outcome.startsWith("failed")
                            ? "danger"
                            : "neutral"
                      }
                    >
                      {words(d.outcome)}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {decisions.loading && <p className="panel-note">Loading scaling decisions…</p>}
          {!decisions.error && decisions.data?.items.length === 0 && (
            <Empty title="No scaling decisions recorded" />
          )}
          {decisions.error && (
            <p role="alert" className="inline-error">
              {decisions.error}
            </p>
          )}
        </div>
      </Panel>
    </>
  );
}

export function Routing({ data, run, refresh, busy }) {
  const [strategy, setStrategy] = useState(
    data.routing?.strategy || "round_robin",
  );
  const backends = data.routing?.backends || [];
  const total = backends.reduce((s, b) => s + b.completed, 0);
  useEffect(() => {
    setStrategy(data.routing?.strategy || "round_robin");
  }, [data.routing?.strategy]);
  if (!data.routing)
    return (
      <Panel title="Routing unavailable">
        <Empty title="Router observations are unavailable">
          Retry after the direct-pod router becomes reachable. Missing request
          and backend counts are not reported as zero.
        </Empty>
      </Panel>
    );
  const routerErrors = Object.keys(data.routing.errors || {});
  return (
    <>
      {(data.routing.quiesced || routerErrors.length > 0) && (
        <div className="notice" role="status">
          {data.routing.quiesced && <span>New routing is temporarily paused.</span>}
          {routerErrors.length > 0 && (
            <span>
              Router updates failed for {routerErrors.join(", ")}. Backend state may be stale.
              Last discovery was {number(data.routing.discovery_age_seconds, 1)} s before this snapshot.
            </span>
          )}
        </div>
      )}
      <div className="stats-grid">
        <Stat
          label="Active strategy"
          value={strategyNames[data.routing?.strategy] || "Unavailable"}
          detail="Actual direct-pod proxy configuration"
        />
        <Stat
          label="Eligible backends"
          value={`${backends.filter((b) => b.eligible).length} / ${backends.length}`}
          detail="Ready, healthy and discovered"
        />
        <Stat
          label="In-flight requests"
          value={number(
            backends.reduce((s, b) => s + b.active, 0),
            0,
          )}
          detail="Current local proxy reservations"
        />
        <Stat
          label="Processed attempts"
          value={number(total, 0)}
          detail="Current backends · since last reset"
        />
      </div>
      <div className="two-column">
        <Panel
          title="Routing strategy"
          subtitle="Requests are sent to selected pod IPs"
        >
          <div className="strategy-list">
            {Object.entries(strategyNames).map(([key, name]) => (
              <label
                className={`strategy-option ${strategy === key ? "selected" : ""}`}
                key={key}
              >
                <input
                  type="radio"
                  name="routing-strategy"
                  value={key}
                  checked={strategy === key}
                  onChange={() => setStrategy(key)}
                />
                <span>
                  <strong>{name}</strong>
                  <small>
                    {key === "round_robin"
                      ? "Rotate across healthy backends with free capacity"
                      : key === "least_connections"
                        ? "Prefer the fewest active in-flight requests"
                        : "Score health, active work, latency and fresh CPU/RPS"}
                  </small>
                </span>
              </label>
            ))}
          </div>
          <div className="form-footer">
            <small>
              Strategies share bounded queues, health exclusion and four work
              slots per backend.
            </small>
            <button
              className="button"
              disabled={busy || strategy === data.routing?.strategy}
              onClick={() =>
                run({
                  title: "Change routing strategy?",
                  description: `Route new requests using ${strategyNames[strategy]}. Existing in-flight requests complete normally.`,
                  action: async () => {
                    await api("/routing", {
                      method: "PUT",
                      body: { strategy },
                    });
                    await refresh();
                  },
                })
              }
            >
              Apply strategy
            </button>
          </div>
        </Panel>
        <Panel
          title="Request distribution"
          subtitle="Observed attempts to current backend pods"
        >
          {total ? (
            <div className="distribution">
              {backends.map((b, i) => (
                <div key={b.uid}>
                  <div>
                    <span className="mono">{b.name}</span>
                    <strong>
                      {number(b.completed, 0)}{" "}
                      <small>({number((100 * b.completed) / total, 1)}%)</small>
                    </strong>
                  </div>
                  <div className="bar-track">
                    <span
                      style={{
                        width: `${(100 * b.completed) / total}%`,
                        background: [
                          "#577cba",
                          "#77a4be",
                          "#6c9692",
                          "#9893b9",
                        ][i % 4],
                      }}
                    />
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <Empty title="No requests to current backends">
              Start a bounded workload to observe real per-pod distribution.
            </Empty>
          )}
          <p className="panel-note">
            Removed pod series remain in Prometheus history. Current counters
            reset when the router restarts or benchmark observations are reset.
          </p>
        </Panel>
      </div>
      <Panel
        title="Backend application instances"
        subtitle="Observed health, workload and explainable adaptive inputs"
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Pod / IP</th>
                <th>Routing health</th>
                <th>Active</th>
                <th>Attempts</th>
                <th>Failures</th>
                <th>Recent latency</th>
                <th>CPU / limit</th>
                <th>Adaptive score</th>
              </tr>
            </thead>
            <tbody>
              {backends.map((b) => (
                <tr key={b.uid}>
                  <td>
                    <strong className="mono">{b.name}</strong>
                    <small className="cell-sub mono">{b.ip}</small>
                  </td>
                  <td>
                    <Badge tone={b.eligible ? "success" : "warning"}>
                      {b.eligible ? "Eligible" : "Excluded"}
                    </Badge>
                  </td>
                  <td>{b.active}</td>
                  <td>{number(b.completed, 0)}</td>
                  <td>{b.failures}</td>
                  <td>
                    {milliseconds(b.score_components.latency_seconds)}
                    {b.score_components.latency_prior_used && (
                      <small className="cell-sub">
                        No fresh latency sample
                      </small>
                    )}
                  </td>
                  <td>
                    {finite(b.score_components.cpu_fraction_of_limit)
                      ? percent(b.score_components.cpu_fraction_of_limit * 100)
                      : "—"}
                  </td>
                  <td>{number(b.score_components.score, 3)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  );
}

export function Incidents({ data, run, refresh, busy }) {
  const [status, setStatus] = useState(""),
    [type, setType] = useState(""),
    [severity, setSeverity] = useState(""),
    [offset, setOffset] = useState(0),
    [selected, setSelected] = useState(null);
  const params = new URLSearchParams({
    limit: "20",
    offset: String(offset),
    ...(status ? { status } : {}),
    ...(type ? { incident_type: type } : {}),
    ...(severity ? { severity } : {}),
  });
  const records = useRemote("/history/incidents?" + params, 5000),
    actions = useRemote("/history/actions?limit=100", 5000);
  const types = [
    ...new Set(
      (records.data?.items || [])
        .map((i) => i.data.type)
        .concat([
          "container_crash",
          "configuration_failure",
          "unresponsive",
          "unready",
          "repeated_failure",
          "cpu_pressure",
          "memory_pressure",
          "unhealthy_deployment",
        ]),
    ),
  ];
  useEffect(() => {
    // A changed filter or page starts a new query. Retire any previous selection.
    setSelected(null);
  }, [status, type, severity, offset]);
  useEffect(() => {
    if (records.data) {
      setSelected((previous) =>
        previous ? records.data.items.find((row) => row.id === previous.id) ?? null : null,
      );
    }
  }, [records.data]);
  const timeline = selected
    ? [
        {
          at: selected.data.onset_at,
          title: "Observed failure transition",
          detail: "Kubernetes-provided onset; absent if unknown",
        },
        {
          at: selected.data.detected_at,
          title: "Detected & diagnosed",
          detail: selected.data.probable_cause,
        },
        ...(selected.data.diagnoses || []).map((d) => ({
          at: d.observed_at,
          title: `Diagnosis: ${words(d.kind)}`,
          detail: d.probable_cause,
        })),
        ...(selected.data.critical_alert_at
          ? [
              {
                at: selected.data.critical_alert_at,
                title: "Critical alert recorded",
                detail:
                  "Persistent escalation event queued for local notification delivery",
              },
            ]
          : []),
        ...(actions.data?.items || [])
          .filter(
            (a) =>
              a.incident_id === selected.id ||
              a.id === selected.data.rollback_action_id,
          )
          .map((a) => ({
            at: a.created_at,
            title: words(a.action),
            detail: `${a.actor} · ${a.outcome}`,
          })),
        {
          at: selected.data.recovered_at,
          title: "Recovery verified",
          detail: words(selected.data.recovery_actor),
        },
      ]
        .filter((e) => e.at)
        .toSorted((a, b) => new Date(a.at) - new Date(b.at))
    : [];
  return (
    <>
      <div className="page-toolbar">
        <div>
          <Badge tone={data.healing_enabled ? "success" : "neutral"}>
            {data.healing_enabled
              ? "CloudOps-assisted recovery"
              : "Native recovery observation"}
          </Badge>
          <span className="muted">
            {" "}
            Kubernetes recovery remains active in both modes.
          </span>
        </div>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() =>
            run({
              title: data.healing_enabled
                ? "Pause custom remediation?"
                : "Enable custom remediation?",
              description:
                "Detection and Kubernetes-native recovery continue. This changes only the bounded CloudOps remediation policy.",
              action: async () => {
                await api("/healing", {
                  method: "PUT",
                  body: { enabled: !data.healing_enabled },
                });
                await refresh();
              },
            })
          }
        >
          {data.healing_enabled
            ? "Pause custom remediation"
            : "Enable custom remediation"}
        </button>
      </div>
      <Panel
        title="Incident register"
        subtitle="Persistent actual diagnoses and recovery outcomes"
        action={
          <span className="muted">
            {number(records.data?.total, 0)} matching records
          </span>
        }
      >
        <div className="filter-row">
          <Field label="Status">
            <select
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">All statuses</option>
              {["open", "unresolved", "resolved"].map((v) => (
                <option key={v} value={v}>
                  {words(v)}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Severity">
            <select
              value={severity}
              onChange={(e) => {
                setSeverity(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">All severities</option>
              {["warning", "error", "critical", "info"].map((v) => (
                <option key={v} value={v}>
                  {words(v)}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Incident type">
            <select
              value={type}
              onChange={(e) => {
                setType(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">All incident types</option>
              {types.map((v) => (
                <option key={v} value={v}>
                  {words(v)}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Incident</th>
                <th>Severity</th>
                <th>Affected component</th>
                <th>Detected · PKT</th>
                <th>Status</th>
                <th>Recovery</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {records.data?.items.map((i) => (
                <tr key={i.id}>
                  <td>
                    <strong>INC-{String(i.id).padStart(4, "0")}</strong>
                    <small className="cell-sub">{words(i.data.type)}</small>
                  </td>
                  <td>
                    <Badge
                      tone={
                        ["critical", "error"].includes(i.data.severity)
                          ? "danger"
                          : i.data.severity === "warning"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {words(i.data.severity)}
                    </Badge>
                  </td>
                  <td className="mono">{i.data.pod || i.data.deployment}</td>
                  <td className="nowrap">{date(i.data.detected_at)}</td>
                  <td>
                    <Badge
                      tone={
                        i.status === "resolved"
                          ? "success"
                          : i.status === "unresolved"
                            ? "danger"
                            : "warning"
                      }
                    >
                      {words(i.status)}
                    </Badge>
                  </td>
                  <td>
                    {finite(i.data.recovery_seconds)
                      ? `${number(i.data.recovery_seconds)} s`
                      : "Not verified"}
                  </td>
                  <td>
                    <button
                      className="text-link"
                      onClick={() => setSelected(i)}
                    >
                      Timeline <Icon name="arrow" size={13} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {records.loading && <p className="panel-note">Loading the incident register…</p>}
          {records.error ? (
            <p role="alert" className="inline-error">
              {records.error}
            </p>
          ) : (
            records.data?.items.length === 0 && (
              <Empty title="No incidents match these filters" />
            )
          )}
        </div>
        <div className="pagination">
          <small>
            {records.data
              ? `Showing ${records.data.items.length ? offset + 1 : 0}–${records.data.items.length ? offset + records.data.items.length : 0} of ${number(records.data.total, 0)}`
              : records.loading ? "Loading…" : "Count unavailable"}
          </small>
          <div>
            <button
              className="button secondary compact"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - 20))}
            >
              Previous
            </button>
            <button
              className="button secondary compact"
              disabled={!records.data || offset + 20 >= records.data.total}
              onClick={() => setOffset(offset + 20)}
            >
              Next
            </button>
          </div>
        </div>
      </Panel>
      {selected && (
        <Panel
          title={`INC-${String(selected.id).padStart(4, "0")} · ${words(selected.data.type)}`}
          subtitle={selected.data.pod || selected.data.deployment}
          action={
            <button
              className="icon-button"
              aria-label="Close incident timeline"
              onClick={() => setSelected(null)}
            >
              <Icon name="close" />
            </button>
          }
        >
          <div className="incident-details">
            <div>
              <h3>Chronological record</h3>
              {actions.loading && <p className="panel-note">Loading recovery actions…</p>}
              {actions.error && (
                <p className="inline-error" role="alert">
                  Action history could not refresh. This timeline may be incomplete. {actions.error}
                </p>
              )}
              {actions.data && actions.data.total > actions.data.items.length && (
                <p className="panel-note">
                  The timeline checks the latest {actions.data.items.length} of {actions.data.total} actions
                  across all incidents. Older actions may be absent.
                </p>
              )}
              <div className="timeline">
                {timeline.map((e, i) => (
                  <div key={i}>
                    <i />
                    <time>{date(e.at)}</time>
                    <strong>{e.title}</strong>
                    <p>{e.detail}</p>
                  </div>
                ))}
              </div>
            </div>
            <div>
              <h3>Verification & attribution</h3>
              <dl>
                <dt>Recovery owner</dt>
                <dd>
                  {words(selected.data.recovery_actor || selected.data.actor)}
                </dd>
                <dt>Detection delay</dt>
                <dd>
                  {finite(selected.data.detection_seconds)
                    ? `${number(selected.data.detection_seconds, 2)} seconds`
                    : "Unknown onset; not estimated"}
                </dd>
                <dt>Recovery from detection</dt>
                <dd>
                  {finite(selected.data.recovery_seconds)
                    ? `${number(selected.data.recovery_seconds, 2)} seconds`
                    : "Not yet verified"}
                </dd>
                <dt>Probable cause</dt>
                <dd>{selected.data.probable_cause}</dd>
              </dl>
              <details>
                <summary>Observed failure evidence</summary>
                <pre>
                  {JSON.stringify(
                    selected.data.last_evidence || selected.data.evidence,
                    null,
                    2,
                  )}
                </pre>
              </details>
            </div>
          </div>
        </Panel>
      )}
    </>
  );
}

export function Testing({ data, run, refresh, busy }) {
  const tests = useRemote("/tests", 3000),
    [duration, setDuration] = useState(30),
    [pod, setPod] = useState("");
  const seconds = trafficDuration(duration);
  const canStart = !busy && seconds !== null && !!tests.data && !tests.error;
  const windowState = tests.data?.window || data.testing;
  const armed = windowState.state === "armed";
  const running = tests.data?.jobs.find(
    (j) => j.kind === "traffic" && j.status === "running",
  );
  const readyPods = data.infrastructure.pods.filter((p) => p.ready);
  useEffect(() => {
    if (!readyPods.some((p) => p.uid === pod)) setPod(readyPods[0]?.uid || "");
  }, [data.infrastructure.pods]);
  const traffic = (profile, concurrency) => {
    // Replacement stops an active job first. Reject invalid input before either write.
    if (!canStart) return;
    run({
      title: `Start ${profile} traffic?`,
      description: `${running ? "Stop the active workload, then send" : "Send"} requests through the custom router with ${concurrency} workers for ${seconds} seconds.`,
      action: async () => {
        if (running) await api("/tests/traffic", { method: "DELETE" });
        await api("/tests/traffic", {
          method: "POST",
          body: { profile, concurrency, duration_seconds: seconds },
        });
        await refresh();
      },
    });
  };
  const fault = (mode) =>
    run({
      title:
        mode === "crash"
          ? "Crash the selected application container?"
          : "Make the selected pod unresponsive?",
      danger: true,
      description: `This applies a real ${mode} fault to the selected current pod. Kubernetes and the CloudOps engine observe and verify recovery.`,
      action: async () => {
        await api("/tests/fault", {
          method: "POST",
          body: { pod_uid: pod, mode, duration_seconds: 20, confirm: true },
        });
        await refresh();
      },
    });
  return (
    <>
      <div className="notice">
        <Icon name="incidents" />
        <span>
          Controlled demonstrations affect only CloudOps workloads. Traffic and
          failures are real, time-bounded operations. Use the other pages to
          observe scaling, routing and recovery.
        </span>
      </div>
      <div className="two-column">
        <Panel
          title="Application traffic"
          subtitle="Requests go through the custom load balancer"
          action={
            <Badge tone={tests.error ? "warning" : running ? "blue" : "neutral"}>
              {tests.error ? "Unavailable" : tests.loading ? "Loading" : running ? "Running" : "Idle"}
            </Badge>
          }
        >
          <div className="test-content">
            <Field
              label="Duration (seconds)"
              hint="5–180 seconds · one workload at a time"
            >
              <input
                type="number"
                min="5"
                max="180"
                step="1"
                required
                aria-invalid={seconds === null}
                aria-describedby={seconds === null ? "duration-error" : undefined}
                value={duration}
                onChange={(e) => setDuration(e.target.value)}
              />
            </Field>
            {seconds === null && (
              <p id="duration-error" className="inline-error" role="alert">
                Enter a whole number from 5 to 180 seconds.
              </p>
            )}
            <div className="workload-buttons">
              <button
                className="button secondary"
                disabled={!canStart}
                onClick={() => traffic("normal", 2)}
              >
                Normal traffic <small>2 workers</small>
              </button>
              <button
                className="button secondary"
                disabled={!canStart}
                onClick={() => traffic("increased", 6)}
              >
                Increase workload <small>6 workers</small>
              </button>
              <button
                className="button secondary"
                disabled={!canStart}
                onClick={() => traffic("spike", 12)}
              >
                Traffic spike <small>12 workers</small>
              </button>
              <button
                className="button secondary"
                disabled={!canStart || !running}
                onClick={() => traffic("normal", 2)}
              >
                Reduce workload <small>Return to 2 workers</small>
              </button>
              <button
                className="button secondary"
                disabled={!canStart}
                onClick={() => traffic("cpu", 4)}
              >
                CPU workload <small>Bounded 150 ms work</small>
              </button>
              <button
                className="button danger-outline"
                disabled={busy || !running}
                onClick={() =>
                  run({
                    title: "Stop active workload?",
                    description:
                      "Wait for bounded in-flight requests to finish and persist their actual outcomes.",
                    action: async () => {
                      await api("/tests/traffic", { method: "DELETE" });
                      await refresh();
                    },
                  })
                }
              >
                Stop traffic <small>Keep infrastructure running</small>
              </button>
            </div>
            {running && (
              <div className="job-progress">
                <span>
                  Elapsed {number(running.elapsed_seconds, 0)} /{" "}
                  {running.config.duration_seconds} s
                </span>
                <progress
                  max={running.config.duration_seconds}
                  value={running.elapsed_seconds}
                />
                <strong>{number(running.completed, 0)} actual responses</strong>
              </div>
            )}
          </div>
        </Panel>
        <Panel
          title="Failure simulation"
          subtitle="Opt-in window and current pod UID required"
          action={
            <Badge tone={armed ? "warning" : "neutral"}>
              {words(windowState.state)}
            </Badge>
          }
        >
          <div className="test-content">
            <p className="muted">
              Arming temporarily rolls the application to enable protected fault
              controls. The exact original environment is restored after expiry.
              Start in fixed scaling mode.
            </p>
            <div className="window-control">
              <button
                className="button secondary"
                disabled={
                  busy ||
                  armed ||
                  windowState.state !== "disabled" ||
                  data.scaling.policy.mode !== "fixed"
                }
                onClick={() =>
                  run({
                    title: "Arm a three-minute fault window?",
                    danger: true,
                    description:
                      "Temporarily enable authenticated failure controls with an application rollout. Select a new Ready pod after it finishes. The original environment is restored automatically.",
                    action: async () => {
                      await api("/tests/window", {
                        method: "POST",
                        body: {
                          enabled: true,
                          confirm: true,
                          duration_seconds: 180,
                        },
                      });
                      await refresh();
                    },
                  })
                }
              >
                Arm failure window
              </button>
              <button
                className="button secondary"
                disabled={busy || windowState.state === "disabled"}
                onClick={() =>
                  run({
                    title: "Restore normal application controls?",
                    description:
                      "Restore the saved original testing environment; fault injection will be disabled.",
                    action: async () => {
                      await api("/tests/window", {
                        method: "POST",
                        body: { enabled: false, confirm: true },
                      });
                      await refresh();
                    },
                  })
                }
              >
                Disarm & restore
              </button>
            </div>
            {windowState.expires_at && armed && (
              <small className="window-expiry">
                Expires at {time(windowState.expires_at)} PKT
              </small>
            )}
            <Field label="Current Ready application pod">
              <select value={pod} onChange={(e) => setPod(e.target.value)}>
                <option value="">Select a Ready pod</option>
                {readyPods.map((p) => (
                  <option value={p.uid} key={p.uid}>
                    {p.name} · {p.node}
                  </option>
                ))}
              </select>
            </Field>
            <div className="fault-buttons">
              <button
                className="button danger-outline"
                disabled={busy || !armed || !pod}
                onClick={() => fault("crash")}
              >
                Simulate container crash
              </button>
              <button
                className="button danger-outline"
                disabled={busy || !armed || !pod}
                onClick={() => fault("unresponsive")}
              >
                Simulate unresponsive pod
              </button>
            </div>
          </div>
        </Panel>
      </div>
      <Panel
        title="Demonstration jobs"
        subtitle="Up to 15 recent workload and fault jobs"
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Started · PKT</th>
                <th>Operation</th>
                <th>State</th>
                <th>Measured progress</th>
                <th>Response outcomes / target</th>
              </tr>
            </thead>
            <tbody>
              {tests.data?.jobs.slice(0, 15).map((j) => (
                <tr key={j.id}>
                  <td className="nowrap">{date(j.started_at)}</td>
                  <td>
                    <strong>
                      {j.kind === "traffic"
                        ? words(j.config.profile) + " traffic"
                        : words(j.mode) + " fault"}
                    </strong>
                    <small className="cell-sub mono">{j.id.slice(0, 10)}</small>
                  </td>
                  <td>
                    <Badge
                      tone={
                        j.status === "failed"
                          ? "danger"
                          : j.status === "running"
                            ? "blue"
                            : "neutral"
                      }
                    >
                      {words(j.status)}
                    </Badge>
                  </td>
                  <td>
                    {j.kind === "traffic"
                      ? `${number(j.completed, 0)} responses · ${number(j.elapsed_seconds)} s`
                      : faultProgress(j)}
                  </td>
                  <td>
                    {j.kind === "traffic"
                      ? Object.entries(j.responses)
                          .map(([s, n]) => `${s}: ${n}`)
                          .join(" · ")
                      : j.pod}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {tests.data?.jobs.length === 0 && (
            <Empty title="No demonstration jobs recorded" />
          )}
          {tests.error && (
            <p role="alert" className="inline-error">
              {tests.error}
            </p>
          )}
        </div>
      </Panel>
    </>
  );
}

export { Evaluation } from './evaluation.jsx';
