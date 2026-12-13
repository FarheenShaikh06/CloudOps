let csrf = "";
export function setCsrf(value) {
  csrf = value ?? "";
}
export async function api(path, { method = "GET", body, signal } = {}) {
  const response = await fetch("/api/v1" + path, {
    method,
    credentials: "same-origin",
    signal,
    headers: {
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(method !== "GET" && csrf ? { "X-CloudOps-CSRF": csrf } : {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const value = await response.json();
  if (!response.ok) {
    const detail = Array.isArray(value.detail)
      ? value.detail
          .map((e) => `${e.loc?.slice(1).join(".")}: ${e.msg}`)
          .join("; ")
      : value.detail;
    const error = new Error(detail || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return value;
}
