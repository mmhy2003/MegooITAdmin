# MegooITAdmin's entry point. Run `make` for the list of targets. Recipes need a POSIX shell: on Windows,
# run make from Git Bash.
#
# Without STACK, the stack targets act on the real instance: project megooitadmin, port 80, .env.
# STACK=dev or STACK=e2e acts on megooitadmin-dev (port 8080) or megooitadmin-e2e (port 8081) instead,
# with the throwaway values of tools/stacks/<STACK>.env. Those never read .env.

.DEFAULT_GOAL := help
.PHONY: help .env up upgrade down logs migrate shell-backend migration test test-security release-check setup-code reset-mfa reset-password ssh-public-key ssh-commands-key reindex fake-server-swap

RUNNER := megoocolab-runner
VERSIONS := backend/migrations/versions

ifeq ($(STACK),)
# The switch: the line SANDBOXES=on in .env adds docker-compose.sandboxes.yml, the launcher that starts ACP agents
# in throwaway sandboxes, the model relay and an isolated sandbox network. That network needs Docker Engine 28 or
# newer. Without the line, the real instance runs docker-compose.yml alone, and --remove-orphans then stops the
# launcher and the relay of an instance that turned the switch off.
SANDBOX_FILES := $(if $(shell grep -qx 'SANDBOXES=on' .env 2>/dev/null && echo on),-f docker-compose.yml -f docker-compose.sandboxes.yml)
COMPOSE := docker compose$(if $(SANDBOX_FILES), $(SANDBOX_FILES))
ENV_FILE := .env
# The real instance runs the published images: up pulls only what is missing, upgrade pulls the newest. The four
# agent images run in no service but as the launcher's sandboxes: only with SANDBOXES=on, up and upgrade pull them
# too (the profile agents of docker-compose.sandboxes.yml).
UP := up -d --wait --wait-timeout 300 --remove-orphans
else ifeq ($(filter-out dev e2e,$(STACK))$(word 2,$(STACK)),)
# The dev and e2e stacks build the images from this checkout (docker-compose.build.yml) and also run the fake
# server (tools/fake-server) and the fake desktop (tools/fake-desktop), on the servers network. They always run the
# sandboxes (docker-compose.sandboxes.yml, Docker Engine 28 or newer) with the probe agent and local images
# (tools/sandbox).
COMPOSE := docker compose -p megooitadmin-$(STACK) --env-file tools/stacks/$(STACK).env -f docker-compose.yml -f docker-compose.build.yml -f tools/fake-server/docker-compose.stack.yml -f tools/fake-desktop/docker-compose.stack.yml -f docker-compose.sandboxes.yml -f tools/sandbox/docker-compose.stack.yml
ENV_FILE :=
UP := up -d --build --wait --wait-timeout 300
else
$(error STACK must be dev or e2e)
endif

help:
	@echo "Usage: make <target> [STACK=dev|STACK=e2e]"
	@echo ""
	@echo "  up                     Start the stack and wait until it is healthy (creates or completes .env first). The real instance pulls missing images; STACK=dev|e2e builds from this checkout"
	@echo "  upgrade                Pull the newest images of the release in .env and restart (git pull first; real instance only)"
	@echo "  down                   Stop the stack. The database volume stays"
	@echo "  logs                   Follow the logs of the stack"
	@echo "  migrate                Apply the migrations in the running backend"
	@echo "  shell-backend          Open a shell in the running backend"
	@echo "  setup-code             Print a new one-time setup code (only before the first account exists)"
	@echo "  reset-mfa email=<email>       Make <email> set up a new authenticator at the next sign-in"
	@echo "  reset-password email=<email>  Set a new password for <email> and unlock the account"
	@echo "  ssh-public-key         Print the platform's SSH public key, for the megoo account's authorized_keys"
	@echo "  ssh-commands-key       Print the commands key, for a command account's authorized_keys"
	@echo "  reindex                Rebuild the search index while search keeps working"
	@echo "  fake-server-swap       Give the stack's fake server new host keys (needs STACK=dev or STACK=e2e)"
	@echo "  migration name=<name>  Create the next numbered migration on the scratch database"
	@echo "  test                   Run every backend, frontend and stack check"
	@echo "  test-security          Run the security suites"
	@echo "  release-check          Check the versions and the release plan"
	@echo ""
	@echo "Without STACK, up, upgrade, down, logs, migrate, shell-backend, setup-code, reset-mfa, reset-password, ssh-public-key, ssh-commands-key and reindex act on the real instance."

