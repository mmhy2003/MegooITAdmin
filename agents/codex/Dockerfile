# The Codex agent image; ARG AGENT_VERSION is its pin, equal to the version in backend/app/agents/acp_agents.py, and
# ARG CODEX_VERSION the Codex it runs. The launcher starts it as a sandbox: the Codex ACP adapter on stdin and stdout.
FROM node:22-slim
ARG AGENT_VERSION=2.16.1
ARG CODEX_VERSION=0.178.0
RUN npm install -g --no-audit --no-fund @agentclientprotocol/codex-acp@${AGENT_VERSION} @openai/codex@${CODEX_VERSION} \
    && npm cache clean --force
# The build fails unless the adapter, from its own directory, finds the pinned Codex.
RUN cd "$(npm root -g)/@agentclientprotocol/codex-acp" \
    && resolved=$(node -p "require(require.resolve('@openai/codex/package.json')).version") \
    && echo "codex-acp resolves @openai/codex $resolved" \
    && test "$resolved" = "$CODEX_VERSION"
ENV HOME=/home/agent
COPY --chmod=0755 start.sh /usr/local/bin/megoo-start
ENTRYPOINT ["/usr/local/bin/megoo-start"]
