# Devin Authorship Controller

A Dockerized FastAPI service that watches a GitHub fork for issues labeled `devin-auto`, creates Devin sessions to author fixes, and surfaces the results in an Apache Superset dashboard.

---

## Repos

| Repo | Purpose |
|------|---------|
| This repo | Controller + observability dashboard |
| [`sahilsaoji/superset`](https://github.com/sahilsaoji/superset) | Superset fork with filed issues and Devin's PRs |

---

## Setup

**Prerequisites:** Docker Desktop ≥ 4.x with Compose V2, a Devin API key, a GitHub PAT (`repo` + `issues` scopes).

```bash
git clone https://github.com/sahilsaoji/DevinTakeHomeAssessment
cd DevinTakeHomeAssessment

cp .env.example .env
# Fill in DEVIN_API_KEY and GITHUB_TOKEN.
# DEVIN_ORG_ID, GITHUB_REPO, and FORK_URL are pre-filled for this submission.

docker compose up -d
```

Wait ~90 s for first-time image pulls and Superset init. Watch progress:

```bash
docker compose logs -f superset-init
# Ready when you see: "bootstrap complete — Superset is ready"
```

| Service | URL | Credentials |
|---------|-----|-------------|
| Controller API | http://localhost:8000 | — |
| Health | http://localhost:8000/health | — |
| **Superset dashboard** | **http://localhost:8088** | **admin / admin** |
| Postgres | localhost:5432 | devin / devin |

---

## What to look at

### Dashboard

Open **http://localhost:8088** → Dashboards → **Devin Remediation — Leadership Dashboard**.

The dashboard reads directly from Postgres and syncs from the Devin API every 2 minutes.

**KPI strip (top row)**
- **Issues Authored** — total PRs Devin has opened across all sessions
- **any-burndown Cleared** — unsafe `any`-cast eliminations shipped
- **Median Time to PR** — minutes from session start to PR open
- **Est. Hours Saved** — issues authored × 2h manual baseline
- **Success Rate** — % of sessions that produced a PR

**Section 1 — Work Shipped**
- Cumulative authored PRs over time
- Remediations table — click `pr_url` to open the real GitHub PR; click `session_url` to see Devin's session

**Section 2 — Reliability**
- Status funnel and failure breakdown

**Section 3 — Velocity**
- Throughput per hour and time-to-PR per run

**Section 4 — Authorship Quality**
- Work-class breakdown (any-burndown / frontend-types / connectors / other)
- any-burndown trend — cumulative unsafe-cast eliminations over time

### Issues and PRs in the fork

All issues are in [`sahilsaoji/superset`](https://github.com/sahilsaoji/superset/issues) labeled `devin-auto`. Devin's corresponding PRs:

| Issue | Title | PR |
|-------|-------|----|
| [#16](https://github.com/sahilsaoji/superset/issues/16) | fix(security): replace `yaml.load` with `yaml.safe_load` | [#27](https://github.com/sahilsaoji/superset/pull/27) |
| [#17](https://github.com/sahilsaoji/superset/issues/17) | chore: remove deprecated Celery beat options-based retention | [#26](https://github.com/sahilsaoji/superset/pull/26) |
| [#18](https://github.com/sahilsaoji/superset/issues/18) | fix: replace deprecated `engine.execute()` calls | [#28](https://github.com/sahilsaoji/superset/pull/28) |
| [#19](https://github.com/sahilsaoji/superset/issues/19) | fix(deps): resolve js-yaml ≤4.1.1 DoS vulnerability | [#25](https://github.com/sahilsaoji/superset/pull/25) |
| [#20](https://github.com/sahilsaoji/superset/issues/20) | fix(security): remove MD5 from `HASH_ALGORITHM_FALLBACKS` | [#29](https://github.com/sahilsaoji/superset/pull/29) |
| [#21](https://github.com/sahilsaoji/superset/issues/21) | fix(security): change default `SupersetMetastoreCache` codec | [#24](https://github.com/sahilsaoji/superset/pull/24) |
| [#22](https://github.com/sahilsaoji/superset/issues/22) | fix(deps): pin `flask>=3.0` in `requirements/base.in` | [#23](https://github.com/sahilsaoji/superset/pull/23) |

---

## Simulating the workflow

### Option A — real Devin API (sessions already running)

With valid credentials in `.env`, the controller's background sync pulls all `devin-auto`-tagged sessions from the Devin API every 2 minutes. The dashboard populates automatically — no manual steps needed.

### Option B — stub client (no ACU spend)

```bash
# In .env, set:
USE_DEVIN_STUB=true

docker compose up -d
```

The stub simulates the full lifecycle (`session_created → running → pr_open`) after 3 poll cycles (~60 s). No real Devin API calls are made.

### Option C — mock seed data

Run after `docker compose up -d` (Postgres must be up on localhost:5432):

```bash
DATABASE_URL=postgresql+asyncpg://devin:devin@localhost:5432/remediation \
  python scripts/seed_demo.py --mock --count 20
```

Seeds 20 realistic runs across all status types with a 72-hour spread. All dashboard panels populate immediately.

---

## Triggering new sessions

**Via webhook:** Label any open issue in the fork with `devin-auto`. Set up a GitHub webhook pointing at `http://<your-tunnel>/webhook/github` (Issues events only). The controller fires within seconds.

**Via background scanner:** The scheduler scans for `devin-auto` issues every `SCAN_INTERVAL_MINUTES` (default: 5). No webhook needed.

**Local tunnel:** `ngrok http 8000` or `npx smee-client --url https://smee.io/<channel> --target http://localhost:8000/webhook/github`

---

## Closed-loop any-burndown pipeline

The controller can discover `as any` casts in the fork itself, file issues, and hand them to Devin — no human in the loop for the burndown class.

**Nightly (automatic):** Runs at 2 AM UTC by default. Change the hour in `.env`:

```bash
ANY_BURNDOWN_SCAN_HOUR=2   # 0–23 UTC
```

**On demand (manual trigger):**

```bash
curl -X POST http://localhost:8000/trigger/any-burndown-scan \
  -H "Authorization: Bearer <WEBHOOK_SECRET>" \
  -G --data-urlencode "max_issues=5"
```

The scanner:
1. Searches the fork for ` as any` in TypeScript files via GitHub code search
2. Skips test files, mocks, and paths already covered by an existing issue
3. Files up to `max_issues` new `devin-auto` + `any-burndown` issues with file path, code fragment, and the tsc gate as definition of done
4. `scan_and_remediate` picks them up on its next interval and creates Devin sessions

---

## How it works

```
GitHub fork (devin-auto issues)
        │ webhook / cron scan
        ▼
FastAPI controller
  → creates Devin session with work-class-specific prompt
  → polls until PR opened or timeout
  → writes IssueRun + StatusEvent rows to Postgres
  → sync_from_devin_api() runs every 2 min to keep DB ↔ Devin API in sync
        │
        ▼
Apache Superset reads Postgres → leadership dashboard
```

Postgres runs a single instance with two logical databases: `remediation` (controller data) and `superset` (Superset metadata). `scripts/init-multiple-dbs.sh` creates the second database at first boot via Postgres's `initdb` hook — this is why both exist after a single `docker compose up`.

If `superset-init` fails (e.g., on a slow machine during first pull), re-run it with:
```bash
docker compose run --rm superset-init
```

---

## Project structure

```
app/
  orchestrator.py   — issue → Devin session → poll → persist
  devin_client.py   — real Devin v3 API (create, get, list sessions)
  devin_stub.py     — local stub, same interface, zero ACU cost
  github_client.py  — list issues, parse webhooks, post comments
  scheduler.py      — APScheduler: scan + Devin API sync every 2 min
  models.py         — IssueRun, StatusEvent, RunStatus
  config.py         — all env vars including USE_DEVIN_STUB
scripts/
  seed_demo.py      — mock or live demo seed
  sync_devin.py     — one-shot Devin API sync
superset/
  setup_superset.py — programmatic dashboard bootstrap (13 charts)
  bootstrap.sh      — runs once on docker compose up
  dashboard_queries.sql
docker-compose.yml
Dockerfile
.env.example
```
