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
