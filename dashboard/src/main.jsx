import React, { useCallback, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import dashboard from "../package.json";
import { api, setCsrf } from "./api.js";
import { Badge, Confirm, Empty, Icon } from "./components.jsx";
import {
  Overview,
  Infrastructure,
  Scaling,
  Routing,
  Incidents,
  Testing,
  Evaluation,
} from "./pages.jsx";
import { time } from "./data.mjs";
import "./styles.css";
import { CloudServices } from "./cloudServices.jsx";

const navigation = [
  ["overview", "Overview", "Cluster operations and live workload health"],
  [
    "infrastructure",
    "Infrastructure",
    "Nodes, application pods and deployment placement",
  ],
  [
    "scaling",
    "Auto-Scaling",
    "Resource-aware elasticity with exclusive controller ownership",
  ],
  [
    "routing",
    "Load Balancing",
    "Direct-pod routing and observed request distribution",
  ],
  [
    "incidents",
    "Incidents & Recovery",
    "Failure evidence, bounded actions and verified outcomes",
  ],
  [
    "testing",
    "Testing & Simulation",
    "Protected, bounded demonstrations on real infrastructure",
  ],
  [
    "evaluation",
    "Performance Evaluation",
    "Measured experiment results and comparison artifacts",
  ],
];
navigation.push([
  "integrations",
  "Cloud Services",
  "Local archival, notifications and event processing",
]);
const selectedPage = () =>
  navigation.some(([id]) => id === location.hash.slice(1))
    ? location.hash.slice(1)
    : "overview";

function Login({ onSuccess, initialError }) {
  const [token, setToken] = useState(""),
    [error, setError] = useState(initialError),
    [pending, setPending] = useState(false);
  async function submit(event) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      const result = await api("/auth/login", {
        method: "POST",
        body: { token },
      });
      setCsrf(result.csrf);
      setToken("");
      onSuccess();
    } catch (e) {
      setError(e.message);
    } finally {
      setPending(false);
    }
  }
  return (
    <div className="login-screen">
      <div className="login-brand">
        <span className="brand-icon">
          <Icon name="cloud" size={28} />
        </span>
        <strong>CloudOps</strong>
        <span>Local infrastructure management</span>
      </div>
      <section className="login-card">
        <span className="eyebrow">ADMINISTRATOR ACCESS</span>
        <h1>Sign in to your control plane</h1>
        <p>
          Manage the local Kubernetes platform with an authenticated
          administrator session.
        </p>
        <form onSubmit={submit}>
          <label className="field">
            <span>Local administrator credential</span>
            <input
              type="password"
              autoComplete="off"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Enter local credential"
              minLength={24}
              maxLength={200}
              required
            />
          </label>
          {error && (
            <div className="inline-error" role="alert">
              {error}
            </div>
          )}
          <button className="button login-submit" disabled={pending}>
            {pending ? "Signing in…" : "Sign in securely"}
            <Icon name="arrow" size={16} />
          </button>
        </form>
        <div className="login-help">
          <Icon name="incidents" />
          <p>
            The platform launcher can open a one-time authenticated session
            without printing administrator credentials. Sessions use HTTP-only
            cookies and expire when the manager restarts.
          </p>
        </div>
      </section>
      <small className="login-footer">
        Locally hosted · No public cloud accounts · Project-scoped controls
      </small>
    </div>
  );
}

