#!/bin/sh
set -eu

export DISPLAY="${DISPLAY:-:99}"

# A Docker restart keeps the container filesystem, so Xvfb can leave these
# markers behind even though its process is gone.
rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
Xvfb "$DISPLAY" -screen 0 1360x900x24 -ac -nolisten tcp >/tmp/xvfb.log 2>&1 &
xvfb_pid=$!
while [ ! -S /tmp/.X11-unix/X99 ]; do
  if ! kill -0 "$xvfb_pid" 2>/dev/null; then
    cat /tmp/xvfb.log >&2
    exit 1
  fi
  sleep 0.1
done
openbox-session >/tmp/openbox.log 2>&1 &
x0vncserver -display "$DISPLAY" -rfbport 5900 -localhost \
  -SecurityTypes None -AlwaysShared=1 -NeverShared=0 >/tmp/x0vncserver.log 2>&1 &
websockify --web=/usr/share/novnc/ 6080 localhost:5900 >/tmp/novnc.log 2>&1 &

# If the virtual display dies later, stop PID 1 so Docker's restart policy can
# recreate all display services together instead of leaving a half-working app.
(
  while kill -0 "$xvfb_pid" 2>/dev/null; do sleep 5; done
  kill -TERM 1
) &

exec uvicorn app.main:app --host 0.0.0.0 --port 8092
