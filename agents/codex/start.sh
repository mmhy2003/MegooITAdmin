#!/bin/sh
# The Codex agent's start: one custom provider at the model relay (OpenAI Responses, the relay token as its key), the
# profile's model, full access inside the sandbox (the sandbox is the boundary), its home in the agent's home, no
# analytics, and a tool answer kept whole up to the gateway's largest (256 KiB, about 65536 tokens): Codex's own
# limit cuts the middle out of a longer one, a process list's rows included.
set -eu
export CODEX_HOME="$HOME/.codex" TMPDIR="$HOME/tmp"
mkdir -p "$CODEX_HOME" "$TMPDIR"
CODEX_CONFIG=$(printf '{"model":"%s","model_provider":"megoo","model_providers":{"megoo":{"name":"MegooITAdmin model relay","base_url":"%s","wire_api":"responses","env_key":"MEGOO_RELAY_TOKEN"}},"analytics":{"enabled":false},"tool_output_token_limit":65536}' "$MEGOO_MODEL" "$MEGOO_RELAY_URL")
export CODEX_CONFIG MODEL_PROVIDER=megoo INITIAL_AGENT_MODE=agent-full-access
exec codex-acp