# Only the real instance reads .env. A missing file is created with the nine passwords, the seven vault door tokens,
# the gateway's session key, the executor's door token, the relay tokens' key, the launcher's door token and
# Meilisearch's master key. A file without POSTGRES_API_PASSWORD, POSTGRES_COLLECTOR_PASSWORD, POSTGRES_LOGS_PASSWORD,
# POSTGRES_EXECUTOR_PASSWORD, VAULT_TOKEN_BACKEND, VAULT_TOKEN_COLLECTOR, VAULT_TOKEN_LOGS, POSTGRES_GATEWAY_PASSWORD,
# GATEWAY_SESSION_KEY, VAULT_TOKEN_GATEWAY, EXECUTOR_TOKEN, POSTGRES_AGENT_PASSWORD, VAULT_TOKEN_AGENT,
# POSTGRES_RELAY_PASSWORD, VAULT_TOKEN_RELAY, RELAY_SESSION_KEY, LAUNCHER_TOKEN, POSTGRES_INDEXER_PASSWORD,
# VAULT_TOKEN_INDEXER or MEILI_MASTER_KEY gets the missing line appended. No line is ever changed or removed: an older
# file keeps its AUTH_SECRET_KEY, which the backend's re-seal reads once, but that key is never written.
.env:
	@if [ ! -e .env ]; then \
		pw=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); api=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
		col=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
		logs=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); exe=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
		vback=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); vcol=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		vlogs=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		gw=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); gwkey=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		vgw=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); exetok=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		agent=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); vagent=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		relay=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); vrelay=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		relaykey=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); launch=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		idx=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); vidx=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		meili=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
		if ! printf '%s%s%s%s%s%s%s%s%s%s%s%s%s%s%s%s%s%s%s%s%s' "$$pw" "$$api" "$$col" "$$logs" "$$exe" "$$vback" "$$vcol" "$$vlogs" "$$gw" "$$gwkey" "$$vgw" "$$exetok" "$$agent" "$$vagent" "$$relay" "$$vrelay" "$$relaykey" "$$launch" "$$idx" "$$vidx" "$$meili" | grep -Eqx '[0-9a-f]{1056}'; then \
			echo "Could not read a random password from /dev/urandom: .env was not written." >&2; exit 1; \
		fi; \
		(umask 077; printf 'POSTGRES_PASSWORD=%s\nPOSTGRES_API_PASSWORD=%s\nPOSTGRES_COLLECTOR_PASSWORD=%s\nPOSTGRES_LOGS_PASSWORD=%s\nPOSTGRES_EXECUTOR_PASSWORD=%s\nVAULT_TOKEN_BACKEND=%s\nVAULT_TOKEN_COLLECTOR=%s\nVAULT_TOKEN_LOGS=%s\nPOSTGRES_GATEWAY_PASSWORD=%s\nGATEWAY_SESSION_KEY=%s\nVAULT_TOKEN_GATEWAY=%s\nEXECUTOR_TOKEN=%s\nPOSTGRES_AGENT_PASSWORD=%s\nVAULT_TOKEN_AGENT=%s\nPOSTGRES_RELAY_PASSWORD=%s\nVAULT_TOKEN_RELAY=%s\nRELAY_SESSION_KEY=%s\nLAUNCHER_TOKEN=%s\nPOSTGRES_INDEXER_PASSWORD=%s\nVAULT_TOKEN_INDEXER=%s\nMEILI_MASTER_KEY=%s\n' "$$pw" "$$api" "$$col" "$$logs" "$$exe" "$$vback" "$$vcol" "$$vlogs" "$$gw" "$$gwkey" "$$vgw" "$$exetok" "$$agent" "$$vagent" "$$relay" "$$vrelay" "$$relaykey" "$$launch" "$$idx" "$$vidx" "$$meili" > .env); \
		echo "Created .env with new database passwords, the vault door's tokens, the gateway's session key, the executor's door token, the relay tokens' key, the launcher's door token and Meilisearch's master key. Keep this file: the database keeps the owner's password it was first started with."; \
	else \
		if ! grep -q '^POSTGRES_API_PASSWORD=' .env; then \
			api=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$api" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_API_PASSWORD=%s\n' "$$api" >> .env; \
			echo "Added POSTGRES_API_PASSWORD to .env: the backend now serves as the restricted role megooitadmin_api."; \
		fi; \
		if ! grep -q '^POSTGRES_COLLECTOR_PASSWORD=' .env; then \
			col=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$col" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_COLLECTOR_PASSWORD=%s\n' "$$col" >> .env; \
			echo "Added POSTGRES_COLLECTOR_PASSWORD to .env: the collector writes samples as the restricted role megooitadmin_collector."; \
		fi; \
		if ! grep -q '^POSTGRES_LOGS_PASSWORD=' .env; then \
			logs=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$logs" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_LOGS_PASSWORD=%s\n' "$$logs" >> .env; \
			echo "Added POSTGRES_LOGS_PASSWORD to .env: the logs worker reads servers as the restricted role megooitadmin_logs."; \
		fi; \
		if ! grep -q '^POSTGRES_EXECUTOR_PASSWORD=' .env; then \
			exe=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$exe" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_EXECUTOR_PASSWORD=%s\n' "$$exe" >> .env; \
			echo "Added POSTGRES_EXECUTOR_PASSWORD to .env: the executor opens stored secrets as the restricted role megooitadmin_executor."; \
		fi; \
		if ! grep -q '^VAULT_TOKEN_BACKEND=' .env; then \
			vback=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$vback" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'VAULT_TOKEN_BACKEND=%s\n' "$$vback" >> .env; \
			echo "Added VAULT_TOKEN_BACKEND to .env: the backend asks the executor's vault door with it."; \
		fi; \
		if ! grep -q '^VAULT_TOKEN_COLLECTOR=' .env; then \
			vcol=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$vcol" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'VAULT_TOKEN_COLLECTOR=%s\n' "$$vcol" >> .env; \
			echo "Added VAULT_TOKEN_COLLECTOR to .env: the collector asks the executor's vault door with it."; \
		fi; \
		if ! grep -q '^VAULT_TOKEN_LOGS=' .env; then \
			vlogs=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$vlogs" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'VAULT_TOKEN_LOGS=%s\n' "$$vlogs" >> .env; \
			echo "Added VAULT_TOKEN_LOGS to .env: the logs worker asks the executor's vault door with it."; \
		fi; \
		if ! grep -q '^POSTGRES_GATEWAY_PASSWORD=' .env; then \
			gw=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$gw" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_GATEWAY_PASSWORD=%s\n' "$$gw" >> .env; \
			echo "Added POSTGRES_GATEWAY_PASSWORD to .env: the gateway reads as the restricted role megooitadmin_gateway."; \
		fi; \
		if ! grep -q '^GATEWAY_SESSION_KEY=' .env; then \
			gwkey=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$gwkey" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random key from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'GATEWAY_SESSION_KEY=%s\n' "$$gwkey" >> .env; \
			echo "Added GATEWAY_SESSION_KEY to .env: the gateway checks agent sessions' tokens with it."; \
		fi; \
		if ! grep -q '^VAULT_TOKEN_GATEWAY=' .env; then \
			vgw=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$vgw" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'VAULT_TOKEN_GATEWAY=%s\n' "$$vgw" >> .env; \
			echo "Added VAULT_TOKEN_GATEWAY to .env: the gateway asks the executor's vault door with it."; \
		fi; \
		if ! grep -q '^EXECUTOR_TOKEN=' .env; then \
			exetok=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$exetok" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'EXECUTOR_TOKEN=%s\n' "$$exetok" >> .env; \
			echo "Added EXECUTOR_TOKEN to .env: the gateway asks the executor to run approved commands with it."; \
		fi; \
		if ! grep -q '^POSTGRES_AGENT_PASSWORD=' .env; then \
			agent=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$agent" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_AGENT_PASSWORD=%s\n' "$$agent" >> .env; \
			echo "Added POSTGRES_AGENT_PASSWORD to .env: the agent worker reads sessions as the restricted role megooitadmin_agent."; \
		fi; \
		if ! grep -q '^VAULT_TOKEN_AGENT=' .env; then \
			vagent=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$vagent" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'VAULT_TOKEN_AGENT=%s\n' "$$vagent" >> .env; \
			echo "Added VAULT_TOKEN_AGENT to .env: the agent worker asks the executor's vault door with it."; \
		fi; \
		if ! grep -q '^POSTGRES_RELAY_PASSWORD=' .env; then \
			relay=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$relay" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_RELAY_PASSWORD=%s\n' "$$relay" >> .env; \
			echo "Added POSTGRES_RELAY_PASSWORD to .env: the model relay reads sessions as the restricted role megooitadmin_relay."; \
		fi; \
		if ! grep -q '^VAULT_TOKEN_RELAY=' .env; then \
			vrelay=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$vrelay" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'VAULT_TOKEN_RELAY=%s\n' "$$vrelay" >> .env; \
			echo "Added VAULT_TOKEN_RELAY to .env: the model relay asks the executor's vault door with it."; \
		fi; \
		if ! grep -q '^RELAY_SESSION_KEY=' .env; then \
			relaykey=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$relaykey" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random key from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'RELAY_SESSION_KEY=%s\n' "$$relaykey" >> .env; \
			echo "Added RELAY_SESSION_KEY to .env: the agent worker and the model relay sign and check relay tokens with it."; \
		fi; \
		if ! grep -q '^LAUNCHER_TOKEN=' .env; then \
			launch=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$launch" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'LAUNCHER_TOKEN=%s\n' "$$launch" >> .env; \
			echo "Added LAUNCHER_TOKEN to .env: the agent worker opens sandboxes at the launcher's door with it."; \
		fi; \
		if ! grep -q '^POSTGRES_INDEXER_PASSWORD=' .env; then \
			idx=$$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$idx" | grep -Eqx '[0-9a-f]{32}'; then \
				echo "Could not read a random password from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'POSTGRES_INDEXER_PASSWORD=%s\n' "$$idx" >> .env; \
			echo "Added POSTGRES_INDEXER_PASSWORD to .env: the indexer reads what search shows as the restricted role megooitadmin_indexer."; \
		fi; \
		if ! grep -q '^VAULT_TOKEN_INDEXER=' .env; then \
			vidx=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$vidx" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random token from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'VAULT_TOKEN_INDEXER=%s\n' "$$vidx" >> .env; \
			echo "Added VAULT_TOKEN_INDEXER to .env: the indexer asks the executor's vault door with it."; \
		fi; \
		if ! grep -q '^MEILI_MASTER_KEY=' .env; then \
			meili=$$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n'); \
			if ! printf '%s' "$$meili" | grep -Eqx '[0-9a-f]{64}'; then \
				echo "Could not read a random key from /dev/urandom: .env was not changed." >&2; exit 1; \
			fi; \
			if [ -s .env ] && [ -n "$$(tail -c 1 .env)" ]; then echo >> .env; fi; \
			printf 'MEILI_MASTER_KEY=%s\n' "$$meili" >> .env; \
			echo "Added MEILI_MASTER_KEY to .env: Meilisearch, the backend and the indexer work out the search keys with it."; \
		fi; \
	fi

