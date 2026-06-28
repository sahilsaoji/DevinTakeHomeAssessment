"""
setup_superset.py — Programmatic Superset bootstrap for the Devin Remediation
Leadership Dashboard.

Creates: 1 DB connection · 9 virtual datasets · 13 charts · 1 dashboard
Idempotent: skips resources that already exist.

Dashboard sections (maps to one executive question each):
  Headline KPI strip  — PRs opened, success rate, time-to-PR, hours saved, ACUs/PR
  1. Value Delivered  — cumulative PRs over time, clickable remediations table
  2. Reliability      — status funnel, failure breakdown by type
  3. Velocity         — throughput per hour, individual time-to-PR per run
  4. Cost / ROI       — ACUs consumed over time, labeled ROI multiple

Assumptions labeled in every SQL and subheader (auditable by any IC):
  • 2 engineering-hours saved per PR     (manual-fix baseline)
  • $150/hr blended senior-engineer rate
  • ~$2/ACU Devin compute cost           (approximate)

Run inside the Superset container after `superset db upgrade` + `superset init`:
  python /app/pythonpath/setup_superset.py
"""

import json
import logging
import os
import sys
from typing import Optional

logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

ANALYTICS_DB_URI = os.environ.get(
    "ANALYTICS_DB_URI",
    "postgresql+psycopg2://devin:devin@postgres:5432/remediation",
)

# ── SQL for each virtual dataset ─────────────────────────────────────────────

# Work-class classification — derived from issue_title keywords.
# Issues should be titled with their class (e.g. "[any-burndown] Fix unsafe cast…").
# Falls back to 'other' for issues filed before the class-label convention.
WORK_CLASS_SQL = """
SELECT
  CASE
    WHEN LOWER(issue_title) LIKE '%any-burndown%'
      OR LOWER(issue_title) LIKE '%unsafe cast%'
      OR LOWER(issue_title) LIKE '% as any%'
      OR LOWER(issue_title) LIKE '%as any %'
    THEN 'any-burndown'
    WHEN LOWER(issue_title) LIKE '%connect%'
      OR LOWER(issue_title) LIKE '%missing method%'
      OR LOWER(issue_title) LIKE '%engine spec%'
      OR LOWER(issue_title) LIKE '%get_function%'
      OR LOWER(issue_title) LIKE '%implement%'
    THEN 'connectors'
    WHEN LOWER(issue_title) LIKE '%type-cascade%'
      OR LOWER(issue_title) LIKE '%type cascade%'
      OR LOWER(issue_title) LIKE '%columntype%'
      OR LOWER(issue_title) LIKE '%frontend-types%'
      OR LOWER(issue_title) LIKE '%typescript%'
    THEN 'frontend-types'
    ELSE 'other'
  END                                              AS work_class,
  COUNT(*)                                         AS total_runs,
  COUNT(*) FILTER (WHERE pr_url IS NOT NULL)       AS prs_shipped
FROM issue_runs
GROUP BY 1
ORDER BY prs_shipped DESC
"""

# any-burndown KPI — headline count of unsafe-cast eliminations shipped.
ANY_BURNDOWN_KPI_SQL = """
SELECT COUNT(*) FILTER (
  WHERE pr_url IS NOT NULL
    AND (
      LOWER(issue_title) LIKE '%any-burndown%'
      OR LOWER(issue_title) LIKE '%unsafe cast%'
      OR LOWER(issue_title) LIKE '% as any%'
      OR LOWER(issue_title) LIKE '%as any %'
    )
) AS any_burndown_cleared
FROM issue_runs
"""

# any-burndown trend — cumulative unsafe-cast eliminations over time.
# This is the "invisible quality work made visible" panel — the count grows
# toward the total backlog, showing the work Dependabot cannot do.
ANY_BURNDOWN_TREND_SQL = """
SELECT
  date_trunc('hour', updated_at)                                AS hr,
  COUNT(*)                                                      AS cleared_this_hour,
  SUM(COUNT(*)) OVER (ORDER BY date_trunc('hour', updated_at)) AS cumulative_cleared
FROM issue_runs
WHERE pr_url IS NOT NULL
  AND (
    LOWER(issue_title) LIKE '%any-burndown%'
    OR LOWER(issue_title) LIKE '%unsafe cast%'
    OR LOWER(issue_title) LIKE '% as any%'
    OR LOWER(issue_title) LIKE '%as any %'
  )
GROUP BY 1
ORDER BY 1
"""

