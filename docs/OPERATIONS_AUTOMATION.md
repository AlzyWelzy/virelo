<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Operations automation: self-healing, incidents, alerts and tracing

Virelo watches itself. Once a minute an operations monitor checks every part of the installation, records
what it finds, restarts what is safe to restart, pauses new work when the disk fills up, and tells the
administrators. Everything it does is limited, recorded and visible in the admin console.

This page is for operators (what runs, what it may do, how to tune and switch it off) and for API users
(the `/api/admin/ops` endpoints). Spec references: §16 self-healing, §17 service lifecycle, §27
observability, decision D-11 (pause new jobs at 90 % disk).

Nothing here talks to an outside service unless you configure it: no telemetry, no hosted alerting, no
external trace exporters. Alerts go to your own administrators (in the console and through your own email
provider), and optionally to one webhook you choose.

## How it fits together

```
Temporal schedule "virelo-ops-monitor" (every 60 s, overlaps skipped)
  └─ OpsMonitor workflow (worker)
       1. collect    containers, disk, backups  ← recovery service (GET /v1/status)
                     health endpoints           ← api, llm, embed, rerank, searxng, browser, comfyui, speech,
                                                  prometheus, loki, grafana, tempo
                     GPUs (DCGM) and alerts     ← Prometheus
                     task queues                ← Temporal
                     jobs, runs, email outbox   ← database
       2. reconcile  component status + history, incidents + timelines, job admission (D-11)   → Postgres
       3. restart    at most a few, each one recorded first          → recovery service → restart-only proxy
       4. notify     de-duplicated alerts: admin console, email outbox, optional webhook
                     ops agent analysis for new critical incidents    → local LLM (read-only tools)
```

Services added to `compose.yaml`:

| Service          | Image                     | Networks                       | Purpose |
|------------------|---------------------------|--------------------------------|---------|
| `recovery`       | `virelo/recovery:local` (built from `services/recovery`, Python standard library only) | `ops`, `recovery-socket` | The only component that can restart containers. Enforces the allowlist and limits, records every request. |
| `recovery-proxy` | `haproxy:3.2.28-alpine`   | `recovery-socket`              | Filtering Docker socket proxy: allows listing containers and `POST /containers/{id}/restart`, nothing else. |
| `tempo`          | `grafana/tempo:3.1.1`     | `backend`                      | Local trace store (OTLP/HTTP in, Grafana reads it). 3-day retention. |

Both new networks are `internal: true` (no internet). `ops` connects only the worker and `recovery`;
`recovery-socket` connects only `recovery` and its proxy. The API never talks to the recovery service:
an administrator's restart request starts a workflow whose activity runs in the worker. No new ports are
published on the host. All new containers are read-only, drop all capabilities, run with
`no-new-privileges`, a memory limit and a non-root user (the proxy runs as `haproxy` with the Docker socket's
group as its only extra right; `install.sh`/`update.sh` record that group as `VIRELO_DOCKER_GID`).

## What is checked

| Component (prefix)       | Source | Critical when | Warning when |
|--------------------------|--------|---------------|--------------|
| `service:<name>`         | container list (compose project `virelo`) | a core service has no container; a container is stopped, unhealthy or in a crash loop | a one-shot job failed; a container has been "starting" for 30 min; paused |
| `endpoint:<name>`        | HTTP health URL | not responding (and the service is not starting) | the service is optional on this install (see below) |
| `disk:data`              | `statvfs` of `/srv/virelo` (via the recovery service) | ≥ 90 % (new jobs pause) | ≥ 80 % |
| `gpu:<index>`, `gpu:metrics` | DCGM exporter through Prometheus | ≥ 90 °C, XID error | ≥ 83 °C, memory ≥ 98 %, no GPU metrics on a GPU install |
| `queue:<name>`           | Temporal `DescribeTaskQueue` | no worker polls a queue that has work (or the main queue) | ≥ 50 tasks waiting, or the oldest waits 30 min |
| `jobs`, `runs`           | database, last hour | — | ≥ 5 failures and ≥ 50 % failure rate; items queued for over an hour |
| `email`                  | email outbox | — | failures in 24 h, messages stuck for over an hour |
| `backup`                 | mtime of `/srv/virelo/backups/last-success` (written by `backup.sh`) | older than 72 h | older than 36 h, or never |
| `alert:<name>`           | firing Prometheus alerts labelled `ops_ingest="true"` | rule severity | rule severity |
| `recovery`, `database`   | the monitor itself | the monitor cannot query the database | the recovery service is unreachable |

