#!/bin/sh
# Applies every pending migration and sets the API, collector, logs, executor, gateway, agent worker, model relay and
# indexer roles' passwords, all as the owner (DATABASE_OWNER_URL), then starts the server as megooitadmin_api
# (DATABASE_URL). Run one backend replica: two that start together would migrate at the same time.
set -e

echo "Applying database migrations..."
alembic upgrade head

echo "Setting passwords of the API, collector, logs, executor, gateway, agent worker, model relay and indexer roles..."
python -m app.core.db_roles

# On a fresh install every start logs a new code, which replaces the last one. Once an account exists, this says nothing.
echo "Checking for a setup code..."
python -m app.auth.cli setup-code --if-no-account

# The server may only search: it gets the search key, worked out of the master key, and never the master key.
if [ -n "${MEILI_MASTER_KEY:-}" ]; then
    MEILI_KEY="$(python -m app.search.keys search)"
    export MEILI_KEY
fi

# The server never holds the owner's password, the collector's, the logs worker's, the executor's, the gateway's, the
# agent worker's, the model relay's or the indexer's. docker compose exec still gets them (make migrate).
unset DATABASE_OWNER_URL DATABASE_COLLECTOR_URL DATABASE_LOGS_URL DATABASE_EXECUTOR_URL DATABASE_GATEWAY_URL \
    DATABASE_AGENT_URL DATABASE_RELAY_URL DATABASE_INDEXER_URL MEILI_MASTER_KEY
exec "$@"
