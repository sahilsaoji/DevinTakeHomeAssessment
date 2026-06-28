#!/bin/bash
# Creates additional Postgres databases listed in POSTGRES_MULTIPLE_DATABASES.
# Runs automatically as part of the postgres container's initdb entrypoint.
set -e

if [ -n "$POSTGRES_MULTIPLE_DATABASES" ]; then
  echo "Creating additional databases: $POSTGRES_MULTIPLE_DATABASES"
  for db in $(echo "$POSTGRES_MULTIPLE_DATABASES" | tr ',' ' '); do
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
      SELECT 'CREATE DATABASE $db' WHERE NOT EXISTS (
        SELECT FROM pg_database WHERE datname = '$db'
      )\gexec
      GRANT ALL PRIVILEGES ON DATABASE $db TO $POSTGRES_USER;
EOSQL
  done
  echo "Additional databases created."
fi