Health URLs: `api` `http://api:8000/api/health/ready`, `llm` `<VIRELO_LLM_BASE_URL without /v1>/health`,
`embed` `http://embed:80/health`, `rerank` `http://rerank:80/health`, `searxng` `/healthz`, `browser`
`/health`, `comfyui` `http://comfyui:8188/system_stats`, `speech` `http://speech:8000/health`, `prometheus`
`/-/ready`, `loki` `/ready`, `grafana` `/api/health`, `tempo` `/ready`.

An endpoint is probed only when its service is deployed (the container list says which profile variant
runs, e.g. `llm` or `llm-cpu`); `api`, `llm` and `prometheus` are always probed. On a CPU-only installation
(`VIRELO_GPU_COUNT=0`) `comfyui`, `speech`, `embed` and `rerank` are optional: if deployed and failing they
raise a warning and are never restarted automatically.

A check that cannot tell (a service still starting, a data source down) reports `unknown`, which never opens
or resolves an incident.

## Incidents

One open incident per component. A warning or critical observation opens it; its severity only goes up
while it is open; two consecutive healthy checks (`VIRELO_OPS_RESOLVE_AFTER_OK`) resolve it automatically.
Every incident has a timeline: opened, observations (when the situation changes), restart requests and
their results, alerts sent, the ops agent's analysis, administrator notes, resolution. Opening, resolving,
acknowledging, notes, restarts and admission changes are also written to the audit log (`ops.*` actions).

## Self-healing: what may be restarted, and how often

Only one remediation exists: **restart a container of the Virelo compose project through the recovery
service**. The monitor never touches the host, SSH, the firewall, Cloudflare/the tunnel, the NVIDIA driver,
volumes, images or networks; the recovery proxy would refuse any of that anyway.

Policy, enforced by the recovery service for every caller (`services/recovery/recovery.py`):

* **Allowlist** (automatic and manual): `api worker web admin traefik temporal-ui llm llm-cpu embed rerank
  embed-cpu rerank-cpu comfyui speech searxng browser prometheus grafana loki alloy tempo node-exporter
  dcgm-exporter`. Override with `RECOVERY_RESTARTABLE` (comma list) if you must.
* **Protected** (`postgres seaweedfs valkey temporal`): never restarted automatically; an administrator
  must ask explicitly and confirm (`allow_protected`).
* **Never**: `socket-proxy recovery recovery-proxy migrate temporal-schema temporal-namespace cloudflared`,
  whatever the configuration or request says.
* Only containers labelled `com.docker.compose.project=virelo` are found; `docker compose run` containers are
  ignored.
* **Rate limits**: at most 3 automatic restarts per service per rolling hour
  (`VIRELO_RECOVERY_MAX_PER_HOUR`); at least 120 s between automatic restarts of one service (30 s for
  manual ones).
* **Circuit breaker**: after 10 automatic restarts across all services in an hour
  (`VIRELO_RECOVERY_MAX_TOTAL_PER_HOUR`), every further automatic restart is refused: a problem that wide is
  not fixed by restarting.
* Requests are decided, carried out and recorded one at a time, so simultaneous requests cannot slip past
  these limits together.
* The restart history is kept in the `virelo_recovery_state` volume, so limits survive a restart of the
  recovery service. Every request, allowed or refused, is logged as one JSON line (visible in Loki).

