# The omp agent image; ARG AGENT_VERSION is its pin, equal to the version in backend/app/agents/acp_agents.py, and the
# two OMP_SHA256 arguments the SHA-256 of that release's Linux binaries. The launcher starts it as a sandbox: omp acp
# on stdin and stdout.
FROM debian:bookworm-slim
ARG AGENT_VERSION=19.7.0
ARG TARGETARCH
ARG OMP_SHA256_AMD64=105989583211dddb13a9c56c0e671f380e33f15ab7f7e4a04250e7eaa441a216
ARG OMP_SHA256_ARM64=00f305e4c1f233ff96893ed0c2483a00caa2b73277da087e3d6284c4c9372435
RUN set -eu \
    && case "$TARGETARCH" in \
         amd64) asset=omp-linux-x64; sha="$OMP_SHA256_AMD64" ;; \
         arm64) asset=omp-linux-arm64; sha="$OMP_SHA256_ARM64" ;; \
         *) echo "no omp binary for $TARGETARCH" >&2; exit 1 ;; \
       esac \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && curl -fsSL -o /usr/local/bin/omp \
         "https://github.com/can1357/oh-my-pi/releases/download/v${AGENT_VERSION}/${asset}" \
    && echo "$sha  /usr/local/bin/omp" | sha256sum -c - \
    && chmod 0755 /usr/local/bin/omp \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*
ENV HOME=/home/agent
COPY --chmod=0755 start.sh /usr/local/bin/megoo-start
ENTRYPOINT ["/usr/local/bin/megoo-start"]
