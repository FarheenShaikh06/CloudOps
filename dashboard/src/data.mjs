export const finite = (v) =>
  v !== null && v !== undefined && Number.isFinite(Number(v));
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
  const source = secondary
    .filter(([t, v]) => finite(t) && finite(v))
    .toSorted((a, b) => a[0] - b[0]);
  let i = -1;
  return [
    primary.map((p) => p[0]),
    primary.map((p) => (finite(p[1]) ? p[1] : null)),
    primary.map(([t]) => {
      while (i + 1 < source.length && source[i + 1][0] <= t) i++;
      return i >= 0 && t - source[i][0] <= maxAge ? source[i][1] : null;
    }),
  ];
}