The monitor adds its own, stricter rules (`backend/src/virelo/ops/incidents.py`): a critical incident
restarts its service only after 2 consecutive failed checks, at most 3 times per incident, and not within
5 minutes of a previous restart of the same service. When a limit is reached the incident is **escalated**:
automatic recovery stops, administrators are alerted, and the console marks it "Needs an administrator".
A container already in Docker's own restart loop is not restarted again; it is escalated.

Every request is written to `ops_actions` and the incident timeline **before** it is sent, then updated with
the result, and audited (`ops.restart`), so even a restart of the worker itself leaves a trace.

## Disk full: pausing new jobs (D-11)

At 90 % used on the data disk the monitor pauses admission of new background jobs: `POST
/api/workspaces/{id}/jobs` answers `503` with "New jobs are paused because the server's data disk is almost
full (92.4% used)…". Running jobs and chat continue. Admission resumes automatically below 85 %
(hysteresis). Administrators can also pause and resume by hand (`PUT /api/admin/ops/admission`); the
monitor never lifts a pause it did not set. Thresholds: `VIRELO_OPS_DISK_PAUSE_PCT`,
`VIRELO_OPS_DISK_RESUME_PCT`, `VIRELO_OPS_DISK_WARN_PCT`.

## Alerts

* **In the console**: a banner on every admin page while critical incidents are open, jobs are paused, or the
  monitor has stopped reporting; the Incidents and Service status pages.
* **Email** to every active superadmin, through the existing outbox (so delivery problems show on the Email
  page): once when a critical incident opens or is raised to critical, a reminder every 6 h while it stays
  open, once on escalation, and once when an incident that was emailed about resolves. Warnings are emailed
  only with `VIRELO_OPS_ALERT_EMAIL_WARNINGS=true`. At most 12 alerts per hour (most important first).
  Each alert has a de-duplication key (`ops_alerts`), so retries and restarts of the worker never send twice.
* **Webhook (optional, off by default)**: one endpoint configured on the Service status page, under the
  same rule as workspace webhooks (`virelo.security.outbound`): `https://` for a public host (`http://` to a
  public host is refused with a 422: alerts never cross the internet in clear text), `http://` allowed only
  for a host on your local network (RFC 1918 or unique-local IPv6). The URL is stored encrypted (it often
  contains a token) and never shown again, only its host. Loopback, link-local, metadata and Virelo's own
  container networks are refused at connect time too (also after DNS rebinding), a stored `http://` URL to a
  public host is refused when an alert is sent, and redirects are not followed. Bodies are
  signed exactly like workspace webhooks (`Virelo-Signature: t=<unix>,v1=<HMAC-SHA256(secret,
  "<t>.<body>")>`, see `docs/WEBHOOKS.md`). Formats: `json` (`{"type": "ops.alert", "alert": {kind,
  subject}, "incident": {...}}`) or `chat` (`{"text": "..."}` for Slack-compatible incoming webhooks).
  One attempt per alert; a failure is noted in the incident timeline.
* **Maintenance windows** hold back automatic restarts and/or alerts for the services they cover (or all).
  Incidents are still recorded.

## The ops agent

For each new critical incident (at most two per cycle) the worker runs a small agent on the **local** model.
Its tools only read: the incident timeline, component status, recent incidents, restart history, an instant
PromQL query against Prometheus and recent log lines of one compose service from Loki. Log lines and labels
are treated as untrusted data, obvious secrets are redacted before the model sees them, and the output is a
structured summary, likely cause and suggested fix, shown in the console as machine-written. Nothing it
writes is acted on. Switch it off with `VIRELO_OPS_AGENT_ENABLED=false`.

## Tracing and dashboards

