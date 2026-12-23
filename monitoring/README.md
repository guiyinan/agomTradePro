# Monitoring Configuration

AgomTradePro Prometheus monitoring and alerting configuration.

## Files

- `prometheus.yml` - Prometheus server configuration
- `alerts.yml` - Alert rules for AgomTradePro
- `README.md` - This file

## Alert Rules

### Critical Alerts

| Alert | Trigger | Description |
|-------|---------|-------------|
| `High5xxRate` | 5xx rate > 5% for 2min | High server error rate |
| `AuditWriteFailure` | Any audit write failures | Audit logging is broken |
| `DatabaseConnectionPoolExhausted` | Pool usage > 90% | Database connections exhausted |
| `RedisConnectionFailure` | Redis down for 1min | Redis not responding |

### Warning Alerts

| Alert | Trigger | Description |
|-------|---------|-------------|
| `CeleryTaskBacklog` | > 100 pending tasks | Celery tasks backing up |
| `HighAPILatency` | P95 latency > 1s | Slow API responses |
| `DataCollectionFailure` | Failure rate > 10% | Data collection issues |
| `QlibInferenceFailure` | Failure rate > 5% | Qlib inference problems |
| `DiskSpaceLow` | < 10% free disk | Running out of disk space |

## Audit checks

The VPS job scrapes Daphne at `web:8000/metrics/` every 30 seconds.
A rejected operation log increments the shared `audit_write_total` failure counter once.
The timestamp covers a first failure with no earlier counter sample. Both paths
produce one critical alert after one minute, with a five-minute observation window.
Successful writes do not reset the failure history. Worker-local counters are outside this job.

Read the seven `system_audit_outbox_*` backlog gauges only with
`system_audit_outbox_projection_success{owner="audit"} == 1` at the same scrape.
Failure removes the seven samples and sets the flag to zero. A zero or absent
flag for one minute raises `AuditOutboxProjectionFailure`. Verify that the new
exporter is serving the flag before switching rules. A failed scrape also needs
target health checks. Projection status alone says nothing about backlog size.

`AuditOutboxDeliveryFailure` fires after one minute of failed rows with a
healthy projection on the same target. It covers outstanding failures even
when another stream progresses. Inspect the task outcome, reason and
`unresolved_failed` alongside the ledger, outbox and durable receipts.
The gauge can clear during a claim. Confirm receipt integrity on a subsequent
poll before closing an incident. A missing receipt on a delivered row is a
dispatcher reconciliation failure and may leave the failed gauge at zero.

`AuditOutboxClaimExpired` fires after one minute with expired claims, even
when other streams are advancing. Check the claim deadline and worker state.
Reconcile each event with its durable receipt before allowing recovery.

`AuditOutboxDispatchStalled` fires when due work remains and the delivered
count shows no change for ten minutes. This allows two default 300-second
dispatch cycles. Review the alert window before changing the Beat interval.
Each evaluation looks back 90 seconds for a change in the delivered gauge.
Any change, including a drop after maintenance, resets the timer. Scheduled
future work alone cannot trigger it. Check Beat, workers and stream order.

Both rules require a successful scrape and a valid projection on the same
target. They report only the audit owner. A cleared alert can also mean
lost observations. Confirm healthy samples and matching receipts before
closing the incident. Neither alert authorizes a replay.

Run `promtool check rules monitoring/alerts.yml` and
`promtool test rules monitoring/audit.rules.test.yml` from the repository root.

### Optional audit notifications on the VPS

The VPS configuration starts with no notification target. Prometheus can show
a firing alert even when no one can receive it. The standalone
`monitoring/prometheus.yml` uses different settings. Check the running VPS
instance before relying on notifications.

1. Verify the deployed exporter, the five audit rules and the matching
   projection flag. Obtain approval for the actual recipient and test window.
   Provision an Alertmanager v2 listener or a trusted local relay in the
   Prometheus network namespace. Bind it to `127.0.0.1:9093`. A sibling
   container on the same bridge has a different loopback interface.
   Keep the listener private and keep delivery credentials at the receiver.
2. Mount a host-controlled, read-only discovery file at
   `/etc/prometheus/audit-receiver-local.json` in the Prometheus container.
   Include the mount when recreating that container. The minimal file is
   `[{"targets":["127.0.0.1:9093"]}]`. The route accepts only this address,
   resets the scheme and path to `http` and `/api/v2/alerts`, and rejects
   redirects. Its filter applies only to this receiver. The stock Compose
   setup supplies neither the listener nor the file.
3. Check the active target from inside the container through
   `/api/v1/alertmanagers`. Expect exactly one matching URL when enabled.
   With no matching file, `promtool check config` warns about the discovery
   pattern and no notifications are sent. A missing target during an
   intended activation is a failed check.
4. Verify an approved fault and recovery against the same release. Match the
   firing and resolved fingerprints with a durable receiving record and
   a human acknowledgement. Check for retries, gaps and duplicate
   notifications. Record the relevant event and receipt identities separately.
   If the projection fails, delivery, expired-claim and stall alerts can
   resolve before the one-minute projection warning fires. Keep the incident
   open through that gap. Require a fresh successful projection on the same
   target and a new outbox and receipt reconciliation before closing it.
   The Task Monitor channel and Prometheus evaluate different signals.
   An HTTP success or a console log alone cannot establish receipt.
5. Before rollback, reconcile open incidents and keep the receiver available
   for outstanding resolutions. With a read-only file mount, set the host
   file contents to `[]` in place or remove the mount on recreation. Check
   for zero active and dropped targets after refresh. Restore matching rules
   before reverting the exporter. Removing a target does not resolve an incident.

## Quick Start

### 1. Install Prometheus

```bash
# Linux/macOS
wget https://github.com/prometheus/prometheus/releases/download/v2.45.0/prometheus-2.45.0.linux-amd64.tar.gz
tar xvfz prometheus-2.45.0.linux-amd64.tar.gz
cd prometheus-2.45.0.linux-amd64
```

### 2. Start Prometheus

```bash
./prometheus --config.file=/path/to/agomTradePro/monitoring/prometheus.yml
```

### 3. Access UI

- Prometheus UI: http://localhost:9090
- AlertManager: http://localhost:9093

## Verify Configuration

```bash
python scripts/check_alerts.py -v
```

## Metrics Exporters

Django app exposes metrics at `/metrics` endpoint using `django-prometheus`.

Required exporters:
- `django-prometheus` - Django metrics
- `celery-exporter` (port 9540) - Celery metrics
- `postgres_exporter` (port 9187) - PostgreSQL metrics
- `redis_exporter` (port 9121) - Redis metrics
- `node_exporter` (port 9100) - System metrics