# Headline KPI strip — one row, six metrics.
# NOTE: filters `pr_url IS NOT NULL` (not `status='pr_open'`) because the
# orchestrator transitions through pr_open → succeeded; the final stored
# status is 'succeeded', but the PR URL is the authoritative signal.
KPI_SQL = """
SELECT
  COUNT(*) FILTER (WHERE pr_url IS NOT NULL)                                AS prs_opened,
  COUNT(*)                                                                   AS total_runs,
  ROUND(
    (100.0 * COUNT(*) FILTER (WHERE pr_url IS NOT NULL)
    / NULLIF(COUNT(*), 0))::NUMERIC, 1
  )                                                                          AS success_rate_pct,
  COALESCE(SUM(acus_consumed), 0)                                            AS total_acus,
  ROUND(
    (COALESCE(SUM(acus_consumed), 0)
    / NULLIF(COUNT(*) FILTER (WHERE pr_url IS NOT NULL), 0))::NUMERIC, 2
  )                                                                          AS acus_per_pr,
  -- ASSUMPTION: 2 engineering-hours saved per autonomous PR (manual-fix baseline)
  COUNT(*) FILTER (WHERE pr_url IS NOT NULL) * 2.0                          AS est_hours_saved
FROM issue_runs
"""

# ROI framing — single row with cost/value comparison.
# All three dollar assumptions are labeled so a technical reviewer can edit them.
ROI_SQL = """
WITH base AS (
  SELECT
    COUNT(*) FILTER (WHERE pr_url IS NOT NULL)  AS prs,
    COALESCE(SUM(acus_consumed), 0)             AS total_acus
  FROM issue_runs
)
SELECT
  prs                                                                    AS prs_opened,
  prs * 2.0                                                              AS est_hours_saved,
  -- ASSUMPTION: $150/hr blended senior-engineer rate
  prs * 2.0 * 150.0                                                      AS est_cost_saved_usd,
  total_acus,
  -- ASSUMPTION: ~$2/ACU (approximate Devin compute pricing)
  total_acus * 2.0                                                       AS est_acu_cost_usd,
  -- ROI: $ saved ÷ $ spent. NULL when ACU cost is 0 (Devin API reports 0 ACUs).
  ROUND(
    ((prs * 2.0 * 150.0) / NULLIF(total_acus * 2.0, 0))::NUMERIC, 1
  )                                                                      AS roi_multiple,
  -- Hours saved is always meaningful even when ACU cost is unknown
  prs * 2.0                                                              AS roi_hours_saved
FROM base
"""

# Status breakdown — drives the funnel bar chart.
STATUS_SQL = """
SELECT status, COUNT(*) AS n
FROM issue_runs
GROUP BY status
ORDER BY n DESC
"""

# Failure breakdown — only the terminal-failure statuses.
FAILURE_SQL = """
SELECT status, COUNT(*) AS n
FROM issue_runs
WHERE status IN ('failed', 'timed_out')
GROUP BY status
ORDER BY n DESC
"""

# Cumulative PRs — running total per hour for the area chart.
CUMULATIVE_PRS_SQL = """
SELECT
  date_trunc('hour', updated_at)                                        AS hr,
  COUNT(*)                                                               AS prs_this_hour,
  SUM(COUNT(*)) OVER (ORDER BY date_trunc('hour', updated_at))          AS cumulative_prs
FROM issue_runs
WHERE pr_url IS NOT NULL
GROUP BY 1
ORDER BY 1
"""

# Throughput — runs created per hour.
THROUGHPUT_SQL = """
SELECT date_trunc('hour', created_at) AS hr, COUNT(*) AS runs
FROM issue_runs
GROUP BY 1
ORDER BY 1
"""

# ACUs over time — compute spend trend.
ACUS_OVER_TIME_SQL = """
SELECT
  date_trunc('hour', updated_at)            AS hr,
  ROUND(SUM(acus_consumed)::NUMERIC, 3)     AS acus
FROM issue_runs
WHERE acus_consumed IS NOT NULL
GROUP BY 1
ORDER BY 1
"""

