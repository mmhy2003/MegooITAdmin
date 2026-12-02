# The fake desktop of the tests and the dev stacks: an X screen served over RDP with NLA (FreeRDP's shadow server,
# a self-signed certificate) and over VNC with a password (x11vnc). It is never a real server.
FROM debian:trixie-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends xvfb freerdp3-shadow-x11 winpr3-utils x11vnc xclip xterm openssl \
      procps \
 && rm -rf /var/lib/apt/lists/*
# desk: the account the shadow server's NLA signs in. Its password lives only in the SAM file entrypoint.sh writes.
RUN useradd -m -s /bin/bash desk
COPY entrypoint.sh swap-certificate /usr/local/bin/
RUN chmod 0755 /usr/local/bin/entrypoint.sh /usr/local/bin/swap-certificate
ENTRYPOINT ["entrypoint.sh"]
