# AgomTradePro VPS Bundle Deployment Guide

## 1. Scope

This guide covers the new bundle-based deployment flow:

1. Build Docker images locally.
2. Export Docker images as tar files.
3. Optionally export local SQLite and Redis data.
4. Pack all deployment artifacts into one bundle.
5. Upload bundle to Linux VPS and deploy interactively.

Target scripts:

- `scripts/package-for-vps.ps1`
- `scripts/deploy-on-vps.sh`
- `scripts/deploy-on-vps.ps1`

---

## 2. Prerequisites

### Local machine (Windows + PowerShell)

1. Docker Desktop installed and running.
2. Project repo up to date.
3. Local `db.sqlite3` and optional Redis running in Docker containers.
4. PowerShell 7 recommended (`pwsh`).

### Linux VPS

1. Docker Engine installed.
2. Docker Compose plugin available (`docker compose`).
3. SSH access with permissions to manage Docker.
4. Open ports (host side):
   - `CADDY_HTTP_PORT` (default `80` for domain deployments, `8000` only for temporary IP access)
   - `CADDY_HTTPS_PORT` (default `443`, optional if you do not configure a domain)

---

## 3. Build Bundle on Local Machine

Platform: Windows PowerShell

Run from project root:

```powershell
pwsh ./scripts/package-for-vps.ps1
```

Optional example (explicit container names):

```powershell
pwsh ./scripts/package-for-vps.ps1 `
  -Tag 20260208 `
  -IncludeSqliteData `
  -RedisContainer agomtradepro_redis