# Individual time-to-PR — one row per successful run; drives the IC drill-down table.
TIME_TO_PR_DETAIL_SQL = """
SELECT
  r.issue_number,
  r.issue_title,
  ROUND((EXTRACT(EPOCH FROM (e2.ts - e1.ts)) / 60.0)::NUMERIC, 1) AS minutes_to_pr
FROM issue_runs r
JOIN status_events e1 ON e1.run_id = r.id AND e1.status = 'session_created'
JOIN status_events e2 ON e2.run_id = r.id AND e2.status = 'pr_open'
ORDER BY minutes_to_pr
"""

# Median time-to-PR — single scalar for the KPI strip.
MEDIAN_TTP_SQL = """
SELECT COALESCE(
  ROUND(
    percentile_cont(0.5) WITHIN GROUP (ORDER BY
      EXTRACT(EPOCH FROM (e2.ts - e1.ts)) / 60.0
    )::NUMERIC, 1
  ), 0
) AS median_minutes
FROM issue_runs r
JOIN status_events e1 ON e1.run_id = r.id AND e1.status = 'session_created'
JOIN status_events e2 ON e2.run_id = r.id AND e2.status = 'pr_open'
"""

# Remediations table — trust anchor; leaders click through to the real PR.
LIVE_RUNS_SQL = """
SELECT
  issue_number,
  issue_title,
  status,
  session_url,
  pr_url,
  ROUND(acus_consumed::NUMERIC, 3) AS acus_consumed,
  updated_at
FROM issue_runs
ORDER BY updated_at DESC
"""

# ── Column specs: (name, type, is_dttm, groupby, filterable) ────────────────

KPI_COLS = [
    ("prs_opened",       "BIGINT",  False, False, True),
    ("total_runs",       "BIGINT",  False, False, True),
    ("success_rate_pct", "NUMERIC", False, False, True),
    ("total_acus",       "NUMERIC", False, False, True),
    ("acus_per_pr",      "NUMERIC", False, False, True),
    ("est_hours_saved",  "NUMERIC", False, False, True),
]
ROI_COLS = [
    ("prs_opened",          "BIGINT",  False, False, True),
    ("est_hours_saved",     "NUMERIC", False, False, True),
    ("est_cost_saved_usd",  "NUMERIC", False, False, True),
    ("total_acus",          "NUMERIC", False, False, True),
    ("est_acu_cost_usd",    "NUMERIC", False, False, True),
    ("roi_multiple",        "NUMERIC", False, False, True),
    ("roi_hours_saved",     "NUMERIC", False, False, True),
]
STATUS_COLS = [
    ("status", "VARCHAR", False, True,  True),
    ("n",      "BIGINT",  False, False, True),
]
FAILURE_COLS = STATUS_COLS
CUMULATIVE_PRS_COLS = [
    ("hr",              "TIMESTAMP WITHOUT TIME ZONE", True,  False, True),
    ("prs_this_hour",   "BIGINT",                      False, False, True),
    ("cumulative_prs",  "BIGINT",                      False, False, True),
]
THROUGHPUT_COLS = [
    ("hr",   "TIMESTAMP WITHOUT TIME ZONE", True,  False, True),
    ("runs", "BIGINT",                      False, False, True),
]
ACUS_TIME_COLS = [
    ("hr",   "TIMESTAMP WITHOUT TIME ZONE", True,  False, True),
    ("acus", "NUMERIC",                     False, False, True),
]
TTP_DETAIL_COLS = [
    ("issue_number",  "INTEGER", False, True,  True),
    ("issue_title",   "VARCHAR", False, False, True),
    ("minutes_to_pr", "NUMERIC", False, False, True),
]
MEDIAN_TTP_COLS = [
    ("median_minutes", "NUMERIC", False, False, True),
]
WORK_CLASS_COLS = [
    ("work_class",   "VARCHAR", False, True,  True),
    ("total_runs",   "BIGINT",  False, False, True),
    ("prs_shipped",  "BIGINT",  False, False, True),
]
ANY_BURNDOWN_KPI_COLS = [
    ("any_burndown_cleared", "BIGINT", False, False, True),
]
ANY_BURNDOWN_TREND_COLS = [
    ("hr",               "TIMESTAMP WITHOUT TIME ZONE", True,  False, True),
    ("cleared_this_hour","BIGINT",                      False, False, True),
    ("cumulative_cleared","BIGINT",                     False, False, True),
]
LIVE_RUNS_COLS = [
    ("issue_number",  "INTEGER",                     False, True,  True),
    ("issue_title",   "VARCHAR",                     False, False, True),
    ("status",        "VARCHAR",                     False, True,  True),
    ("session_url",   "VARCHAR",                     False, False, False),
    ("pr_url",        "VARCHAR",                     False, False, False),
    ("acus_consumed", "DOUBLE PRECISION",            False, False, True),
    ("updated_at",    "TIMESTAMP WITHOUT TIME ZONE", True,  False, True),
]


