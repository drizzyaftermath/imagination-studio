#!/usr/bin/env bash
# Ours (Choppers): puts the Pod on the user's tailnet, so the studio's brains and agents (which it allows only from the
# machine itself or through its Tailscale address, app/agents.py local()) work from their PC.
#
# A Pod has no /dev/net/tun, so tailscaled runs in userspace-networking mode. `tailscale serve` passes
# https://<name>.<tailnet>.ts.net (and http:// on port 80) to the studio on 127.0.0.1:7870: the studio then sees a
# loopback client under a .ts.net name, which is what it accepts for brains and agents; the access key is still asked.
#
# Sign-in: with TS_AUTHKEY set on the Pod it's automatic (a reusable, ephemeral key from
# https://login.tailscale.com/admin/settings/keys). Without it, open the Pod's Terminal and run `tailscale up`: it
# prints a link to sign in with. Either way this script sets up `serve` as soon as the Pod is signed in.
#
#   IMAGINATION_TAILSCALE=0   don't start Tailscale     TS_HOSTNAME   the Pod's name on the tailnet (default imagination)
# Log: /workspace/imagination/tailscale.log
set -u
D="${IMAGINATION_DATA:-/workspace/imagination}"
NAME="${TS_HOSTNAME:-imagination}"
PORT="${PORT:-7870}"
log() { printf '==> %s %s\n' "$(date -u '+%F %T UTC')" "$*"; }

# the node's identity on the volume, so a new Pod is the same machine on the tailnet (no new sign-in); on a volume
# that refuses file permissions (a RunPod global volume) on the Pod's own disk instead
start() {
  mkdir -p "$1" && tailscaled --tun=userspace-networking --statedir="$1" \
    --socks5-server=localhost:1055 --outbound-http-proxy-listen=localhost:1055 >> "$D/tailscaled.log" 2>&1 &
  TSD=$!
  for _ in $(seq 20); do
    tailscale status --json >/dev/null 2>&1 && return 0
    kill -0 "$TSD" 2>/dev/null || return 1
    sleep 1
  done
  return 1
}
state="$D/tailscale"
[ "${IMAGINATION_VOLUME_OK:-1}" = 1 ] || state=/root/imagination/tailscale
if ! start "$state"; then
  kill "$TSD" 2>/dev/null; wait "$TSD" 2>/dev/null
  log "tailscaled didn't start with its state in $state; using the Pod's own disk"
  state=/root/imagination/tailscale
  start "$state" || { log "tailscaled didn't start (see $D/tailscaled.log)"; exit 1; }
fi
log "tailscaled running (userspace networking, state in $state)"

backend() { tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("BackendState",""))' 2>/dev/null; }

if [ "$(backend)" != Running ]; then
  if [ -n "${TS_AUTHKEY:-}" ]; then
    log "signing in with TS_AUTHKEY as $NAME"
    tailscale up --auth-key="$TS_AUTHKEY" --hostname="$NAME" --accept-dns=false 2>&1 | grep -v -i "auth-key" || true
  else
    log "not signed in: set TS_AUTHKEY on the Pod, or run \`tailscale up --hostname=$NAME\` in the Pod's Terminal and open the link it prints"
  fi
fi

# serve the studio once signed in (now, or whenever `tailscale up` is run by hand)
for _ in $(seq 8640); do
  [ "$(backend)" = Running ] && break
  sleep 10
done
[ "$(backend)" = Running ] || exit 0
tailscale serve --bg --http=80 "http://127.0.0.1:$PORT" >/dev/null 2>&1 \
  || log "couldn't serve the studio on http port 80"
# HTTPS needs "HTTPS Certificates" turned on for the tailnet (admin console, DNS page); the command says so if not
if ! timeout 60 tailscale serve --bg --https=443 "http://127.0.0.1:$PORT" < /dev/null 2>&1; then
  log "no HTTPS on the tailnet yet (turn on HTTPS Certificates in the Tailscale admin console's DNS page); http works"
fi
dns="$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print((json.load(sys.stdin).get("Self") or {}).get("DNSName","").rstrip("."))' 2>/dev/null)"
log "on the tailnet: open https://$dns (or http://$dns) from a device signed in to the same Tailscale account"
