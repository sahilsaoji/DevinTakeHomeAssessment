#!/usr/bin/env python3
"""
generate_dashboard_zip.py — Generate superset/dashboard_export.zip without
needing Superset running. Produces a Superset 3.1.0-compatible export ZIP
that can be imported via:
  superset import_dashboards -p superset/dashboard_export.zip

Run from the repo root:
  python scripts/generate_dashboard_zip.py
"""

import io
import json
import os
import zipfile
from datetime import datetime

import yaml  # PyYAML — already in Superset; install locally with: pip install pyyaml

# ── Fixed UUIDs (stable across re-runs) ──────────────────────────────────────
DB_UUID          = "a1b2c3d4-0001-0001-0001-000000000001"
DS_KPI_UUID      = "a1b2c3d4-0002-0002-0002-000000000002"
DS_STATUS_UUID   = "a1b2c3d4-0003-0003-0003-000000000003"
DS_THRU_UUID     = "a1b2c3d4-0004-0004-0004-000000000004"
DS_TTP_UUID      = "a1b2c3d4-0005-0005-0005-000000000005"
DS_LIVE_UUID     = "a1b2c3d4-0006-0006-0006-000000000006"
CH_PRS_UUID      = "a1b2c3d4-0011-0011-0011-000000000011"
CH_RATE_UUID     = "a1b2c3d4-0012-0012-0012-000000000012"
CH_ACUS_UUID     = "a1b2c3d4-0013-0013-0013-000000000013"
CH_TOTAL_UUID    = "a1b2c3d4-0014-0014-0014-000000000014"
CH_STATUS_UUID   = "a1b2c3d4-0015-0015-0015-000000000015"
CH_THRU_UUID     = "a1b2c3d4-0016-0016-0016-000000000016"
CH_TTP_UUID      = "a1b2c3d4-0017-0017-0017-000000000017"
CH_LIVE_UUID     = "a1b2c3d4-0018-0018-0018-000000000018"
DASH_UUID        = "a1b2c3d4-0099-0099-0099-000000000099"

TS = datetime.utcnow().strftime("%Y%m%dT%H%M%S")
ROOT = f"dashboard_export_{TS}"

# ── SQL ───────────────────────────────────────────────────────────────────────
KPI_SQL = (
    "SELECT\n"
    "  COUNT(*) FILTER (WHERE status = 'pr_open')                                          AS prs_opened,\n"
    "  COUNT(*)                                                                             AS total_runs,\n"
    "  ROUND(100.0 * COUNT(*) FILTER (WHERE status = 'pr_open') / NULLIF(COUNT(*), 0), 1) AS success_rate_pct,\n"
    "  COALESCE(SUM(acus_consumed), 0)                                                     AS total_acus\n"
    "FROM issue_runs"
)
STATUS_SQL = "SELECT status, COUNT(*) AS n FROM issue_runs GROUP BY status ORDER BY n DESC"
THROUGHPUT_SQL = (
    "SELECT date_trunc('hour', created_at) AS hr, COUNT(*) AS runs\n"
    "FROM issue_runs GROUP BY 1 ORDER BY 1"
)
TTP_SQL = (
    "SELECT COALESCE(percentile_cont(0.5) WITHIN GROUP (ORDER BY secs), 0) AS median_secs\n"
    "FROM (\n"
    "  SELECT r.id, EXTRACT(EPOCH FROM (e2.ts - e1.ts)) AS secs\n"
    "  FROM issue_runs r\n"
    "  JOIN status_events e1 ON e1.run_id = r.id AND e1.status = 'session_created'\n"
    "  JOIN status_events e2 ON e2.run_id = r.id AND e2.status = 'pr_open'\n"
    ") t"
)
LIVE_SQL = (
    "SELECT issue_number, issue_title, status, session_url, pr_url, acus_consumed, updated_at\n"
    "FROM issue_runs ORDER BY updated_at DESC"
)


def _col(name, typ, is_dttm=False, groupby=False):
    return {
        "column_name": name, "verbose_name": name.replace("_", " ").title(),
        "is_dttm": is_dttm, "is_active": True, "type": typ,
        "advanced_data_type": None, "groupby": groupby, "filterable": True,
        "expression": "", "description": None, "python_date_format": None,
        "extra": "{}",
    }


def _metric():
    return {
        "metric_name": "count", "verbose_name": "", "metric_type": "count",
        "expression": "COUNT(*)", "description": None, "d3format": None,
        "warning_text": None, "extra": "{}",
    }


