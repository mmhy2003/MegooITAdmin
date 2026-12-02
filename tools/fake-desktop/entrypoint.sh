#!/bin/sh
# The fake desktop: an X screen (:0, 1280x800) with an xterm on it, served over RDP on ${RDP_PORT} by FreeRDP's shadow
# server (NLA only, the account desk from a SAM file, a self-signed certificate) and over VNC on ${VNC_PORT} by x11vnc
# (a password). Both passwords are throwaway values of this fixture. The shadow server and x11vnc are restarted when
# they exit: swap-certificate stops the shadow server so it comes back with the new certificate.
set -e
RDP_PORT=${RDP_PORT:-3389}
VNC_PORT=${VNC_PORT:-5900}
export DISPLAY=:0
CONFIG=/root/.config/freerdp/shadow
SAM=/etc/fake-desktop/SAM
VNC_PASSWD=/etc/fake-desktop/vnc.passwd

mkdir -p "$CONFIG" /etc/fake-desktop
if [ ! -e "$CONFIG/shadow.crt" ]; then
  /usr/local/bin/swap-certificate --no-restart
fi
winpr-hash3 -u desk -p desk-password-1 -f sam > "$SAM"
x11vnc -storepasswd vnc-pass "$VNC_PASSWD" > /dev/null 2>&1

Xvfb :0 -screen 0 1280x800x24 -nolisten tcp &
for _ in $(seq 1 50); do
  [ -e /tmp/.X11-unix/X0 ] && break
  sleep 0.1
done
(while true; do xterm -geometry 100x30+40+40 -e /bin/bash; sleep 1; done) &
(while true; do
  x11vnc -display :0 -rfbport "$VNC_PORT" -rfbauth "$VNC_PASSWD" -forever -shared -quiet -noxdamage
  sleep 1
done) &
while true; do
  freerdp-shadow-cli3 /port:"$RDP_PORT" /sec:nla /sam-file:"$SAM" || true
  sleep 0.5
done
