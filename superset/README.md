# Superset Dashboard Setup

## Architecture

Superset uses **two databases** on the same Postgres instance:

| Purpose | DB name | Connection |
|---------|---------|------------|
| Superset metadata (charts, dashboards, users) | `superset` | `SQLALCHEMY_DATABASE_URI` env var |
| Analytics / source of truth | `remediation` | registered as "Remediation DB" by `setup_superset.py` |

The `superset-init` service runs once on `docker compose up` and creates everything automatically.

---

## Bootstrap (automatic)

```bash
docker compose up -d
# superset-init runs, exits, then superset starts.
# Watch: docker compose logs -f superset-init
# Ready when you see: "bootstrap complete — Superset is ready"
```

Then seed the demo data:

```bash
DATABASE_URL=postgresql+asyncpg://devin:devin@localhost:5432/remediation \
  python scripts/seed_demo.py --mock --count 20
```

Open **http://localhost:8088** → admin / admin → Dashboards → **Devin Remediation — Leadership Dashboard**.

---

## Dashboard layout

```
┌──────────────────────────────────────────────────────────────────┐
│  PRs Opened │ Success Rate │ Median TTP │ Hours Saved │ ACUs/PR  │ ← KPI strip
├──────────────────────────────────────────────────────────────────┤
│  Section 1: Value Delivered                                       │
│  Cumulative PRs (area)  │  Remediations table (clickable URLs)   │
├──────────────────────────────────────────────────────────────────┤
│  Section 2: Reliability                                           │
│  Status Funnel (bar)    │  Failure Breakdown (bar)               │
├──────────────────────────────────────────────────────────────────┤
│  Section 3: Velocity                                              │
│  Throughput per Hour (line)  │  Time-to-PR by Run (table)        │
├──────────────────────────────────────────────────────────────────┤
│  Section 4: Cost / ROI                                            │
│  ACUs Over Time (area)  │  ROI Multiple (big number)             │
└──────────────────────────────────────────────────────────────────┘
```

---

## Manual import fallback

If the programmatic bootstrap fails (e.g., after a Superset major version upgrade):

1. Ensure Superset is running: `docker compose up -d superset`
2. Open http://localhost:8088 → Settings → Import Dashboards
3. Upload `superset/dashboard_export.zip`
4. Check "Overwrite existing" → Import

---

## Re-running setup manually

If you need to rebuild the dashboard inside the running Superset container:

```bash
docker compose exec superset python /app/pythonpath/setup_superset.py
```

The script is idempotent — it skips resources that already exist.

---

## Underlying SQL

All chart queries live in `dashboard_queries.sql`, organized by the four leadership
questions. Use Superset SQL Lab (http://localhost:8088/sqllab) against "Remediation DB"
to explore or modify any query.

---

## Changing assumptions

The ROI calculations use three labeled assumptions. To adjust them:

1. Edit `setup_superset.py` → `KPI_SQL` / `ROI_SQL`
2. Re-run: `docker compose exec superset python /app/pythonpath/setup_superset.py`
   (existing datasets update on next chart render; or delete the chart and re-run to recreate)

| Assumption | Default | Constant in SQL |
|------------|---------|-----------------|
| Hours saved per PR | 2h | `* 2.0` |
| Engineer hourly rate | $150 | `* 150.0` |
| ACU cost | $2 | `* 2.0` |