```

Wheel cache options:

```powershell
# 强制刷新 Linux wheel 缓存
pwsh ./scripts/package-for-vps.ps1 -RefreshWheelCache
```

What this script does:

1. Builds production image with `docker/Dockerfile.prod`.
2. Installs production-only Python dependencies from `requirements-prod.txt`.
   - Microsoft Qlib is installed separately as the `pyqlib` PyPI distribution.
   - Do not install `qlib`; that is a different package and does not provide `qlib.data`.
   - The production Dockerfile verifies `metadata.distribution("pyqlib")` and `import qlib.data` during build.
   - Daily scoped Alpha inference refreshes Qlib data for the union of all active portfolio scopes before queueing per-portfolio predictions. Use `portfolio_limit=0` to cover every active portfolio.
   - The production Celery worker must consume `celery,qlib_infer,qlib_train`; Qlib prediction tasks are routed to `qlib_infer`.
3. Pulls dependency images (`redis`, `caddy`, `rsshub`).
4. Saves images to tar files.
5. Optionally copies local `db.sqlite3` to `backups/db.sqlite3` (default: No).
   - For upgrades on a VPS that already has data, you usually want **No** (keep the existing `sqlite_data` volume).
   - Only include SQLite when you explicitly want to overwrite/seed the VPS database.
6. Optionally exports Redis snapshot `backups/dump.rdb` (default: No; explicit container required).
7. Copies deployment templates and scripts.
8. Creates a final bundle tar.gz in `dist/`.

Output example:

- `dist/agomtradepro-vps-bundle-20260208153000.tar.gz`

Bundle verification:

```powershell
pwsh ./scripts/verify-vps-bundle.ps1 -Bundle ./dist/agomtradepro-vps-bundle-20260208153000.tar.gz -NoDockerLoad
```

---

## 4. Upload Bundle to VPS

Platform: cross-platform shell from local machine

Use SCP (example):

```bash
scp dist/agomtradepro-vps-bundle-20260208153000.tar.gz user@your-vps:/tmp/
```

---

## 5. Deploy on Linux VPS (Recommended)

Platform: Linux VPS shell

SSH to VPS:

```bash
ssh user@your-vps
```

Run deployment script directly from repo or extracted bundle scripts:

```bash
bash ./scripts/deploy-on-vps.sh --bundle /tmp/agomtradepro-vps-bundle-20260208153000.tar.gz
```

The deploy flow now automatically publishes `config/tui/published/tui_operation_graph.published.json` into the runtime DB registry after `migrate` succeeds. When the compacted published payload is unchanged, the publish step returns `noop` and does not create an extra `terminal_tui_metadata_registry` history row.

The script supports interactive actions:

1. `fresh` - first-time deployment.
2. `upgrade` - upgrade app with existing volumes.
3. `restore-only` - restore DB/cache without full restart flow.
4. `status` - show compose status.
5. `logs` - tail logs.

Default deployment root:

- `/opt/agomtradepro`

### 5.1 Remote-build safety and disk guard

Before either source-upload or Git-clone Docker builds, and before any remote deployment operation (including prebuilt-image deployment), `scripts/remote_build_deploy_vps.py` checks the target Docker context and daemon endpoint and verifies the Engine is at least 29.3.2. Engine versions 29.3.0 and 29.3.1 are rejected before the release directory is replaced, Compose is queried, or a build starts. Deploy-only operations use `REHEARSAL_DOCKER_ENGINE_PREFLIGHT_FAILED` without printing version or endpoint details. The build preflight also requires a Docker client from 29.3.2 up to, but not including, 30.0.0; failures use `REHEARSAL_DOCKER_BUILDER_PREFLIGHT_FAILED`.

The governed S6 build explicitly runs `DOCKER_BUILDKIT=0 docker --context default build`, confirms the legacy-builder output markers, and has no BuildKit default attempt or fallback retry. This avoids the affected integrated BuildKit path and also requires a Docker Engine version containing the upstream panic fix. The CLI ceiling keeps the deprecated legacy builder available; move to a separately governed builder before upgrading the Docker CLI to 30.0.0.

The production panic stack matches [Moby issue #52257](https://github.com/moby/moby/issues/52257); [Moby PR #52230](https://github.com/moby/moby/pull/52230) updates the bundled BuildKit version. Docker documents `DOCKER_BUILDKIT=0` as the explicit legacy-builder opt-out in its [deprecation guidance](https://docs.docker.com/engine/deprecated/).

After the preflight, the script removes only unused `agomtradepro-web:*` images. Images referenced by any running or stopped container are retained, and the guard does not prune volumes, other repositories, or global Docker resources.

After that project-scoped cleanup, the build requires at least 12 GiB free under `/var/lib/docker`. Insufficient capacity fails before `docker build`, leaving the current containers and data volumes untouched. Inspect `df -h /var/lib/docker` and `docker system df` before any separately authorized global cleanup.

---

## 6. PowerShell Deployment on Linux (Optional)

If your VPS has PowerShell 7:

```powershell
pwsh ./scripts/deploy-on-vps.ps1 -Bundle /tmp/agomtradepro-vps-bundle-20260208153000.tar.gz
```

---

## 7. Domain and HTTPS

1. If `DOMAIN` is set in `deploy/.env`, Caddy uses domain mode and should be exposed on host `80/443` so it can issue HTTPS certs normally.
2. If `DOMAIN` is empty, Caddy uses HTTP on container `:80`, and the **host port** is controlled by `CADDY_HTTP_PORT` in `deploy/.env` (typically `8000` for temporary IP-only access).
3. `scripts/remote_build_deploy_vps.py` now preserves the existing remote `DOMAIN`, `ALLOWED_HOSTS`, and Caddy port mapping unless you explicitly override them on the next deploy.

Template source:

- `docker/Caddyfile.template`

Rendered file at deploy time:

- `docker/Caddyfile`

---

## 7.1 Self-hosted RSSHub (4G-friendly)

The VPS stack supports built-in RSSHub service (`rsshub` container).

Set in `deploy/.env`:

```env
ENABLE_RSSHUB=true
```

Then configure RSSHub global base URL in your app data to:

```text
http://rsshub:1200
```

After deployment, initialize the verified policy and market news routes from
inside the web container:

```bash
docker compose exec web python manage.py init_authoritative_rss_sources --base-url http://rsshub:1200
```

This command enables global RSSHub config, upserts the authoritative government,
exchange, and market-news routes, and disables legacy non-investment/default
sources such as IT之家, V2EX, 少数派, and the currently non-parseable 金十快讯 feed.

Why this value:

1. It is container-internal networking.
2. It avoids public RSSHub rate limits.
3. It does not require exposing RSSHub to public internet.

---

## 7.2 4G VPS Memory Recommendations

Recommended `deploy/.env` values:

```env
ENABLE_CELERY=true
ENABLE_RSSHUB=true
GUNICORN_WORKERS=2
REDIS_MAXMEMORY=256mb
```

Operational advice:

1. Keep Celery enabled for normal operation so `/api/ready/` can verify worker
   availability and scheduled jobs continue to run.
2. Disable Celery only for an explicit low-memory maintenance window:
   - set `ENABLE_CELERY=false`
   - rerun deployment action `upgrade`
   - expect `/api/ready/` to report Celery as unavailable while workers are off.
3. Add swap (for example 2G) to reduce OOM risk during spikes.

---

## 8. Runtime Configuration

### Research definition contracts

Before accepting a version matching `v1-[0-9a-f]{64}`, reconcile Config Center definitions
with `initialize_runtime_definitions` and use its governed profile and snapshot activation
workflow. The public typed JSON key `research.evidence.definition_contracts` maps each
exact version to its full declaration, including the display contract. Keep secrets out of
this public projection. The [Evidence plan](../plans/evidence-governance-and-decision-hard-gate-remediation-plan-2026-08-12.md)
contains the first declaration and canonical encoding. Reconciliation supplies metadata only.

Missing configuration blocks these submissions. Verify a matching snapshot in the target
environment, then check the server deadline and replay identity. Keep the existing staff
and independent reviewer controls. Removing an entry blocks new submissions and replays.
Revoke any existing access separately. Before reverting to a release that accepts a client
deadline for these versions, suspend the affected submission and approval paths.

For an explicitly authorized registration-only exception, put
`research.evidence.owner_registrations` in the same governed snapshot as the catalog.
The public JSON object maps the exact catalog version to five fields. Set `purpose`
to `owner_display_registration_only_v1`. Copy `actor_content_hash` and
`scope_content_hash` from the verified active V3 selector and `policy_content_hash`
from its current single-owner policy. Set `valid_until` to the authorized, timezone-aware
registration deadline. This cutoff controls submission and replay. The separate definition
clock starts at first submission. Never put credentials or personal data in this projection.

Confirm that the intended version is for registration only before submitting. A successful
registration consumes this version and leaves a permanent receipt. To withdraw the exception,
activate a successor snapshot without the entry and verify the original request returns 409
with no new rows. Keep the old snapshot retired on rollback. Even an equivalent successor
cannot rebind an existing receipt. An independently approvable definition requires its own
governed version and an independent registrar.

### Environment settings

Main env template:

- `deploy/.env.vps.example`

At deploy time, script will create/update:

- `deploy/.env`

Critical values to set:

1. `SECRET_KEY`
2. `DATABASE_URL` (default SQLite path is already provided)
3. `ALLOWED_HOSTS`
4. `DOMAIN` (optional but recommended for HTTPS)
5. API keys (`TUSHARE_TOKEN`, `OPENAI_API_KEY`, etc.) if needed
6. Service toggles:
   - `ENABLE_RSSHUB=true|false`
   - `ENABLE_CELERY=true|false`
7. For standard public domain access, keep:
   - `CADDY_HTTP_PORT=80`
   - `CADDY_HTTPS_PORT=443`

---

## 9. Verify Deployment

Platform: Linux VPS shell

Check service status:

```bash
docker compose -f /opt/agomtradepro/current/docker/docker-compose.vps.yml --env-file /opt/agomtradepro/current/deploy/.env ps
```

Health check:

```bash
HTTP_PORT=$(grep '^CADDY_HTTP_PORT=' /opt/agomtradepro/current/deploy/.env | cut -d '=' -f2- | tail -n 1)
curl -f "http://127.0.0.1:${HTTP_PORT:-8000}/api/health/"
```

判定口径：

1. 以 `curl` 退出码和最终 HTTP 状态码为准。
2. `2xx` 即视为健康，不能再把“响应体为空”误判成失败。
3. 只有在需要核对 JSON 契约时，才额外检查响应体内容。

If domain is configured:

```bash
curl -f https://your-domain/api/health/
```

### 9.1 Verify the running Git release

Every production image embeds `/app/.agom-build-identity.json`. The deployment
directory owns the immutable `.agom-release-manifest.json`, which Compose mounts
read-only at `/run/agomtradepro/release-manifest.json`. The application reports a
release as verified only when both artifacts contain the same exact 40-character
Git commit and the embedded application version matches the running code.

The deploy transaction runs this check automatically and rolls back on failure:

```bash
docker compose -f /opt/agomtradepro/current/docker/docker-compose.vps.yml \
  --env-file /opt/agomtradepro/current/deploy/.env \
  exec -T web python manage.py show_release_identity --json
