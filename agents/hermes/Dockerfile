# The Hermes agent image; ARG AGENT_VERSION is its pin, equal to the version in backend/app/agents/acp_agents.py and
# to the tag of the official image below, held by its index digest (linux/amd64 and linux/arm64). The launcher starts
# it as a sandbox: hermes acp on stdin and stdout, as the sandbox's user, without the image's s6 init.
ARG AGENT_VERSION=1.0.6
FROM nousresearch/hermes-agent:v1.0.6@sha256:31757ca295c4f050a47c2712bf9f2dcb5bc5d0ce3478c9709aa730d81388638b
# The image's own HERMES_WRITE_SAFE_ROOT and XDG_RUNTIME_DIR point at its data volume and /tmp: the agent writes in
# the workspace and the agent's home, and keeps its sockets in its home.
ENV HOME=/home/agent HERMES_HOME=/home/agent/.hermes HERMES_WRITE_SAFE_ROOT=/workspace:/home/agent \
    XDG_RUNTIME_DIR=/home/agent/.hermes/run
COPY --chmod=0755 start.sh /usr/local/bin/megoo-start
USER 65534:65534
ENTRYPOINT ["/usr/local/bin/megoo-start"]