up: $(ENV_FILE)
ifneq ($(SANDBOX_FILES),)
	$(COMPOSE) --profile agents pull --policy missing
endif
	$(COMPOSE) $(UP)
ifneq ($(STACK),)
	$(COMPOSE) exec -T backend python -m app.ssh.cli public-key | $(COMPOSE) exec -T fake-server authorize-key
endif

# Pulls every image of the stack (MEGOOITADMIN_VERSION in .env, latest by default), the agent images only with
# SANDBOXES=on, and restarts what changed. Run git pull first, so the Compose file belongs to the same release.
# Caddy always gets a new container: Compose sees no change when git pull brought a new caddy/Caddyfile, and the old
# container would keep its old settings.
upgrade: $(ENV_FILE)
ifneq ($(STACK),)
	@echo "make upgrade acts on the real instance only: the dev and e2e stacks build from the checkout, use make up STACK=$(STACK)" >&2; exit 1
endif
	$(COMPOSE)$(if $(SANDBOX_FILES), --profile agents) pull
	$(COMPOSE) $(UP)
	$(COMPOSE) up -d --wait --wait-timeout 300 --no-deps --force-recreate caddy

# Never with -v: the database volume holds the data.
down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

migrate:
	$(COMPOSE) exec backend alembic upgrade head