```

Administrators can also open `TUI -> 数据与系统健康 -> 当前部署版本`. The panel
is backed by the staff-only endpoint
`/api/operational-readiness/release-identity/`; the public health endpoint does
not expose the full commit identity.

---

## 10. Rollback Strategy

Each deployment bundle is unpacked into:

- `/opt/agomtradepro/releases/<bundle-name>`

Current release:

- `/opt/agomtradepro/current`

For a schema-selected upgrade, use the bound recovery record. Preserve the
running PostgreSQL and Redis services. Compare the database identity and
every migration row with the original ledger and the rehearsed transition.
Duplicate labels in any of these inputs stop recovery. Investigate the raw
rows before retrying. Never delete rows or deduplicate the ledger to force
a match. The current transition requires a nonempty migration plan.

The following stack restart applies only to a generic bundle rollback:

1. Stop current stack.
2. Switch `current` to a previous release directory.
3. Start compose again with previous release env and compose files.

---

## 11. Backup and Restore

### 11.1 Backup (Linux)

For each prebuilt upgrade, the deployment creates a private
`$TARGET_DIR/backups-predeploy-<primary-release-tag>` directory with mode 0700.
The tag is the primary's 14-digit release tag. The upgrade refuses a reused
directory, a skipped backup or a build-time substitute. Investigate a failed
attempt and retain its files before scheduling a new attempt with a fresh tag.
Keep each recovery point until the relevant retention and recovery reviews
permit removal. Budget for it **in addition to** the next scheduled backup.

Before replacing the previous release pointer, the upgrade checks the staged
PostgreSQL dump, Redis snapshot and configuration against the SHA-256 manifest.
The one-click verifier passes `--predeploy-backup-release-tag` and rechecks
the same files against the active primary release. Only an upgrade with a
compatible standby also supplies `--compatible-rollback-release-tag`. Both
tags must agree. The backup tag alone grants no rollback eligibility. A fresh
daily dump cannot satisfy this check. A schema-selected application rollback
retains the production database. A database restore under §11.2 is a separate
operation requiring explicit authorization and space for a safety dump.

For a manual backup on the VPS, use a fresh directory. The standalone script
removes temporary database files and prunes superseded database files in its
destination even with `--keep-days 0`. A positive retention period also removes
old files throughout that directory. Keep shared archives and evidence outside
the pruning scope. A fresh install or a standalone health check without an
upgrade tag can still use the shared directory. Do not use a fresh install
to replace an existing deployment with protected backups.

```bash
backup_root=$(mktemp -d /opt/agomtradepro/backups-manual-XXXXXXXX) || exit 1
bash /opt/agomtradepro/current/scripts/vps-backup.sh \
  --target-dir /opt/agomtradepro/current \
  --backup-dir "$backup_root" \
  --keep-days 14