def _simple_metric(col, agg="MAX"):
    return {"expressionType": "SIMPLE", "column": {"column_name": col},
            "aggregate": agg, "label": col}


def _chart_params(viz, ds_uuid_placeholder, extra):
    base = {"viz_type": viz, "time_range": "No filter"}
    base.update(extra)
    return json.dumps(base)


# ── YAML builders ─────────────────────────────────────────────────────────────

def metadata_yaml():
    return yaml.dump({
        "version": "1.0.0",
        "type": "Dashboard",
        "timestamp": datetime.utcnow().isoformat() + "+00:00",
    })


def database_yaml():
    return yaml.dump({
        "database_name": "Remediation DB",
        "sqlalchemy_uri": "postgresql+psycopg2://devin:devin@postgres:5432/remediation",
        "cache_timeout": None,
        "expose_in_sqllab": True,
        "allow_run_async": False,
        "allow_ctas": False,
        "allow_cvas": False,
        "allow_dml": False,
        "allow_multi_schema_metadata_fetch": False,
        "allow_csv_upload": False,
        "extra": "{}",
        "uuid": DB_UUID,
        "version": "1.0.0",
    }, default_flow_style=False)


def dataset_yaml(name, sql, cols, uuid_, dttm_col=None):
    return yaml.dump({
        "table_name": name,
        "main_dttm_col": dttm_col,
        "description": f"Virtual dataset: {name}",
        "default_endpoint": None,
        "offset": 0,
        "cache_timeout": None,
        "schema": None,
        "sql": sql,
        "params": None,
        "template_params": None,
        "filter_select_enabled": True,
        "fetch_values_predicate": None,
        "extra": "{}",
        "uuid": uuid_,
        "metrics": [_metric()],
        "columns": cols,
        "version": "1.0.0",
        "database_uuid": DB_UUID,
    }, default_flow_style=False)


def chart_yaml(name, viz, params_str, ds_uuid, uuid_):
    return yaml.dump({
        "slice_name": name,
        "viz_type": viz,
        "params": params_str,
        "query_context": "",
        "cache_timeout": None,
        "uuid": uuid_,
        "version": "1.0.0",
        "dataset_uuid": ds_uuid,
    }, default_flow_style=False)