shell-backend:
	$(COMPOSE) exec backend bash

setup-code:
	$(COMPOSE) exec backend python -m app.auth.cli setup-code

# The email is checked by the shell from the environment, before make puts it into a command.
reset-mfa:
	@case "$$email" in ''|*[!A-Za-z0-9.@_+-]*|*@*@*) echo "make reset-mfa needs an email, for example: make reset-mfa email=owner@example.com" >&2; exit 1;; esac
	$(COMPOSE) exec backend python -m app.auth.cli reset-mfa "$(email)"

reset-password:
	@case "$$email" in ''|*[!A-Za-z0-9.@_+-]*|*@*@*) echo "make reset-password needs an email, for example: make reset-password email=owner@example.com" >&2; exit 1;; esac
	$(COMPOSE) exec backend python -m app.auth.cli reset-password "$(email)"

ssh-public-key:
	$(COMPOSE) exec -T backend python -m app.ssh.cli public-key

ssh-commands-key:
	$(COMPOSE) exec -T backend python -m app.ssh.cli public-key --commands

reindex:
	$(COMPOSE) exec -T backend python -m app.search.cli reindex

# Only a dev or e2e stack has a fake server.
fake-server-swap:
	@if [ -z "$(STACK)" ]; then echo "make fake-server-swap needs STACK=dev or STACK=e2e: the real instance has no fake server." >&2; exit 1; fi
	$(COMPOSE) exec -T fake-server swap-host-key