```

What it backs up:

1. A PostgreSQL custom-format dump or a SQLite online backup from the web container.
2. Redis snapshot (`dump.rdb`).
3. Deployment metadata (`deploy/.env`, compose file, optional Caddyfile).
4. SHA-256 manifest file for backup integrity.

### 11.2 Restore (Linux)

Use the exact approved recovery directory for a restore. The example below
selects the latest dump in the shared directory. For a private recovery point,
verify its manifest and supply the full private directory to `--backup-dir`.

```bash
bash /opt/agomtradepro/current/scripts/vps-restore.sh \
  --target-dir /opt/agomtradepro/current \
  --backup-dir /opt/agomtradepro/backups \
  --confirm-target agomtradepro
```

For a PostgreSQL restore, the target database must match `POSTGRES_DB` and the
database name in `DATABASE_URL` in `deploy/.env`. The PostgreSQL service must
already be running in this Compose project; the restore script will not start a
missing database container. Before dropping the target, it stops the application
writers, verifies a custom-format dump of the current database, and saves that
rollback archive with a SHA-256 sidecar under `backups/database/`. A failed
rollback preflight leaves the database intact, but application writers may
remain stopped; inspect service status and restart only services that should be
running.

`vps-backup.sh` writes matching database hashes to
`backups/meta/manifest-<timestamp>.txt`; the restore script requires exactly one
matching entry and checks the staged archive against it. For an archive produced
elsewhere or moved without its manifest, pass the SHA-256 from the independent
original backup manifest:

```bash
DATABASE_SHA256="<sha256 from the original backup manifest>"
bash /opt/agomtradepro/current/scripts/vps-restore.sh \
  --target-dir /opt/agomtradepro/current \
  --backup-dir /opt/agomtradepro/backups \
  --database-file /opt/agomtradepro/backups/database/postgres-20260208-130000.dump \
  --database-sha256 "$DATABASE_SHA256" \
  --confirm-target agomtradepro
