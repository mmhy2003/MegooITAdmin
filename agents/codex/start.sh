#!/bin/sh
# The Codex agent's start: one custom provider at the model relay (OpenAI Responses, the relay token as its key), the
# profile's model, full access inside the sandbox (the sandbox is the boundary), its home in the agent's home, no
# analytics.
set -eu
export CODEX_HOME="$HOME/.codex" TMPDIR="$HOME/tmp"
mkdir -p "$CODEX_HOME" "$TMPDIR"
CODEX_CONFIG=$(printf '{"model":"%s","model_provider":"megoo","model_providers":{"megoo":{"name":"MegooITAdmin model relay","base_url":"%s","wire_api":"responses","env_key":"MEGOO_RELAY_TOKEN"}},"analytics":{"enabled":false}}' "$MEGOO_MODEL" "$MEGOO_RELAY_URL")
export CODEX_CONFIG MODEL_PROVIDER=megoo INITIAL_AGENT_MODE=agent-full-access
exec codex-acp