# The highest migration number plus one, with four digits. The leading 1 keeps 0008 from being read as octal.
LAST_MIGRATION = $(lastword $(sort $(foreach file,$(notdir $(wildcard $(VERSIONS)/[0-9][0-9][0-9][0-9]_*.py)),$(firstword $(subst _, ,$(file))))))
NEXT_MIGRATION = $(shell printf '%04d' $$((1$(or $(LAST_MIGRATION),0000) - 10000 + 1)))
REQUIRE_RUNNER = @command -v $(RUNNER) >/dev/null 2>&1 || { echo "make $@ needs $(RUNNER) on PATH: it starts the throwaway databases of the checks." >&2; exit 1; }

# The name is checked by the shell from the environment, before make puts it into a command.
migration:
	@case "$$name" in ''|[!a-z]*|*[!a-z0-9_]*) echo "make migration needs a name of a-z, 0-9 and _ that starts with a letter, for example: make migration name=add_users" >&2; exit 1;; esac
	$(REQUIRE_RUNNER)
	cd backend && $(RUNNER) services run migrate -- sh -c 'uv run alembic upgrade head && uv run alembic revision --autogenerate --rev-id $(NEXT_MIGRATION) -m "$(subst _, ,$(name))"'

test:
	$(REQUIRE_RUNNER)
	cd backend && $(RUNNER) services run test -- uv run pytest -n auto
	cd frontend && if [ ! -d node_modules ]; then npm ci; fi && npx tsc --noEmit && npm test
	cd backend && $(RUNNER) services run image -- uv run pytest -m docker
	cd frontend && $(RUNNER) services run web -- npm run test:image
	cd backend && $(RUNNER) services run stack -- uv run pytest -m stack

test-security:
	$(REQUIRE_RUNNER)
	cd backend && $(RUNNER) services run test -- uv run pytest -n auto tests/security

release-check:
	python tools/release/versions.py check
	python tools/release/versions.py plan
