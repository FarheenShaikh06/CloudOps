"""Read-only Prometheus client with explicit missing/stale/non-finite states."""
from dataclasses import asdict, dataclass, field
import ipaddress
import math
import time
from urllib.parse import urlsplit

import httpx


@dataclass
class QueryResult:
    available: bool
    samples: list = field(default_factory=list)
    reason: str | None = None
    warnings: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


class PrometheusClient:
    def __init__(self, endpoint="http://127.0.0.1:18090", *, transport=None, timeout=5, clock=time.time):
        parsed = urlsplit(endpoint)
        host = parsed.hostname or ""
        local = host in {"localhost", "prometheus.cloudops-monitoring.svc", "prometheus.cloudops-monitoring.svc.cluster.local"}
        try:
            local = local or ipaddress.ip_address(host).is_loopback
        except ValueError:
            pass
        if not local or parsed.scheme not in {"http", "https"} or parsed.username or parsed.password or parsed.query:
            raise ValueError("Prometheus endpoint must explicitly identify the local project service or loopback")
        self.client = httpx.Client(base_url=endpoint.rstrip("/"), timeout=timeout, trust_env=False, transport=transport)
        self.clock = clock

    def close(self):
        self.client.close()

    def query(self, expression, *, max_age=30, at=None):
        try:
            params = {"query": expression}
            if at is not None:
                params["time"] = at
            response = self.client.get("/api/v1/query", params=params)
            response.raise_for_status()
            body = response.json()
            if body.get("status") != "success" or body.get("data", {}).get("resultType") != "vector":
                return QueryResult(False, reason="query_error_or_non_vector")
            samples, rejected = [], []
            for row in body["data"]["result"]:
                timestamp, raw = row["value"]
                value, age = float(raw), self.clock() - float(timestamp)
                if age > max_age or age < -5:
                    rejected.append("stale_or_future")
                elif not math.isfinite(value):
                    rejected.append("non_finite_no_observations")
                else:
                    samples.append({"labels": row["metric"], "value": value, "timestamp": float(timestamp)})
            # Never conceal partial source failure behind a successful aggregate.
            if rejected:
                return QueryResult(False, samples, reason=",".join(sorted(set(rejected))), warnings=body.get("warnings", []))
            return QueryResult(bool(samples), samples, reason=None if samples else "no_fresh_samples", warnings=body.get("warnings", []))
        except httpx.HTTPError:
            return QueryResult(False, reason="transport_or_http_error")
        except (ValueError, KeyError, TypeError):
            return QueryResult(False, reason="invalid_response")

    def targets(self):
        response = self.client.get("/api/v1/targets", params={"state": "active"})
        response.raise_for_status()
        return response.json()["data"]["activeTargets"]

    def range_query(self, expression, *, minutes=15, step=15):
        if not 1 <= minutes <= 120 or not 5 <= step <= 60 or minutes*60/step > 1440:
            raise ValueError("Historical query exceeds local bounds")
        end = self.clock()
        try:
            reply = self.client.get("/api/v1/query_range", params={"query": expression, "start": end-minutes*60,
                "end": end, "step": step, "limit": 20, "timeout": "3s"})
            reply.raise_for_status()
            body = reply.json()
            if body.get("status") != "success" or body.get("data", {}).get("resultType") != "matrix":
                return {"available": False, "series": [], "reason": "historical_query_error"}
            series = [{"labels": row["metric"], "values": [[float(t), float(v) if math.isfinite(float(v)) else None] for t,v in row["values"]]}
                      for row in body["data"]["result"]]
            available = any(any(v is not None for _,v in row["values"]) for row in series)
            return {"available": available, "series": series,
                    "reason": None if available else "no_finite_recorded_samples", "start": end-minutes*60, "end": end, "step": step}
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return {"available": False, "series": [], "reason": "historical_source_unavailable"}

    def application(self, expected_pods=None):
        group = "namespace,pod,node"
        healthy = '(up{job="cloudops-app"} == 1) and on(namespace,pod) ((time()-timestamp(up{job="cloudops-app"})) < 20)'
        total = 'cloudops_requests_total{job="cloudops-app"}'
        counter = lambda metric: f"sum by({group})({metric})"
        rate = lambda metric: f"sum by({group})(rate({metric}[1m]))"
        # Conservation of requests gives cumulative arrivals without changing the
        # working application's instrumentation: arrivals = completions + in-flight.
        # Apply rate to this monotonic sum, not deriv to a noisy active gauge.
        active = counter('cloudops_active_requests{job="cloudops-app"}')
        arrivals = f"({counter(total)} + on(namespace,pod,node) {active})"
        expressions = {
            "requests_total": counter(total),
            "requests_per_second": rate(total),
            "incoming_requests_total_observed": arrivals,
            "incoming_requests_per_second": f"rate(({arrivals})[1m:5s])",
            "successful_requests_total": counter('cloudops_requests_total{job="cloudops-app",status=~"2..|3.."}'),
            "failed_requests_total": counter('cloudops_requests_total{job="cloudops-app",status=~"4..|5.."}'),
            "average_latency_seconds": rate('cloudops_request_duration_seconds_sum{job="cloudops-app"}') + "/" + rate('cloudops_request_duration_seconds_count{job="cloudops-app"}'),
            "p95_latency_seconds": 'histogram_quantile(0.95, sum by(namespace,pod,node,le)(rate(cloudops_request_duration_seconds_bucket{job="cloudops-app"}[1m])))',
            "active_requests": active,
            "active_requests_peak_1m": f'sum by({group})(max_over_time(cloudops_active_requests{{job="cloudops-app"}}[1m]))',
        }
        results = {name: self.query(f"({expression}) and on(namespace,pod) ({healthy})").to_dict() for name, expression in expressions.items()}
        results["source_health"] = self.query('up{job="cloudops-app"}').to_dict()
        expected = set(expected_pods) if expected_pods is not None else {
            s["labels"]["pod"] for s in results["source_health"]["samples"] if "pod" in s["labels"]}
        for name, result in results.items():
            if name == "source_health":
                continue
            present = {s["labels"].get("pod") for s in result["samples"]}
            missing = sorted(expected - present)
            if missing:
                result.update(available=False, reason=result["reason"] or "missing_or_unhealthy_pods", missing_pods=missing)
        return results

    def resources(self):
        gate = '(up{job="kubelet-resource"} == 1) and on(node) ((time()-timestamp(up{job="kubelet-resource"})) < 40)'
        expressions = {
            "node_cpu_cores": ('rate(node_cpu_usage_seconds_total{job="kubelet-resource"}[1m])', 'node_cpu_usage_seconds_total{job="kubelet-resource"}', "node"),
            "node_memory_working_set_bytes": ('node_memory_working_set_bytes{job="kubelet-resource"}', 'node_memory_working_set_bytes{job="kubelet-resource"}', "node"),
            "pod_cpu_cores": ('sum by(node,namespace,pod)(rate(pod_cpu_usage_seconds_total{job="kubelet-resource",namespace="cloudops"}[1m]))',
                              'pod_cpu_usage_seconds_total{job="kubelet-resource",namespace="cloudops"}', "node,namespace,pod"),
            "pod_memory_working_set_bytes": ('sum by(node,namespace,pod)(pod_memory_working_set_bytes{job="kubelet-resource",namespace="cloudops"})',
                                             'pod_memory_working_set_bytes{job="kubelet-resource",namespace="cloudops"}', "node,namespace,pod"),
        }
        return {name: self.query(f"({expression}) and on(node) ({gate}) and on({labels}) ((time()-timestamp({source})) < 45)",
                                 max_age=45).to_dict() for name, (expression, source, labels) in expressions.items()}
