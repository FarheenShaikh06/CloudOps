export const finite = (v) =>
  (typeof v === "number" || (typeof v === "string" && v.trim() !== "")) &&
  Number.isFinite(Number(v));
export const number = (v, digits = 1) =>
  finite(v)
    ? Number(v).toLocaleString("en-US", { maximumFractionDigits: digits })
    : "—";
export const milliseconds = (v) =>
  finite(v) ? `${number(Number(v) * 1000, 1)} ms` : "—";
export const memory = (v) =>
  finite(v) ? `${number(Number(v) / 1048576, 1)} MiB` : "—";
export const percent = (v) => (finite(v) ? `${number(v, 1)}%` : "—");
export const words = (v) =>
  String(v ?? "Unknown")
    .replaceAll("_", " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
export const time = (v) =>
  v
    ? new Intl.DateTimeFormat("en-GB", {
        timeZone: "Asia/Karachi",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      }).format(new Date(typeof v === "number" ? v * 1000 : v))
    : "—";
export const date = (v) =>
  v
    ? new Intl.DateTimeFormat("en-GB", {
        timeZone: "Asia/Karachi",
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      }).format(new Date(v))
    : "—";
export const totalUsage = (rows, key) =>
  rows?.length && rows.every((r) => r.usage?.available && finite(r.usage[key]))
    ? rows.reduce((sum, r) => sum + r.usage[key], 0)
    : null;
export function alignObserved(primary, secondary, maxAge = 20) {
  // An explicit gap ends the preceding observation even inside the age limit.
  const source = secondary
    .filter(([t]) => finite(t))
    .toSorted((a, b) => a[0] - b[0]);
  let i = -1;
  return [
    primary.map((p) => p[0]),
    primary.map((p) => (finite(p[1]) ? p[1] : null)),
    primary.map(([t]) => {
      while (i + 1 < source.length && source[i + 1][0] <= t) i++;
      return i >= 0 && t - source[i][0] <= maxAge && finite(source[i][1])
        ? source[i][1]
        : null;
    }),
  ];
}

export function trafficDuration(value) {
  const seconds = Number(value);
  return Number.isInteger(seconds) && seconds >= 5 && seconds <= 180
    ? seconds
    : null;
}

export function faultProgress(job) {
  if (job.status === "applied") return "Fault acknowledged. See incident verification.";
  if (job.status === "requested") return "Awaiting acknowledgement";
  return job.reason || "No acknowledgement recorded";
}

export function benchmarkEvents(events) {
  const groups = Array.isArray(events) ? { event: events } : events ?? {};
  return Object.entries(groups)
    .flatMap(([kind, values]) =>
      Array.isArray(values)
        ? values.map((event, index) => {
            const timestamp = event?.created_at || event?.data?.detected_at ||
              event?.detected_at || event?.at || event?.started_at;
            const stamp = Date.parse(timestamp);
            return {
              kind, index, event,
              timestamp: Number.isFinite(stamp) ? timestamp : null,
              order: Number.isFinite(stamp) ? stamp : Infinity,
            };
          })
        : [],
    )
    .sort((a, b) => a.order - b.order);
}
