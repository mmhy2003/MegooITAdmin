# The Claude Code agent image; ARG AGENT_VERSION is its pin, equal to the version in backend/app/agents/acp_agents.py.
# The launcher starts it as a sandbox: the Claude Code ACP adapter on stdin and stdout.
FROM node:22-slim
ARG AGENT_VERSION=0.118.1
RUN npm install -g --no-audit --no-fund @agentclientprotocol/claude-agent-acp@${AGENT_VERSION} \
    && npm cache clean --force
ENV HOME=/home/agent
COPY --chmod=0755 start.sh /usr/local/bin/megoo-start
ENTRYPOINT ["/usr/local/bin/megoo-start"]
