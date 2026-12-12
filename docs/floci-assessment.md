# Floci compatibility assessment

Reviewed official documentation on 2026-12-13 PKT. **Architecturally suitable as an optional layer; locally unverified and not integrated.** No Floci container has been introduced in phase 1/2. Its published memory/startup claims are not laptop measurements.

| Capability | Official documentation | Required CloudOps contract | State |
| --- | --- | --- | --- |
| S3 | [S3 operations](https://floci.io/floci/services/s3/) lists bucket/object create, put/get/head/list/delete | Byte-equal result/archive roundtrip, restart durability and restore | Documented; runtime pending |
| Logs | [CloudWatch](https://floci.io/floci/services/cloudwatch/) lists CreateLogGroup, CreateLogStream, PutLogEvents, GetLogEvents, FilterLogEvents and retention | Exact structured event roundtrip, filters, timestamp/ordering errors and persistence | Documented; runtime pending |
| SNS | [SNS](https://floci.io/floci/services/sns/) describes topics, subscriptions and publication | Real local SNS → SQS delivery; unsubscribe and cleanup | Documented; runtime pending |
| SQS | [SQS](https://floci.io/floci/services/sqs/) describes create, send, receive, delete, visibility timeout and DLQ/redrive | Local URL enforcement, visibility retry, idempotency and poison-message path | Documented; runtime pending |
| Boto3 | [SDK setup](https://floci.io/floci/getting-started/aws-setup/) provides endpoint_url and dummy key example | Fail-closed explicit client; poisoned environment, redirects and absent endpoint tests | Design accepted; code deferred |
| Storage | [Storage modes](https://floci.io/floci/configuration/storage/) documents memory (default), persistent, hybrid and WAL | Persistent volume and restart readback; abrupt failure behavior measured | Must configure; not verified |

Use only required service contracts, not a general AWS compatibility claim. The service documentation explicitly includes gaps and simplified behavior. Pin the image digest and record SDK versions at the future contract-test milestone; do not pull `latest` into the project. Review [official source](https://github.com/floci-io/floci) and release notes for that pin. No Lambda, EKS, EC2 or cloud autoscaling emulation is needed; Kubernetes and the CloudOps controllers keep those responsibilities.

SNS notifications must terminate locally, preferably in SQS and the dashboard. No real SMS/email endpoints. Floci publishes some emulated service metrics; these must never be substituted for measured Kubernetes infrastructure telemetry. Benchmark exports come only from actual runs. Incident records first commit to SQLite, then enter an outbox; emulator downtime cannot disable remediation. S3 archives are not a substitute for verifying backup restore.

Security controls and integration order are mandatory in PROJECT_SPEC.md. Environment variables alone are insufficient to prevent external SDK calls. Enforce the final request destination and test endpoint/redirect handling. Docker socket access is unnecessary for this service set. NetworkPolicy enforcement must be verified before claiming egress isolation. Resource suitability must be remeasured with the complete core running.
