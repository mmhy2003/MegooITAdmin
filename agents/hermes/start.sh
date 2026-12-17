#!/bin/sh
# The Hermes agent's start: config.yaml with a custom provider at the model relay (OpenAI Chat Completions, the relay
# token's variable as its key), the profile's model for the agent and for each of its side tasks, every tool offered as
# a tool of its own (the gateway's included, not behind tool_search), no update check and no model catalog, in a home
# only this user can open; then hermes acp, which starts its gateway daemon on 127.0.0.1.
set -eu
umask 077
export TMPDIR="$HOME/tmp"
mkdir -p "$HERMES_HOME" "$TMPDIR" "$XDG_RUNTIME_DIR"
{
    cat <<YML
model:
  provider: custom
  base_url: "$MEGOO_RELAY_URL"
  key_env: MEGOO_RELAY_TOKEN
  default: "$MEGOO_MODEL"
  api_mode: chat_completions
  context_length: 128000
tools:
  tool_search:
    enabled: "off"
updates:
  check: false
model_catalog:
  enabled: false
plugins:
  auto_update_check_hours: 0
auxiliary:
YML
    # The side tasks of Hermes v1.0.6's default config, each on the same provider and model.
    for task in vision compression approval review mcp title_generation memory_query_rewrite tts_audio_tags \
        voice_chat triage_specifier kanban_decomposer profile_describer goal_judge group_router curator monitor \
        background_review moa_reference moa_aggregator; do
        cat <<YML
  $task:
    provider: custom
    base_url: "$MEGOO_RELAY_URL"
    key_env: MEGOO_RELAY_TOKEN
    model: "$MEGOO_MODEL"
    api_mode: chat_completions
YML
    done
} > "$HERMES_HOME/config.yaml"
exec hermes acp
