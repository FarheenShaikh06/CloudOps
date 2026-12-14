import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import { Badge, Empty, Field, Panel, useRemote } from "./components.jsx";
import { date, memory, number, percent } from "./data.mjs";

const fields = [
  ["rollback_after_seconds", "Rollout observation (seconds)", 45, 180],
  ["rollback_cooldown_seconds", "Rollback cooldown (seconds)", 300, 1800],
  ["critical_after_seconds", "Critical escalation (seconds)", 60, 600],
  ["heal_attempts_per_incident", "Remediation attempts / incident", 1, 2],
  ["heal_attempts_per_deployment", "Remediation attempts / 10 minutes", 1, 4],
  ["heal_cooldown_seconds", "Remediation cooldown (seconds)", 30, 120],
];

export function AdvancedManagement({ run, busy }) {
  const [revision, setRevision] = useState(0),
    [policy, setPolicy] = useState(null),
    [dirty, setDirty] = useState(false);
  const remote = useRemote("/advanced", 10000, revision);
  useEffect(() => {
    if (remote.data?.policy && !dirty) setPolicy(remote.data.policy);
  }, [remote.data, dirty]);
  const data = remote.data;
  if (!data || !policy)
    return (
      <Panel title="Advanced management">
        <Empty
          title={
            remote.error || "Reading verified revisions and management policies"
          }
        />
      </Panel>
    );
  return (
    <>
      <Panel
        title="Recovery and rollback policies"
        subtitle="One authoritative engine · bounded actions · verified outcomes"
        action={
          <Badge tone={data.policy.rollback_enabled ? "blue" : "neutral"}>
            {data.policy.rollback_enabled
              ? "Rollback enabled"
              : "Rollback opt-in"}
          </Badge>
        }
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            run({
              title: "Apply advanced management policy?",
              description:
                "Update bounded remediation, critical escalation and verified-revision rollback settings. Intentional testing rollouts are excluded from rollback.",
              action: async () => {
                await api("/advanced/policy", { method: "PUT", body: policy });
                setDirty(false);
                setRevision((v) => v + 1);
              },
            });
          }}
        >
          <div className="form-grid">
            <Field label="Enable verified-revision rollback">
              <input
                type="checkbox"
                checked={policy.rollback_enabled}
                onChange={(e) => {
                  setPolicy({ ...policy, rollback_enabled: e.target.checked });
                  setDirty(true);
                }}
              />
            </Field>
            {fields.map(([key, label, min, max]) => (
              <Field label={label} key={key}>
                <input
                  type="number"
                  min={min}
                  max={max}
                  step="1"
                  required
                  value={policy[key]}
                  onChange={(e) => {
                    setPolicy({ ...policy, [key]: Number(e.target.value) });
                    setDirty(true);
                  }}
                />
              </Field>
            ))}
          </div>
          <div className="form-footer">
            <small>
              Rollback requires a previously verified template, its owned
              ReplicaSet, unchanged deployment identity and a current Lease.
              Verification must succeed before recovery is recorded.
            </small>
            <button className="button" disabled={busy || !dirty}>
              Apply management policy
            </button>
          </div>
        </form>
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Verified revision</th>
                <th>Template digest</th>
                <th>Observed replicas</th>
                <th>Verified · PKT</th>
              </tr>
            </thead>
            <tbody>
              {data.verified_revisions.map((r) => (
                <tr key={r.digest}>
                  <td>{r.revision || "Not reported"}</td>
                  <td className="mono">{r.digest.slice(0, 20)}…</td>
                  <td>{r.replicas}</td>
                  <td>{date(r.verified_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!data.verified_revisions.length && (
            <Empty title="No verified rollback target yet">
              Two complete healthy observations are required. Testing templates
              are excluded.
            </Empty>
          )}
        </div>
        {data.last_rollback && (
          <p className="panel-note">
            Last submitted rollback: action {data.last_rollback.action_id} at{" "}
            {date(data.last_rollback.at)}. The incident timeline contains its
            actual verification outcome.
          </p>
        )}
      </Panel>
      <Panel
        title="Application resource efficiency"
        subtitle="Measured use compared with actual requests and limits"
      >
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Pod</th>
                <th>CPU use / request / limit</th>
                <th>CPU request utilization</th>
                <th>Memory use / request / limit</th>
                <th>Memory request utilization</th>
              </tr>
            </thead>
            <tbody>
              {data.efficiency.pods.map((p) => (
                <tr key={p.pod}>
                  <td className="mono">{p.pod}</td>
                  <td>
                    {number(p.cpu_cores == null ? null : p.cpu_cores * 1000)} /{" "}
                    {number(
                      p.cpu_request_cores == null
                        ? null
                        : p.cpu_request_cores * 1000,
                    )}{" "}
                    /{" "}
                    {number(
                      p.cpu_limit_cores == null
                        ? null
                        : p.cpu_limit_cores * 1000,
                    )}{" "}
                    mCPU
                  </td>
                  <td>{percent(p.cpu_request_utilization_percent)}</td>
                  <td>
                    {memory(p.memory_bytes)} / {memory(p.memory_request_bytes)}{" "}
                    / {memory(p.memory_limit_bytes)}
                  </td>
                  <td>{percent(p.memory_request_utilization_percent)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="panel-note">{data.efficiency.note}</p>
        {!remote.available && (
          <p className="inline-error">
            Some source observations are missing or stale; unavailable values
            remain blank.
          </p>
        )}
      </Panel>
    </>
  );
}
