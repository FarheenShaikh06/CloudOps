# Floci compatibility and operation

Official documentation, release and pinned source were reviewed on 13–14 December 2026 PKT. Floci is an optional local service layer; Kubernetes, Prometheus and the custom engines remain authoritative. The runtime passed 14 service contracts, 15 integration checks and 13 final advanced-management checks. These are the tested contracts, not a claim of complete AWS compatibility.

Pinned release: [Floci 2.6.0](https://github.com/floci-io/floci/releases/tag/2.6.0), Linux/AMD64 image `floci/floci:2.6.0@sha256:a65fabf970a29acbb207df43153335c3b8eb6bd44bd524f2b7758ca3b7c51f2f`. The script derives local alias `cloudops-floci:2.6.0` from that source because digest-only OCI export lacked a CRI RepoTag. `imagePullPolicy: Never` prevents registry fallback. Boto3/Botocore are pinned to 1.44.23 in requirements-floci.lock.txt.

| Service | Official documentation | Actual local verification |
| --- | --- | --- |
| S3 | [S3 operations](https://floci.io/floci/services/s3/) | Bucket create/list, object put/head/get/list/delete, exact bytes/hash, restart persistence; actual incident/configuration retrieval and paginated archive listing |
| CloudWatch Logs | [CloudWatch operations](https://floci.io/floci/services/cloudwatch/) | Group/stream creation, retention, put/get/filter, exact content and restart persistence; actual management events and bounded application log tails |
| SNS | [SNS operations](https://floci.io/floci/services/sns/) | Topic/subscription creation, raw SNS→local SQS delivery, message equality, restart persistence and contract-owned cleanup |
| SQS | [SQS operations](https://floci.io/floci/services/sqs/) | Send/receive/delete, visibility retry, persistent in-flight message, duplicate-safe consumer and actual poison-message DLQ transfer |
| Storage | [Storage modes](https://floci.io/floci/configuration/storage/) | Persistent /data PVC; objects, logs, messages and subscriptions read back after replacing the Floci pod |

Only S3, SQS, SNS and cloudwatchlogs are enabled from the pinned source configuration. Service-link environment injection is disabled and FLOCI_PORT is explicit; otherwise Kubernetes injected a tcp:// value into the port setting. No Docker socket, cloud account or public cloud endpoint is used.

The resource gate measured Windows physical RAM and actual shared Docker-VM MemAvailable before deployment. It requires 384MiB host and 512MiB VM headroom. The Phase 9 baseline requested 16 MiB/20m and used a 64 MiB/300m cap, with about 42–47 MiB observed. During Phase 10, reopening persisted data hit the 64 MiB cap. The active cap is 128 MiB/300m, with 93 MiB observed after the recovery. See evidence/phase10-restart-health-verified.json. Its PVC requests 256Mi; local-path requests are not disk quotas. Monitor host disk and archive growth. The three existing nodes and core components were preserved.

## SDK boundary

cloudops/local_cloud.py accepts exactly `http://floci.cloudops-services.svc.cluster.local:4566` or test tunnel `http://127.0.0.1:18666`. It passes literal test/test credentials and region, overrides profile/config/credential files, disables metadata discovery/proxies, uses path-style S3, bounds timeouts/retries and checks the destination before every request. Redirects, arbitrary private/external hosts, external queue URLs, phone/SMS targets and nonlocal subscriptions fail closed. Poisoned AWS profile/environment and redirect tests passed. See [SDK setup](https://floci.io/floci/getting-started/aws-setup/).

Default kindnet does not establish NetworkPolicy enforcement. This is a tested SDK boundary, not an egress firewall. Application code must use the guarded client; do not instantiate default Boto3 clients.

## Integration and failure isolation

SQLite transactions capture incident/action/event/meaningful decision writes in an outbox. The optional worker checkpoints S3, Logs and SNS acknowledgements separately. Deterministic S3 keys avoid multiple object identities; Logs/SNS remain at least once across a crash between acknowledgement and checkpoint. Event IDs support consumer deduplication. New incidents and critical alerts notify SNS; SQS validates payloads against the authoritative outbox, records processing once, then acknowledges. It never invokes remediation. Existing Lease-protected recovery remains the only custom recovery owner.

Delivery stops after eight failed attempts; explicit failures can be requeued. Poison messages use three receives then the DLQ. Consumer receipts describe the last attempted outcome: `failed_awaiting_dlq` can remain after a disposable test message reached the DLQ and was removed. Queue counts are separate current observations. Delivered routine outbox rows are pruned to 2,000; notification identities remain for the seven-day queue retention window. Pending/failed records are retained.

An actual emulator outage was tested during real traffic and bounded unhealthy-pod recovery. SQLite retained pending notifications; core recovery continued, then S3/Logs/SNS/SQS caught up after Floci resumed. Duplicate notifications produced no second processing or recovery action. The dashboard exposes real connection/queue/acknowledgement/archive data, optional pause/resume, paginated inspection, sanitized backup/restore and delivery retry.

Management events retain original timestamps and incident/correlation identities. Application logs are bounded: every 30 seconds, tail at most 30 lines/16KiB per currently owned running sample pod, omit health/metrics chatter, retain at most five meaningful new lines per pod and cap message length. Actual namespace, pod, UID, container, correlation and timestamp accompany each line. This is not a complete application log stream; read errors are surfaced separately. Manager RBAC adds only cloudops pods/log GET.

## Limits and scope

- Floci accepted unordered PutLogEvents input in the actual contract. CloudOps sends one event per call and retains source timestamps in JSON; AWS ordering/error equivalence is not claimed.
- Backups exclude environment variables, Secrets, credentials and volume contents. Restore validates the same deployment UID and management policies: scaling, routing, healing and advanced settings. Captured image/resources/probes are descriptive metadata. Full disk/PVC or arbitrary manifest restoration is outside this operation; verified-template rollback is a separate guarded action.
- Configuration changes are archived by content hash automatically and on request. Incidents, recovery actions, meaningful scaling decisions and events are archived automatically. Phase 10 will supply actual CSV/JSON benchmark exports and connect their upload/viewing workflow; no benchmark artifacts exist yet.
- One laptop/VM, singleton emulator/manager/router and local SQLite/PVCs do not provide physical-host availability or off-machine backup.

Evidence: phase9-floci-contracts.json, phase9-cloud-integration.json, phase9-advanced-verification.json and Phase 9 browser/integrated/regression evidence. Initial failures are preserved separately. See [operations](operations.md) for launch, optional pause and stop instructions.
