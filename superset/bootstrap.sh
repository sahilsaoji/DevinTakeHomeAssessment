#!/bin/bash
# Superset one-shot bootstrap. Runs as superset-init service on first `docker compose up`.
# Idempotent: safe to re-run.
set -e

echo "==> superset db upgrade"
superset db upgrade

echo "==> creating admin user (admin/admin — demo only)"
superset fab create-admin \
  --username admin \
  --firstname Admin \
  --lastname User \
  --email admin@example.com \
  --password admin 2>&1 | grep -v "already exists" || true

echo "==> superset init (roles, permissions)"
superset init

echo "==> creating dashboard programmatically"
python /app/pythonpath/setup_superset.py

echo "==> bootstrap complete — Superset is ready"