The API and the worker are instrumented with OpenTelemetry (FastAPI, httpx, SQLAlchemy, and Temporal client,
workflows and activities through the SDK's tracing interceptor) and export over OTLP/HTTP to the local Tempo
only. The exporter refuses any endpoint that is not a compose service name or a private/loopback address.
Requests that leave the server (web research, webhooks) are traced but never receive `traceparent` headers,
and their recorded URL is cut to scheme and host.

* `VIRELO_OTEL_ENABLED` (compose default `true`; `false` switches tracing off completely)
* `VIRELO_OTEL_SAMPLE_RATIO` (default `0.2`, parent-based head sampling)
* `VIRELO_OTEL_ENDPOINT` (default `http://tempo:4318`)

Grafana (`/ops/grafana/`) gets a Tempo data source and the **Virelo operations** dashboard: open incidents,
disk, job admission, restarts, API request rate, latency percentiles, 5xx share, slowest routes, job
durations by kind, Temporal activity latency and failures, LLM tokens per second and queue, GPU utilisation,
memory and temperature, and recent traces.

Prometheus loads `infrastructure/monitoring/alerts.yml` (no Alertmanager, no receivers). Rules labelled
`ops_ingest: "true"` (host memory, API error rate and latency, LLM backlog, activity failures) become
incidents; the others (disk, scrape targets, GPU temperature and XID, the monitor itself being stale) are
shown in Prometheus and Grafana and duplicate checks the monitor does natively. The worker publishes
`virelo_ops_*` and `virelo_job_duration_seconds` metrics on `worker:9464` and Temporal SDK metrics on
`worker:9465` (internal network only).

## Settings (environment, `/srv/virelo/config/virelo.env`)

| Variable | Default | Meaning |
|----------|---------|---------|
| `VIRELO_OPS_ENABLED` | `true` | `false` pauses the monitor schedule |
| `VIRELO_OPS_INTERVAL_S` | `60` | check interval (minimum 30) |
| `VIRELO_OPS_AUTO_RESTART` | `true` | `false`: incidents and alerts only, no automatic restarts |
| `VIRELO_OPS_RESTART_AFTER_FAILURES` | `2` | consecutive failed checks before a restart |
| `VIRELO_OPS_MAX_RESTARTS_PER_INCIDENT` | `3` | then escalate |
| `VIRELO_OPS_RESTART_COOLDOWN_S` | `300` | no second automatic restart of a service within this time |
| `VIRELO_OPS_RESOLVE_AFTER_OK` | `2` | healthy checks before auto-resolve |
| `VIRELO_OPS_DISK_WARN_PCT` / `_PAUSE_PCT` / `_RESUME_PCT` | `80` / `90` / `85` | disk thresholds |
| `VIRELO_OPS_GPU_TEMP_WARN_C` / `_CRIT_C` | `83` / `90` | GPU temperature |
| `VIRELO_OPS_BACKUP_WARN_H` / `_CRIT_H` | `36` / `72` | backup age |
| `VIRELO_OPS_ALERT_EMAIL` | `true` | email alerts to superadmins |
| `VIRELO_OPS_ALERT_EMAIL_WARNINGS` | `false` | also email warnings |
| `VIRELO_OPS_ALERT_REMINDER_H` | `6` | reminder interval for open critical incidents |
| `VIRELO_OPS_ALERT_MAX_PER_HOUR` | `12` | alert storm cap |
| `VIRELO_OPS_AGENT_ENABLED` | `true` | ops agent analyses |
| `VIRELO_RECOVERY_TOKEN` | generated by `install.sh` | shared secret between worker and recovery service (≥ 32 chars; without it every restart and status request is refused) |
| `VIRELO_RECOVERY_MAX_PER_HOUR` | `3` | per-service automatic restarts per hour |
| `VIRELO_RECOVERY_MAX_TOTAL_PER_HOUR` | `10` | circuit breaker over all services |
| `VIRELO_DOCKER_GID` | set by `install.sh` | group of `/var/run/docker.sock` for the restart proxy |

After an upgrade run `sudo ./update.sh` once: it adds `VIRELO_RECOVERY_TOKEN` and `VIRELO_DOCKER_GID` and
creates `/srv/virelo/data/tempo` with the right owner.

## Troubleshooting

* **"recovery controller unreachable"** on the Service status page: `stack.sh ps recovery recovery-proxy`;
  check that `VIRELO_RECOVERY_TOKEN` is set (`stack.sh logs recovery` prints `token_missing`).
* **"Docker API: … unreachable / HTTP 403"**: `VIRELO_DOCKER_GID` does not match the socket's group
  (`stat -c %g /var/run/docker.sock`); run `sudo ./update.sh`.
* **Monitor stale**: the worker or Temporal is down (`stack.sh ps worker temporal`); the
  `VireloOpsMonitorStale` Prometheus alert fires too.
* **A service keeps getting restarted**: look at its incident timeline and the "Recovery actions" list; after
  3 restarts in an hour the recovery service refuses further automatic restarts and the incident escalates.
  Start a maintenance window for it while you work on it.
* Prove the proxy filtering and recovery policy on a host (throwaway `vdev-ops-*` containers, removed
  afterwards): `infrastructure/tests/recovery-proxy.sh`.

## API

All endpoints are under `/api/admin/ops`, require a superadmin with MFA (session) or a superadmin's API key,
and state-changing ones are subject to the usual Origin check. Every change is audited.

| Method and path | Purpose |
|-----------------|---------|
| `GET /summary` | open incidents by severity, escalated and unacknowledged critical counts, component counts, `last_check_at`, `monitor_stale`, job admission state, `maintenance_active` |
| `GET /status` | latest status of every component (`component, category, status, summary, value, service, details, checked_at, changed_at`) |
| `GET /status/history?component=&days=7&limit=500` | status transitions, newest first (90-day retention) |
| `POST /check-now` | run the monitor now (`202`; `503` if the workflow engine is down) |
| `GET /incidents?status=open\|resolved\|all&severity=&limit=100` | incidents, newest first |
| `GET /incidents/{id}` | incident with `events` (timeline) and `actions`; `404` if unknown |
| `POST /incidents/{id}/acknowledge` | mark as seen |
| `POST /incidents/{id}/notes` `{message}` | add a note to the timeline (`201`) |
| `POST /incidents/{id}/analyze` | ask the ops agent (`202`; `409` if the agent is off) |
| `POST /incidents/{id}/resolve` `{note?}` | resolve by hand (`409` if already resolved) |
| `GET /actions?service=&limit=100` | restart requests and results |
| `POST /restart` `{service, reason?, incident_id?, allow_protected?}` | request a restart (`202`; `409` for a protected service without `allow_protected`; `422` for an invalid name; rate limited to 10 per 5 min per administrator). The result appears in `GET /actions`. |
| `GET /admission` · `PUT /admission` `{paused, reason?}` | job admission state; pause/resume by hand |
| `GET /maintenance?include_past=false` · `POST /maintenance` `{starts_at, ends_at, reason?, components?, suppress_restarts?, suppress_alerts?}` · `DELETE /maintenance/{id}` | maintenance windows (times with a time zone; at most 7 days) |
| `GET /alert-webhook` | `{enabled, format, url_set, url_hint, signing_secret_set, updated_at}`; never the URL or secret |
| `PUT /alert-webhook` `{enabled, format: json\|chat, url?, rotate_secret?}` | configure; `url` omitted keeps the stored one; private/internal URLs → `422`; a new `signing_secret` is returned once |
| `DELETE /alert-webhook` | remove URL and secret (`204`) |
| `POST /alert-webhook/test` | send one test alert now (`{ok, status, error, ms}`; rate limited) |

Incident `severity` is `warning` or `critical`; `status` is `open` or `resolved`; `resolution` is `auto` or
`admin`. Event `kind` is one of `opened observation escalated action alert analysis note resolved`. Action
`result` is one of `pending restarted rate_limited refused not_found error unavailable`.

## Data

Tables (migration `ops_01`): `ops_incidents`, `ops_incident_events`, `ops_components`,
`ops_status_changes`, `ops_actions`, `ops_alerts`, `ops_maintenance_windows`. All are installation-wide and
protected by row-level security that admits only a verified administrator context (`app_is_admin()`): an
ordinary user's transaction sees and changes nothing (`tests/sql/rls_ops.sql`). The job admission state and
the alert webhook settings live in `system_settings` (`ops.admission`, `ops.alert_webhook`; the webhook URL
and signing secret only in the encrypted `secret_enc`).