function App() {
  const [auth, setAuth] = useState(null),
    [authError, setAuthError] = useState(null),
    [page, setPage] = useState(selectedPage),
    [snapshot, setSnapshot] = useState(null),
    [fetchError, setFetchError] = useState(null),
    [loading, setLoading] = useState(true),
    [confirmation, setConfirmation] = useState(null),
    [busy, setBusy] = useState(false),
    [toast, setToast] = useState(null),
    [clock, setClock] = useState(Date.now());
  const fetching = useRef(false);
  useEffect(() => {
    const change = () => setPage(selectedPage());
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);
  useEffect(() => {
    (async () => {
      try {
        let value;
        if (location.hash.startsWith("#ticket=")) {
          const ticket = decodeURIComponent(location.hash.slice(8));
          history.replaceState(null, "", location.pathname + "#overview");
          setPage("overview");
          value = await api("/auth/redeem", {
            method: "POST",
            body: { ticket },
          });
        } else value = await api("/auth/session");
        setCsrf(value.csrf);
        setAuth(true);
      } catch (e) {
        setAuth(false);
        if (e.status !== 401) setAuthError(e.message);
      }
    })();
  }, []);
  const refresh = useCallback(async () => {
    if (fetching.current) return;
    fetching.current = true;
    try {
      const value = await api("/overview");
      setSnapshot(value);
      setFetchError(null);
    } catch (e) {
      setFetchError(e.message);
      if (e.status === 401) {
        setAuth(false);
        setSnapshot(null);
        setConfirmation(null);
        setCsrf("");
      }
    } finally {
      fetching.current = false;
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    if (!auth) return;
    setLoading(true);
    refresh();
    const interval = setInterval(() => {
      if (!document.hidden) refresh();
    }, 5000);
    return () => clearInterval(interval);
  }, [auth, refresh]);
  useEffect(() => {
    const timer = setInterval(() => setClock(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), 9000);
    return () => clearTimeout(timer);
  }, [toast]);
  const perform = async () => {
    if (!confirmation) return;
    setBusy(true);
    try {
      await confirmation.action();
      setToast({
        message: "Request accepted. Views show the resulting observed state.",
        tone: "success",
      });
      setConfirmation(null);
    } catch (e) {
      setToast({ message: e.message, tone: "danger" });
      setConfirmation(null);
    } finally {
      setBusy(false);
    }
  };
  const logout = async () => {
    try {
      await api("/auth/logout", { method: "POST" });
      setAuth(false);
      setSnapshot(null);
      setCsrf("");
    } catch (e) {
      setToast({ tone: "danger", message: e.message });
    }
  };
  const current = navigation.find(([id]) => id === page) || navigation[0];
  useEffect(() => {
    document.title = `CloudOps · ${current[1]}`;
    window.scrollTo(0, 0);
  }, [page]);
  if (auth === null)
    return (
      <div className="boot-screen">
        <Icon name="cloud" size={34} />
        <strong>CloudOps</strong>
        <span>Establishing local administrator session…</span>
      </div>
    );
  if (!auth)
    return (
      <Login
        initialError={authError}
        onSuccess={() => {
          setAuth(true);
          setAuthError(null);
        }}
      />
    );
  const data = snapshot?.data;
  const age = snapshot
    ? Math.max(
        0,
        Math.round((clock - new Date(snapshot.observed_at).getTime()) / 1000),
      )
    : null;
  const offline = Boolean(fetchError) || age > 20;
  const partial = snapshot && !snapshot.available;
  const healthy = Boolean(
    data?.infrastructure?.nodes?.length === 3 &&
      data.infrastructure.deployment &&
      data.infrastructure.deployment.desired > 0 &&
      data.infrastructure.nodes.every((n) => n.ready) &&
      data.infrastructure.deployment.ready ===
        data.infrastructure.deployment.desired &&
      data.infrastructure.deployment.available ===
        data.infrastructure.deployment.desired,
  );
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a href="#overview" className="brand" aria-label="CloudOps overview">
          <span className="brand-icon">
            <Icon name="cloud" size={25} />
          </span>
          <span>
            CloudOps<small>INFRASTRUCTURE PLATFORM</small>
          </span>
        </a>
        <div className="workspace">
          <span className="workspace-mark">K</span>
          <div>
            <strong>Local Kubernetes</strong>
            <small>kind / cloudops</small>
          </div>
          <Badge tone="blue">LOCAL</Badge>
        </div>
        <div className="nav-label">MANAGEMENT</div>
        <nav>
          {navigation.map(([id, label]) => (
            <a
              key={id}
              href={"#" + id}
              aria-label={label}
              title={label}
              className={page === id ? "active" : ""}
              aria-current={page === id ? "page" : undefined}
            >
              <Icon name={id} />
              <span>{label}</span>
              {id === "incidents" && data?.active_incidents > 0 && (
                <b className="nav-count">{data.active_incidents}</b>
              )}
            </a>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div>
            <i className="ready-dot" />
            <span>Entirely local infrastructure</span>
          </div>
          <small>One physical host · scoped operations</small>
          <a href="/docs" target="_blank" rel="noreferrer">
            API documentation <Icon name="arrow" size={12} />
          </a>
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumbs">
            Management <span>/</span>
            <strong>{current[1]}</strong>
          </div>
          <div className="topbar-right">
            <Badge
              tone={
                !snapshot
                  ? "neutral"
                  : offline
                    ? "danger"
                    : partial
                      ? "warning"
                      : "success"
              }
            >
              {!snapshot
                ? "Connecting"
                : offline
                  ? "Disconnected"
                  : partial
                    ? "Partial data"
                    : "Connected"}
            </Badge>
            <span className="admin-avatar">A</span>
            <div className="admin-name">
              <strong>Administrator</strong>
              <small>Local session</small>
            </div>
            <button
              className="icon-button"
              onClick={logout}
              aria-label="Sign out"
            >
              <Icon name="logout" />
            </button>
          </div>
        </header>
        <main>
          <div className="page-header">
            <div>
              <div className="eyebrow">CLOUDOPS / LOCAL MANAGEMENT</div>
              <h1>{current[1]}</h1>
              <p>{current[2]}</p>
            </div>
            <div className="page-header-actions">
              <span className="last-update">
                {age === null
                  ? "Waiting for observations"
                  : `Observed ${age}s ago · ${time(snapshot.observed_at)} PKT`}
              </span>
              <button
                className="button secondary compact"
                disabled={fetching.current}
                onClick={refresh}
              >
                <Icon name="refresh" size={15} />
                Refresh
              </button>
            </div>
          </div>
          {(offline || partial) && (
            <div
              className={`connection-banner ${offline ? "danger" : ""}`}
              role="alert"
            >
              <Icon name="incidents" />
              <div>
                <strong>
                  {offline
                    ? "Live connection unavailable"
                    : "Some observations are unavailable"}
                </strong>
                <span>
                  {fetchError ||
                    snapshot.reason ||
                    "Source data is incomplete. Known values remain visible with their observation time."}
                </span>
              </div>
              <button className="text-link" onClick={refresh}>
                Retry
              </button>
            </div>
          )}
          {loading && !data ? (
            <div className="loading-layout">
              <div className="loading-message">
                Reading actual Kubernetes, Prometheus and management state…
              </div>
              <div className="skeleton-cards">
                {[1, 2, 3, 4].map((i) => (
                  <div key={i} />
                ))}
              </div>
              <div className="skeleton-panel" />
            </div>
          ) : !data ? (
            <Empty title="Infrastructure is currently unavailable">
              Start the local platform and retry the connection.
            </Empty>
          ) : (
            <div className={offline ? "stale-content" : ""}>
              {page === "overview" ? (
                <Overview data={data} />
              ) : page === "infrastructure" ? (
                <Infrastructure data={data} />
              ) : page === "scaling" ? (
                <Scaling
                  data={data}
                  run={setConfirmation}
                  refresh={refresh}
                  busy={busy || offline}
                />
              ) : page === "routing" ? (
                <Routing
                  data={data}
                  run={setConfirmation}
                  refresh={refresh}
                  busy={busy || offline}
                />
              ) : page === "incidents" ? (
                <Incidents
                  data={data}
                  run={setConfirmation}
                  refresh={refresh}
                  busy={busy || offline}
                />
              ) : page === "testing" ? (
                <Testing
                  data={data}
                  run={setConfirmation}
                  refresh={refresh}
                  busy={busy || offline}
                />
              ) : page === "integrations" ? (
                <CloudServices run={setConfirmation} busy={busy || offline} />
              ) : (
                <Evaluation />
              )}
            </div>
          )}
          <footer className="main-footer">
            <span>
              <i
                className={healthy && !offline ? "ready-dot" : "warning-dot"}
              />
              {!data
                ? "Awaiting cluster data"
                : offline
                  ? "Current readiness unavailable"
                  : healthy
                    ? "Application capacity ready"
                    : "Workload readiness is changing"}
            </span>
            <span>
              Real observations only · UTC storage / PKT display · CloudOps v{dashboard.version}
            </span>
          </footer>
        </main>
      </div>
      <Confirm
        value={confirmation}
        onCancel={() => setConfirmation(null)}
        onConfirm={perform}
        busy={busy}
        offline={offline}
      />
      {toast && (
        <div className={`toast ${toast.tone}`} role="status">
          <Icon name={toast.tone === "success" ? "check" : "incidents"} />
          <span>{toast.message}</span>
          <button
            aria-label="Dismiss notification"
            onClick={() => setToast(null)}
          >
            <Icon name="close" size={15} />
          </button>
        </div>
      )}
    </div>
  );
}

createRoot(document.getElementById("root")).render(<App />);