def dashboard_yaml(slice_uuids):
    # Placeholder layout — real chartId values are assigned at import time
    position = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID",
                    "children": ["ROW-kpi", "ROW-mid", "ROW-bot"],
                    "parents": ["ROOT_ID"]},
        "ROW-kpi": {"type": "ROW", "id": "ROW-kpi",
                    "children": ["CHART-a", "CHART-b", "CHART-c", "CHART-d"],
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        "ROW-mid": {"type": "ROW", "id": "ROW-mid",
                    "children": ["CHART-e", "CHART-f"],
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        "ROW-bot": {"type": "ROW", "id": "ROW-bot",
                    "children": ["CHART-g", "CHART-h"],
                    "parents": ["ROOT_ID", "GRID_ID"],
                    "meta": {"background": "BACKGROUND_TRANSPARENT"}},
        **{f"CHART-{k}": {"type": "CHART", "id": f"CHART-{k}", "children": [],
                           "parents": ["ROOT_ID", "GRID_ID", row],
                           "meta": {"width": w, "height": h, "sliceName": n}}
           for k, row, w, h, n in [
               ("a", "ROW-kpi", 3, 18, "PRs Opened"),
               ("b", "ROW-kpi", 3, 18, "Success Rate %"),
               ("c", "ROW-kpi", 3, 18, "Total ACUs Consumed"),
               ("d", "ROW-kpi", 3, 18, "Total Issues Processed"),
               ("e", "ROW-mid", 6, 32, "Status Breakdown"),
               ("f", "ROW-mid", 6, 32, "Throughput per Hour"),
               ("g", "ROW-bot", 4, 36, "Median Time to PR (sec)"),
               ("h", "ROW-bot", 8, 36, "Live Runs"),
           ]},
    }

    return yaml.dump({
        "dashboard_title": "Devin Remediation Overview",
        "description": "Engineering observability for the Devin AI remediation controller",
        "css": "",
        "slug": "devin-remediation",
        "uuid": DASH_UUID,
        "position": json.dumps(position),
        "metadata": "{}",
        "version": "1.0.0",
        "slices": [{"uuid": u} for u in slice_uuids],
    }, default_flow_style=False)


# ── ZIP writer ────────────────────────────────────────────────────────────────

def generate(output_path: str) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        def add(path, content):
            zf.writestr(f"{ROOT}/{path}", content)

        add("metadata.yaml", metadata_yaml())
        add("databases/Remediation_DB.yaml", database_yaml())

        datasets = [
            ("kpi_strip",        KPI_SQL,       DS_KPI_UUID,    None,
             [_col("prs_opened","BIGINT"), _col("total_runs","BIGINT"),
              _col("success_rate_pct","NUMERIC"), _col("total_acus","NUMERIC")]),
            ("status_breakdown", STATUS_SQL,    DS_STATUS_UUID, None,
             [_col("status","VARCHAR",groupby=True), _col("n","BIGINT")]),
            ("throughput_hourly",THROUGHPUT_SQL,DS_THRU_UUID,   "hr",
             [_col("hr","TIMESTAMP WITHOUT TIME ZONE",is_dttm=True), _col("runs","BIGINT")]),
            ("median_time_to_pr",TTP_SQL,       DS_TTP_UUID,    None,
             [_col("median_secs","DOUBLE PRECISION")]),
            ("live_runs",        LIVE_SQL,      DS_LIVE_UUID,   "updated_at",
             [_col("issue_number","INTEGER",groupby=True),
              _col("issue_title","VARCHAR"),
              _col("status","VARCHAR",groupby=True),
              _col("session_url","VARCHAR"),
              _col("pr_url","VARCHAR"),
              _col("acus_consumed","DOUBLE PRECISION"),
              _col("updated_at","TIMESTAMP WITHOUT TIME ZONE",is_dttm=True)]),
        ]
        for name, sql, uuid_, dttm, cols in datasets:
            add(f"datasets/Remediation_DB/{name}.yaml",
                dataset_yaml(name, sql, cols, uuid_, dttm))

        charts = [
            ("PRs Opened",             "big_number_total", DS_KPI_UUID,    CH_PRS_UUID,
             {"metric": _simple_metric("prs_opened"),
              "subheader": "Pull Requests opened by Devin", "y_axis_format": "SMART_NUMBER"}),
            ("Success Rate %",         "big_number_total", DS_KPI_UUID,    CH_RATE_UUID,
             {"metric": _simple_metric("success_rate_pct"),
              "subheader": "% of issues resolved with a PR", "y_axis_format": ".1f"}),
            ("Total ACUs Consumed",    "big_number_total", DS_KPI_UUID,    CH_ACUS_UUID,
             {"metric": _simple_metric("total_acus"),
              "subheader": "Devin compute units used", "y_axis_format": ",.2f"}),
            ("Total Issues Processed", "big_number_total", DS_KPI_UUID,    CH_TOTAL_UUID,
             {"metric": _simple_metric("total_runs"),
              "subheader": "Issues picked up by the controller", "y_axis_format": "SMART_NUMBER"}),
            ("Status Breakdown",       "dist-bar",          DS_STATUS_UUID, CH_STATUS_UUID,
             {"metrics": [_simple_metric("n")], "groupby": ["status"],
              "row_limit": 50, "show_legend": False}),
            ("Throughput per Hour",    "echarts_timeseries_line", DS_THRU_UUID, CH_THRU_UUID,
             {"metrics": [_simple_metric("runs")], "granularity_sqla": "hr",
              "row_limit": 10000, "show_legend": False}),
            ("Median Time to PR (sec)","big_number_total", DS_TTP_UUID,    CH_TTP_UUID,
             {"metric": _simple_metric("median_secs"),
              "subheader": "Median seconds from session start to PR", "y_axis_format": ",.0f"}),
            ("Live Runs",              "table",             DS_LIVE_UUID,   CH_LIVE_UUID,
             {"all_columns": ["issue_number","issue_title","status",
                              "session_url","pr_url","acus_consumed","updated_at"],
              "row_limit": 100, "include_time": False}),
        ]
        for name, viz, ds_uuid, chart_uuid, extra in charts:
            params = _chart_params(viz, ds_uuid, extra)
            safe_name = name.replace(" ", "_").replace("%", "Pct").replace("(", "").replace(")", "")
            add(f"charts/{safe_name}.yaml", chart_yaml(name, viz, params, ds_uuid, chart_uuid))

        slice_uuids = [c[3] for c in charts]
        add("dashboards/Devin_Remediation_Overview.yaml", dashboard_yaml(slice_uuids))

    with open(output_path, "wb") as f:
        f.write(buf.getvalue())
    print(f"Written: {output_path}  ({len(buf.getvalue()):,} bytes)")


if __name__ == "__main__":
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = os.path.join(repo_root, "superset", "dashboard_export.zip")
    generate(out)
