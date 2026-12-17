#!/bin/sh
# The Claude Code agent's start: the model relay as Anthropic's API, the relay token as the bearer token, the profile's
# model for every call, its settings and temp files in the agent's home, the gateway's tools offered upfront (no tool
# search: a model server behind the relay need not know its tool_reference blocks), and nothing it sends home.
set -eu
export CLAUDE_CONFIG_DIR="$HOME/.claude" TMPDIR="$HOME/tmp"
mkdir -p "$CLAUDE_CONFIG_DIR" "$TMPDIR"
export ANTHROPIC_BASE_URL="$MEGOO_RELAY_URL" ANTHROPIC_AUTH_TOKEN="$MEGOO_RELAY_TOKEN"
export ANTHROPIC_MODEL="$MEGOO_MODEL" ANTHROPIC_DEFAULT_HAIKU_MODEL="$MEGOO_MODEL"
export ENABLE_TOOL_SEARCH=false
export DISABLE_TELEMETRY=1 DISABLE_AUTOUPDATER=1 DISABLE_ERROR_REPORTING=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
exec claude-agent-acp
