#!/bin/sh
# The omp agent's start: models.yml with one provider at the model relay (OpenAI Chat Completions, the relay token's
# variable as its key) that lists the profile's model with a fixed context size; config.yml that offers every tool,
# the gateway's included, as a tool of its own (not as a bash command) and waits at start for the gateway's tools;
# then omp offline, so it fetches no model catalog.
set -eu
export PI_CODING_AGENT_DIR="$HOME/.omp" TMPDIR="$HOME/tmp"
mkdir -p "$PI_CODING_AGENT_DIR" "$TMPDIR"
cat > "$PI_CODING_AGENT_DIR/models.yml" <<YML
providers:
  megoo:
    baseUrl: "$MEGOO_RELAY_URL"
    api: openai-completions
    auth: apiKey
    apiKey: MEGOO_RELAY_TOKEN
    models:
      - id: "$MEGOO_MODEL"
        contextWindow: 128000
YML
cat > "$PI_CODING_AGENT_DIR/config.yml" <<YML
tools:
  commands: false
mcp:
  startupTimeoutMs: 0
YML
exec omp --offline --model "megoo/$MEGOO_MODEL" acp