```

For a legacy SQLite deployment, keep using `--sqlite-file`; that path retains
the existing SQLite restore behavior. The `--confirm-target` and
`--database-sha256` requirements apply to PostgreSQL restores.

## 12. Troubleshooting

### Bundle extraction fails

1. Verify upload integrity (`sha256sum`).
2. Confirm enough disk space.

### Containers fail to start

1. Check logs:
   ```bash
   docker compose -f /opt/agomtradepro/current/docker/docker-compose.vps.yml --env-file /opt/agomtradepro/current/deploy/.env logs -f
   ```
2. Confirm `SECRET_KEY` is not default placeholder.

### HTTP 400 Bad Request

This is almost always `ALLOWED_HOSTS` mismatch.

1. Edit: `/opt/agomtradepro/current/deploy/.env`
2. Set `ALLOWED_HOSTS` to include your access IP and/or domain (comma-separated).
3. Restart web:
   ```bash
   docker compose -f /opt/agomtradepro/current/docker/docker-compose.vps.yml --env-file /opt/agomtradepro/current/deploy/.env restart web
   ```
4. Keep the neutral `runtime_ns` service in `docker/docker-compose.vps.yml`. `web`, `celery_worker`, `celery_qlib_worker`, and `celery_beat` intentionally share `pid: "service:runtime_ns"` so readiness runtime checks can still observe local Celery processes without coupling Celery lifecycle to `web`. The ordinary worker consumes only `celery`; the Qlib worker consumes `qlib_infer,qlib_train`, so long inference jobs cannot starve publication, regime, monitoring, and refresh schedules. Reverting this back to `pid: "service:web"` will make a `restart web` tear down the worker and beat containers as collateral.

### SQLite restore fails

1. Ensure `backups/db.sqlite3` exists in bundle.
2. Ensure `sqlite_data` volume is writable.
3. Ensure the source `AGOMTRADEPRO_ENCRYPTION_KEY` is present in the local environment or project `.env`.
4. Never restore SQLite while preserving an unrelated VPS encryption key. MCP token, AI provider, and backup credential ciphertext belong to the database and must travel with the matching key.
5. Retry `restore-only` action.

### Encrypted data readiness fails

Deploy now runs:

```bash
python manage.py check_encryption_readiness --json
```

The deployment fails and rolls back when persisted MCP tokens, AI provider credentials, or backup credentials exist but none can be decrypted with the deployed key. Back up both SQLite and `secrets.env` before changing the key. Do not generate replacement tokens or provider keys until the database/key pairing has been checked.

### Redis restore fails

1. Ensure `backups/dump.rdb` exists in bundle.
2. Check Redis container state and volume permissions.

### Web remains unhealthy after deployment

The VPS compose file intentionally keeps `web`, `celery_worker`, and
`celery_beat` in the neutral `runtime_ns` PID namespace. A healthcheck failure
therefore does not necessarily make Docker restart the Web container, and the
healthcheck must not kill a shared Daphne process. The bundle includes an
optional host-level watchdog for this exact incident:

```bash
sudo install -m 0644 deploy/agomtradepro-web-watchdog.service \
  /etc/systemd/system/agomtradepro-web-watchdog.service
sudo install -m 0644 deploy/agomtradepro-web-watchdog.timer \
  /etc/systemd/system/agomtradepro-web-watchdog.timer
sudo install -d -m 0750 /var/lib/agomtradepro/web-watchdog
sudo systemctl daemon-reload
sudo systemctl enable --now agomtradepro-web-watchdog.timer
```

The timer is not enabled by application deployment. Each minute it reads the
Docker health state, waits for three consecutive `unhealthy` samples, applies
a 15-minute cooldown and two-restarts-per-hour budget, then runs only
`docker compose -p agomtradepro ... restart web` and waits up to 120 seconds for
health to recover. It never restarts `runtime_ns`, Celery, Redis, PostgreSQL,
volumes, or data. An application-level `decision-ready` block is not a Web
liveness failure and does not cause a restart. Inspect the bounded history with:

```bash
sudo systemctl status agomtradepro-web-watchdog.timer
sudo journalctl -u agomtradepro-web-watchdog.service --since '15 minutes ago'
```

If the timer is not installed, keep the incident fail-closed and collect
`docker compose ... ps`, Web/Caddy logs, and the candidate identity before a
single manually approved `restart web`. Any restart resets the TUI-02 retained
observation window; do not repeatedly deploy while investigating.

---

## 13. Security Checklist

1. Replace default `SECRET_KEY`.
2. Protect and back up `db.sqlite3` regularly.
3. Restrict firewall rules for SSH and public ports only.
4. Set `ALLOWED_HOSTS` to your domain/IP list.
5. Keep VPS system and Docker updated.
