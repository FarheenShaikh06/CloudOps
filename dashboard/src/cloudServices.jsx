import React, { useState } from "react";
import "./cloudServices.css";
import { AdvancedManagement } from "./advanced.jsx";
import { api } from "./api.js";
import {
  Badge,
  Empty,
  Field,
  Icon,
  Panel,
  Stat,
  useRemote,
} from "./components.jsx";
import { date, number, words } from "./data.mjs";

export function CloudServices({ run, busy }) {
  const [category, setCategory] = useState("incidents");
  const [tokens, setTokens] = useState([]);
  const [revision, setRevision] = useState(0);
  const [archive, setArchive] = useState(null);
  const [error, setError] = useState(null);
  const remote = useRemote(
    "/integrations?category=" +
      category +
      (tokens.length ? "&page_token=" + encodeURIComponent(tokens.at(-1)) : ""),
    10000,
    revision,
  );
  const value = remote.data,
    services = remote.error ? null : value?.services,
    journal = value?.journal;
  const action = (title, description, method, path, body) =>
    run({
      title,
      description,
      action: async () => {
        await api(path, { method, body });
        setRevision((v) => v + 1);
      },
    });
  const inspect = async (key) => {
    try {
      setArchive(
        (await api("/integrations/archive?key=" + encodeURIComponent(key)))
          .data,
      );
      setError(null);
    } catch (e) {
      setError(e.message);
    }
  };
  if (remote.loading && !value)
    return (
      <Empty title="Reading local service observations">
        Checking the configured emulator and authoritative delivery journal.
      </Empty>
    );
  if (!value)
    return (
      <Panel title="Cloud Services">
        <p className="inline-error" role="alert">
          {remote.error || "Local service observations are unavailable"}
        </p>
      </Panel>
    );
  return (
    <div className="cloud-services">
      <div className="notice">
        <Icon name="cloud" />
        <span>
          <strong>Locally emulated AWS-compatible services.</strong> Floci
          complements Kubernetes and Prometheus. The queue consumer records
          notifications; the existing CloudOps engine owns recovery. No cloud
          account is connected.
        </span>
      </div>
      <div className="page-toolbar">
        <Badge
          tone={
            value.connected && !remote.error
              ? "success"
              : value.enabled
                ? "warning"
                : "neutral"
          }
        >
          {remote.error ? "Connection unavailable" : words(value.state)}
        </Badge>
        <div className="toolbar-actions">
          <button
            className="button secondary"
            onClick={() => setRevision((v) => v + 1)}
          >
            Refresh services
          </button>
          <button
            className="button secondary"
            disabled={busy || !value.configured}
            onClick={() =>
              action(
                value.enabled
                  ? "Pause local cloud integration?"
                  : "Enable local cloud integration?",
                "Archival and notifications are optional. Infrastructure detection and recovery continue independently.",
                "PUT",
                "/integrations/config",
                { enabled: !value.enabled, confirm: true },
              )
            }
          >
            {value.enabled ? "Pause integration" : "Enable integration"}
          </button>
        </div>
      </div>
      {(remote.error || !value.connected) && (
        <div className="connection-banner" role="alert">
          <Icon name="incidents" />
          <div>
            <strong>
              {value.enabled
                ? "Local cloud unavailable"
                : "Optional integration paused"}
            </strong>
            <span>
              {remote.error ||
                value.error ||
                "No cloud service data is claimed while this layer is disabled."}{" "}
              Core Kubernetes operations remain independent. Last successful
              worker cycle:{" "}
              {value.last_success_at
                ? date(value.last_success_at)
                : "not observed"}
              .
            </span>
          </div>
        </div>
      )}
      <div className="stats-grid">
        <Stat
          label="Floci connection"
          value={
            remote.error
              ? "Unavailable"
              : value.connected
                ? "Connected"
                : words(value.state)
          }
          detail="Pinned local emulator · no real AWS"
        />
        <Stat
          label="Archived delivery records"
          value={journal ? number(journal.outbox.delivered ?? 0, 0) : "—"}
          detail="SQLite-confirmed completed deliveries"
        />
        <Stat
          label="Pending delivery records"
          value={journal ? number(journal.outbox.pending ?? 0, 0) : "—"}
          detail="Durable retries survive an outage"
        />
        <Stat
          label="Processed notifications"
          value={number(journal?.processed, 0)}
          detail="Unique events · no queue-driven remediation"
        />
      </div>
      <Panel
        title="S3 archives"
        subtitle="Actual incidents, recovery actions, decisions and sanitized configuration"
        action={
          <Field label="Archive category">
            <select
              value={category}
              onChange={(e) => {
                setCategory(e.target.value);
                setTokens([]);
              }}
            >
              {[
                "incidents",
                "actions",
                "decisions",
                "events",
                "backups",
                "benchmarks",
                "all",
              ].map((c) => (
                <option key={c} value={c}>
                  {words(c)}
                </option>
              ))}
            </select>
          </Field>
        }
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Object key</th>
                <th>Bytes</th>
                <th>Stored · PKT</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {services?.s3.objects.map((o) => (
                <tr key={o.key}>
                  <td className="mono break">{o.key}</td>
                  <td>{number(o.size, 0)}</td>
                  <td className="nowrap">{date(o.modified_at)}</td>
                  <td>
                    {o.download_path && (!o.key.endsWith('.json') || o.size>131072) ? <a className="text-link" href={o.download_path} target="_blank" rel="noreferrer">Download artifact</a> :
                    <button
                      className="text-link"
                      onClick={() => inspect(o.key)}
                    >
                      Inspect archive
                    </button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!services ? (
            <Empty title="S3 observations unavailable" />
          ) : !services.s3.objects.length ? (
            <Empty
              title={
                category === "benchmarks"
                  ? "No benchmark artifacts yet"
                  : "No objects in this category"
              }
            >
              {category === "benchmarks"
                ? "Actual benchmark artifacts will be archived after Phase 10 experiments."
                : "Only successfully listed emulator objects appear here."}
            </Empty>
          ) : null}
        </div>
        <div className="form-footer">
          <small>
            Up to 40 actual objects per page
            {services?.s3.truncated ? " · more objects on the next page" : ""}.
            Configuration archives exclude credentials, environment variables
            and Secret objects.
          </small>
          <button
            className="button secondary"
            disabled={busy || !value.enabled}
            onClick={() =>
              action(
                "Archive current configuration?",
                "Queue a sanitized snapshot of actual policy and sample deployment settings. Its completed object appears after worker delivery.",
                "POST",
                "/integrations/backup",
                { confirm: true },
              )
            }
          >
            Archive configuration
          </button>
        </div>
        <div className="pagination">
          <small>Archive page {tokens.length + 1}</small>
          <div>
            <button
              className="button secondary compact"
              disabled={!tokens.length}
              onClick={() => setTokens((v) => v.slice(0, -1))}
            >
              Previous archives
            </button>
            <button
              className="button secondary compact"
              disabled={!services?.s3.next_token}
              onClick={() => setTokens((v) => [...v, services.s3.next_token])}
            >
              Next archives
            </button>
          </div>
        </div>
        {error && (
          <p className="inline-error" role="alert">
            {error}
          </p>
        )}
      </Panel>
      <div className="two-column">
        <Panel
          title="CloudWatch Logs"
          subtitle="Actual management records and bounded application log tails"
        >
          <div className="log-records">
            {services?.logs.events.map((e, i) => {
              let body;
              try {
                body = JSON.parse(e.message);
              } catch {
                body = { event_id: e.message };
              }
              return (
                <div className="event-row" key={e.eventId || i}>
                  <span className="event-dot" />
                  <div>
                    <strong>{words(body.kind || "Management event")}</strong>
                    <small className="mono break">{body.event_id}</small>
                    {body.record?.source === "kubernetes_pod_log" && (
                      <small className="break">
                        {body.record.namespace}/{body.record.pod}:{" "}
                        {body.record.message}
                      </small>
                    )}
                  </div>
                  <time>{date(new Date(e.timestamp).toISOString())}</time>
                </div>
              );
            })}
            {!services && <Empty title="Logs unavailable" />}
            {services?.logs.events.length === 0 && (
              <Empty title="No forwarded records yet" />
            )}
          </div>
          <p className="panel-note">
            Group: {services?.logs.group || "Unavailable"}. Delivery is at least
            once; event IDs identify retried log records. Latest 20 returned events.
          </p>
          {value.pod_logs?.error && <p className="inline-error">Application log tails unavailable: {value.pod_logs.error}</p>}
        </Panel>
        <Panel
          title="SQS notification consumer"
          subtitle="Actual queue observations and idempotent processing"
        >
          <div className="deployment-summary">
            <div>
              <small>Visible messages</small>
              <strong>
                {services
                  ? number(
                      Number(
                        services.sqs.attributes.ApproximateNumberOfMessages,
                      ),
                      0,
                    )
                  : "—"}
              </strong>
            </div>
            <div>
              <small>In flight</small>
              <strong>
                {services
                  ? number(
                      Number(
                        services.sqs.attributes
                          .ApproximateNumberOfMessagesNotVisible,
                      ),
                      0,
                    )
                  : "—"}
              </strong>
            </div>
            <div>
              <small>Dead-letter messages</small>
              <strong>
                {services
                  ? number(
                      Number(
                        services.sqs.dead_letter.ApproximateNumberOfMessages,
                      ),
                      0,
                    )
                  : "—"}
              </strong>
            </div>
          </div>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Event</th>
                  <th>Consumer outcome</th>
                  <th>Attempt</th>
                </tr>
              </thead>
              <tbody>
                {journal?.receipts.map((r) => (
                  <tr key={r.message_id}>
                    <td className="mono">
                      {r.event_id || "Invalid notification"}
                    </td>
                    <td>
                      <Badge
                        tone={
                          r.state.startsWith("failed")
                            ? "danger"
                            : r.state === "retrying"
                              ? "warning"
                              : "success"
                        }
                      >
                        {words(r.state)}
                      </Badge>
                    </td>
                    <td>{r.attempts}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {journal?.receipts.length === 0 && (
              <Empty title="No notification deliveries recorded" />
            )}
          </div>
        </Panel>
      </div>
      <Panel
        title="SNS notification activity"
        subtitle="Actual publish acknowledgements saved by the worker"
      >
        <p className="panel-note mono break">
          {services?.sns.topic || "Topic observations unavailable"}
        </p>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Event</th>
                <th>Publish message ID</th>
                <th>Acknowledged · PKT</th>
              </tr>
            </thead>
            <tbody>
              {journal?.notifications?.map((n) => (
                <tr key={n.event_id}>
                  <td className="mono">{n.event_id}</td>
                  <td className="mono break">{n.stages.sns.message_id}</td>
                  <td>{date(n.stages.sns.published_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {journal?.notifications?.length === 0 && (
            <Empty title="No incident notifications published yet" />
          )}
        </div>
      </Panel>
      <Panel
        title="Delivery failures"
        subtitle="Eight attempts maximum; failures stay explicit and can be requeued"
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Event</th>
                <th>Attempts</th>
                <th>Last error</th>
              </tr>
            </thead>
            <tbody>
              {journal?.failed.map((f) => (
                <tr key={f.event_id}>
                  <td className="mono">{f.event_id}</td>
                  <td>{f.attempts}</td>
                  <td>{f.last_error}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {journal?.failed.length === 0 && (
            <Empty title="No exhausted delivery attempts" />
          )}
        </div>
        <div className="form-footer">
          <small>
            Pending records retain stage checkpoints. Retrying a notification
            cannot create a recovery action.
          </small>
          <button
            className="button secondary"
            disabled={busy || !value.enabled || !journal?.failed.length}
            onClick={() =>
              action(
                "Retry failed archival?",
                "Requeue at most 100 failed records, preserving completed service checkpoints.",
                "POST",
                "/integrations/retry",
                { confirm: true },
              )
            }
          >
            Retry failed delivery
          </button>
        </div>
      </Panel>
      <AdvancedManagement run={run} busy={busy} />
      {archive && (
        <div className="drawer-backdrop" onClick={() => setArchive(null)}>
          <aside
            className="drawer"
            aria-label="Archive content"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="drawer-title">
              <h2>Retrieved archive</h2>
              <button
                className="icon-button"
                aria-label="Close archive content"
                onClick={() => setArchive(null)}
              >
                <Icon name="close" />
              </button>
            </div>
            <p className="mono break">{archive.key}</p>
            {archive.content?.record?.kind === "cloudops_configuration" && (
              <button
                className="button secondary"
                disabled={busy}
                onClick={() =>
                  action(
                    "Restore archived management settings?",
                    "Restore validated scaling, routing, healing and advanced policies from this deployment archive. Secrets and disk contents are outside this restore operation.",
                    "POST",
                    "/integrations/restore",
                    { key: archive.key, confirm: true },
                  )
                }
              >
                Restore management settings
              </button>
            )}
            <p className="panel-note break">SHA-256: {archive.sha256}</p>
            <pre>{JSON.stringify(archive.content, null, 2)}</pre>
          </aside>
        </div>
      )}
    </div>
  );
}