# ── helpers ───────────────────────────────────────────────────────────────────

def _metric(col: str, agg: str = "MAX") -> dict:
    return {
        "expressionType": "SIMPLE",
        "column": {"column_name": col},
        "aggregate": agg,
        "label": col,
    }


def _params(viz: str, dataset_id: int, extra: dict) -> str:
    base = {"viz_type": viz, "datasource": f"{dataset_id}__table", "time_range": "No filter"}
    base.update(extra)
    return json.dumps(base)


def _build_position(chart_ids: list) -> str:
    """
    Builds a Superset v2 dashboard grid:
      KPI strip (5)  → [3,2,2,3,2] cols, h=18
      hdr + Work Shipped  → markdown + [5,7] cols, h=32
      hdr + Reliability   → markdown + [6,6] cols, h=32
      hdr + Velocity      → markdown + [8,4] cols, h=32
      hdr + Auth Quality  → markdown + [8,4] cols, h=32
    """
    kpi_ids = chart_ids[0:5]
    val_ids = chart_ids[5:7]
    rel_ids = chart_ids[7:9]
    vel_ids = chart_ids[9:11]
    roi_ids = chart_ids[11:13]

    grid_children = [
        "ROW-kpi",
        "ROW-hdr-1", "ROW-value",
        "ROW-hdr-2", "ROW-reliability",
        "ROW-hdr-3", "ROW-velocity",
        "ROW-hdr-4", "ROW-cost",
    ]
    pos: dict = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {
            "type": "GRID", "id": "GRID_ID",
            "children": grid_children, "parents": ["ROOT_ID"],
        },
    }

    def _row(row_id: str, child_ids: list, parents: Optional[list] = None) -> None:
        pos[row_id] = {
            "type": "ROW", "id": row_id,
            "children": child_ids,
            "parents": parents or ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }

    def _chart(cid: int, row_id: str, width: int, height: int) -> None:
        pos[f"CHART-{cid}"] = {
            "type": "CHART", "id": f"CHART-{cid}", "children": [],
            "parents": ["ROOT_ID", "GRID_ID", row_id],
            "meta": {"chartId": cid, "width": width, "height": height},
        }

    def _header(row_id: str, md_id: str, md_text: str) -> None:
        pos[row_id] = {
            "type": "ROW", "id": row_id,
            "children": [md_id],
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
        pos[md_id] = {
            "type": "MARKDOWN", "id": md_id, "children": [],
            "parents": ["ROOT_ID", "GRID_ID", row_id],
            "meta": {"code": md_text, "height": 8, "width": 12},
        }

    # ── KPI strip ─────────────────────────────────────────────────────────────
    _row("ROW-kpi", [f"CHART-{c}" for c in kpi_ids])
    for cid, w in zip(kpi_ids, [3, 2, 2, 3, 2]):
        _chart(cid, "ROW-kpi", w, 18)

    # ── Section 1: Work Shipped ───────────────────────────────────────────────
    _header(
        "ROW-hdr-1", "MARKDOWN-hdr-1",
        "## Section 1 — Work Shipped\n"
        "*Authorship-class issues Devin has put into review — the backlog Dependabot and "
        "codemods structurally cannot clear.  "
        "Click any `pr_url` to read the authored diff.  "
        "Click `session_url` to see Devin's reasoning.*",
    )
    _row("ROW-value", [f"CHART-{c}" for c in val_ids])
    _chart(val_ids[0], "ROW-value", 5, 32)
    _chart(val_ids[1], "ROW-value", 7, 32)

    # ── Section 2: Reliability ────────────────────────────────────────────────
    _header(
        "ROW-hdr-2", "MARKDOWN-hdr-2",
        "## Section 2 — Reliability\n"
        "*Can I trust it to run unattended?  "
        "The funnel shows where sessions succeed or drop off.  "
        "Failure breakdown shows whether it's timeouts or hard blocks.*",
    )
    _row("ROW-reliability", [f"CHART-{c}" for c in rel_ids])
    _chart(rel_ids[0], "ROW-reliability", 6, 32)
    _chart(rel_ids[1], "ROW-reliability", 6, 32)

    # ── Section 3: Velocity ───────────────────────────────────────────────────
    _header(
        "ROW-hdr-3", "MARKDOWN-hdr-3",
        "## Section 3 — Velocity\n"
        "*Is it faster than humans doing this?  "
        "Throughput per hour shows system capacity.  "
        "The table shows exact minutes-to-PR for every run.*",
    )
    _row("ROW-velocity", [f"CHART-{c}" for c in vel_ids])
    _chart(vel_ids[0], "ROW-velocity", 8, 32)
    _chart(vel_ids[1], "ROW-velocity", 4, 32)

    # ── Section 4: Authorship Quality ────────────────────────────────────────
    _header(
        "ROW-hdr-4", "MARKDOWN-hdr-4",
        "## Section 4 — Authorship Quality\n"
        "*The any-burndown panel is invisible quality work made visible: each point is an "
        "unsafe `any` cast eliminated by reasoning, not by a linter.  "
        "Work-class breakdown shows distribution across the three issue classes "
        "(any-burndown · frontend-types · connectors).*",
    )
    _row("ROW-cost", [f"CHART-{c}" for c in roi_ids])
    _chart(roi_ids[0], "ROW-cost", 8, 32)
    _chart(roi_ids[1], "ROW-cost", 4, 32)

    return json.dumps(pos)


# ── main setup routine ────────────────────────────────────────────────────────

def setup() -> None:
    from superset.app import create_app
    app = create_app()

    with app.app_context():
        from superset.extensions import db
        from superset.models.core import Database
        from superset.connectors.sqla.models import SqlaTable, TableColumn, SqlMetric
        from superset.models.slice import Slice
        from superset.models.dashboard import Dashboard

        # ── 1. Analytics DB connection ────────────────────────────────────────
        analytics_db = db.session.query(Database).filter_by(
            database_name="Remediation DB"
        ).first()
        if analytics_db is None:
            analytics_db = Database(
                database_name="Remediation DB",
                sqlalchemy_uri=ANALYTICS_DB_URI,
                expose_in_sqllab=True,
                allow_run_async=False,
                allow_ctas=False,
                allow_cvas=False,
                allow_dml=False,
            )
            for field in ("allow_file_upload", "allow_csv_upload"):
                if hasattr(analytics_db, field):
                    setattr(analytics_db, field, False)
                    break
            db.session.add(analytics_db)
            db.session.commit()
            log.info("Created database connection: Remediation DB")
        else:
            log.info("Database connection already exists: Remediation DB")

        # ── 2. Virtual datasets ───────────────────────────────────────────────
        def _dataset(name: str, sql: str, cols: list,
                     dttm_col: Optional[str] = None) -> SqlaTable:
            existing = db.session.query(SqlaTable).filter_by(
                table_name=name, database_id=analytics_db.id
            ).first()
            if existing:
                # Always refresh SQL so re-running picks up query changes
                existing.sql = sql.strip()
                if dttm_col:
                    existing.main_dttm_col = dttm_col
                # Add any columns that don't exist yet
                existing_col_names = {c.column_name for c in existing.columns}
                for col_name, col_type, is_dttm, groupby, filterable in cols:
                    if col_name not in existing_col_names:
                        db.session.add(TableColumn(
                            table_id=existing.id,
                            column_name=col_name,
                            type=col_type,
                            is_dttm=is_dttm,
                            groupby=groupby,
                            filterable=filterable,
                            is_active=True,
                        ))
                        log.info("Added missing column %s to dataset %s", col_name, name)
                db.session.commit()
                log.info("Updated dataset SQL: %s", name)
                return existing
            table = SqlaTable(
                table_name=name,
                database_id=analytics_db.id,
                database=analytics_db,
                sql=sql.strip(),
                main_dttm_col=dttm_col,
                filter_select_enabled=True,
            )
            db.session.add(table)
            db.session.flush()
            for col_name, col_type, is_dttm, groupby, filterable in cols:
                db.session.add(TableColumn(
                    table_id=table.id,
                    column_name=col_name,
                    type=col_type,
                    is_dttm=is_dttm,
                    groupby=groupby,
                    filterable=filterable,
                    is_active=True,
                ))
            db.session.add(SqlMetric(
                table_id=table.id,
                metric_name="count",
                expression="COUNT(*)",
                metric_type="count",
            ))
            db.session.commit()
            log.info("Created dataset: %s", name)
            return table

        kpi_ds           = _dataset("kpi_strip",            KPI_SQL,                KPI_COLS)
        roi_ds           = _dataset("roi_summary",           ROI_SQL,                ROI_COLS)
        status_ds        = _dataset("status_breakdown",      STATUS_SQL,             STATUS_COLS)
        failure_ds       = _dataset("failure_breakdown",     FAILURE_SQL,            FAILURE_COLS)
        cumpr_ds         = _dataset("cumulative_prs",        CUMULATIVE_PRS_SQL,     CUMULATIVE_PRS_COLS, "hr")
        thru_ds          = _dataset("throughput_hourly",     THROUGHPUT_SQL,         THROUGHPUT_COLS, "hr")
        acutime_ds       = _dataset("acus_over_time",        ACUS_OVER_TIME_SQL,     ACUS_TIME_COLS, "hr")
        ttp_det_ds       = _dataset("time_to_pr_detail",     TIME_TO_PR_DETAIL_SQL,  TTP_DETAIL_COLS)
        median_ds        = _dataset("median_time_to_pr",     MEDIAN_TTP_SQL,         MEDIAN_TTP_COLS)
        liverun_ds       = _dataset("live_runs",             LIVE_RUNS_SQL,          LIVE_RUNS_COLS, "updated_at")
        wc_ds            = _dataset("work_class_breakdown",  WORK_CLASS_SQL,         WORK_CLASS_COLS)
        ab_kpi_ds        = _dataset("any_burndown_kpi",      ANY_BURNDOWN_KPI_SQL,   ANY_BURNDOWN_KPI_COLS)
        ab_trend_ds      = _dataset("any_burndown_trend",    ANY_BURNDOWN_TREND_SQL, ANY_BURNDOWN_TREND_COLS, "hr")

        # ── 3. Charts ─────────────────────────────────────────────────────────
        def _chart(name: str, viz: str, ds: SqlaTable, extra: dict) -> Slice:
            existing = db.session.query(Slice).filter_by(slice_name=name).first()
            if existing:
                # Always refresh viz_type and params so re-running picks up changes
                existing.viz_type = viz
                existing.datasource_id = ds.id
                existing.params = _params(viz, ds.id, extra)
                db.session.commit()
                log.info("Updated chart: %s", name)
                return existing
            s = Slice(
                slice_name=name,
                viz_type=viz,
                datasource_id=ds.id,
                datasource_type="table",
                params=_params(viz, ds.id, extra),
                query_context="",
            )
            db.session.add(s)
            db.session.flush()
            db.session.commit()
            log.info("Created chart: %s", name)
            return s

        # — KPI strip (5 tiles) ───────────────────────────────────────────────
        c_prs = _chart(
            "Issues Authored", "big_number_total", kpi_ds,
            {"metric": _metric("prs_opened"),
             "subheader": "Authorship-class issues Devin has put into review",
             "y_axis_format": "SMART_NUMBER"},
        )
        c_rate = _chart(
            "any-burndown Cleared", "big_number_total", ab_kpi_ds,
            {"metric": _metric("any_burndown_cleared"),
             "subheader": "Unsafe any-casts eliminated — type safety backlog burned down",
             "y_axis_format": "SMART_NUMBER"},
        )
        c_ttp = _chart(
            "Median Time to PR", "big_number_total", median_ds,
            {"metric": _metric("median_minutes"),
             "subheader": "Median minutes from session start to PR open",
             "y_axis_format": ",.1f"},
        )
        c_hours = _chart(
            "Est. Engineer-Hours Saved", "big_number_total", kpi_ds,
            {"metric": _metric("est_hours_saved"),
             "subheader": "Hours freed from authorship-class backlog (2h/issue assumption)",
             "y_axis_format": ",.1f"},
        )
        c_acupr = _chart(
            "Success Rate", "big_number_total", kpi_ds,
            {"metric": _metric("success_rate_pct"),
             "subheader": "% of authorship sessions that shipped a PR",
             "y_axis_format": ".1f"},
        )

        # — Section 1: Value Delivered (2 charts) ─────────────────────────────
        c_cumpr = _chart(
            "Cumulative PRs Opened", "echarts_timeseries_line", cumpr_ds,
            {"metrics": [_metric("cumulative_prs")],
             "x_axis": "hr",
             "granularity_sqla": "hr",
             "row_limit": 10000,
             "show_legend": False,
             "x_axis_title": "Time",
             "y_axis_title": "Cumulative PRs"},
        )
        c_table = _chart(
            "Remediations", "table", liverun_ds,
            {"all_columns": [
                "issue_number", "issue_title", "status",
                "session_url", "pr_url", "acus_consumed", "updated_at",
             ],
             "order_by_cols": [],
             "row_limit": 200,
             "include_time": False,
             "table_timestamp_format": "smart_date"},
        )

        # — Section 2: Reliability (2 charts) ─────────────────────────────────
        c_funnel = _chart(
            "Status Funnel", "dist_bar", status_ds,
            {"metrics": [_metric("n")],
             "groupby": ["status"],
             "row_limit": 50,
             "y_axis_label": "Count",
             "x_axis_label": "Status",
             "show_legend": False},
        )
        c_fail = _chart(
            "Failure Breakdown", "dist_bar", failure_ds,
            {"metrics": [_metric("n")],
             "groupby": ["status"],
             "row_limit": 10,
             "y_axis_label": "Count",
             "x_axis_label": "Failure type",
             "show_legend": False},
        )

        # — Section 3: Velocity (2 charts) ────────────────────────────────────
        c_thru = _chart(
            "Throughput per Hour", "echarts_timeseries_line", thru_ds,
            {"metrics": [_metric("runs")],
             "x_axis": "hr",
             "granularity_sqla": "hr",
             "row_limit": 10000,
             "show_legend": False,
             "x_axis_title": "Hour",
             "y_axis_title": "Runs started"},
        )
        c_ttpd = _chart(
            "Time-to-PR by Run", "table", ttp_det_ds,
            {"all_columns": ["issue_number", "issue_title", "minutes_to_pr"],
             "order_by_cols": [],
             "row_limit": 200,
             "include_time": False},
        )

        # — Section 4: Authorship Quality — work-class breakdown + any-burndown trend ──
        c_acutime = _chart(
            "Work-Class Breakdown", "dist_bar", wc_ds,
            {"metrics": [_metric("prs_shipped")],
             "groupby": ["work_class"],
             "row_limit": 10,
             "y_axis_label": "PRs Shipped",
             "x_axis_label": "Work class",
             "show_legend": False},
        )
        c_roi = _chart(
            "any-burndown Trend", "echarts_timeseries_line", ab_trend_ds,
            {"metrics": [_metric("cumulative_cleared")],
             "x_axis": "hr",
             "granularity_sqla": "hr",
             "row_limit": 10000,
             "show_legend": False,
             "x_axis_title": "Time",
             "y_axis_title": "Cumulative any-casts eliminated"},
        )

        # ── 4. Dashboard ──────────────────────────────────────────────────────
        existing_dash = db.session.query(Dashboard).filter_by(
            slug="devin-remediation"
        ).first()
        if existing_dash:
            log.info("Dashboard already exists: %s", existing_dash.dashboard_title)
        else:
            all_slices = [
                # KPI strip
                c_prs, c_rate, c_ttp, c_hours, c_acupr,
                # Value
                c_cumpr, c_table,
                # Reliability
                c_funnel, c_fail,
                # Velocity
                c_thru, c_ttpd,
                # Cost / ROI
                c_acutime, c_roi,
            ]
            slice_ids = [s.id for s in all_slices]
            dash = Dashboard(
                dashboard_title="Devin Remediation — Leadership Dashboard",
                slug="devin-remediation",
                position_json=_build_position(slice_ids),
                slices=all_slices,
            )
            db.session.add(dash)
            db.session.commit()
            log.info("Created dashboard: %s (id=%d)", dash.dashboard_title, dash.id)

        log.info("Setup complete. Open http://localhost:8088 → admin / admin")


if __name__ == "__main__":
    setup()
