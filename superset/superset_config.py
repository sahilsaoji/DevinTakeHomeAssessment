import os

# Superset metadata database (internal: users, charts, dashboards)
SQLALCHEMY_DATABASE_URI = os.environ.get(
    "SQLALCHEMY_DATABASE_URI",
    "postgresql+psycopg2://devin:devin@postgres:5432/superset",
)

SECRET_KEY = os.environ.get("SUPERSET_SECRET_KEY", "demo-secret-change-in-prod")

# Increase timeouts so large Superset queries don't time out on first load
SQLLAB_TIMEOUT = 300
SUPERSET_WEBSERVER_TIMEOUT = 300

# Allow the table chart to render clickable URLs (session_url, pr_url)
TALISMAN_ENABLED = False

FEATURE_FLAGS = {
    "ENABLE_TEMPLATE_PROCESSING": False,
    "DASHBOARD_NATIVE_FILTERS": True,
    "DASHBOARD_CROSS_FILTERS": True,
}
