#!/bin/sh
# Applies every pending migration and sets the API, collector, logs, executor, gateway, agent worker and model relay
# roles' passwords, all as the owner (DATABASE_OWNER_URL), then starts the server as megooitadmin_api (DATABASE_URL).
# Run one backend replica: two that start together would migrate at the same time.
set -e

echo "Applying database migrations..."
alembic upgrade head

echo "Setting the passwords of the API, collector, logs, executor, gateway, agent worker and model relay roles..."
python -m app.core.db_roles

# On a fresh install every start logs a new code, which replaces the last one. Once an account exists, this says nothing.
echo "Checking for a setup code..."
python -m app.auth.cli setup-code --if-no-account

# The server never holds the owner's password, the collector's, the logs worker's, the executor's, the gateway's, the
# agent worker's or the model relay's. docker compose exec still gets them (make migrate).
unset DATABASE_OWNER_URL DATABASE_COLLECTOR_URL DATABASE_LOGS_URL DATABASE_EXECUTOR_URL DATABASE_GATEWAY_URL \
    DATABASE_AGENT_URL DATABASE_RELAY_URL
exec "$@"
