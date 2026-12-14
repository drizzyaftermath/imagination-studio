#!/usr/bin/env bash
# Ours (Choppers): starts Imagination Studio on a RunPod Pod. Upstream has no runtime image (its Dockerfile.ghcr is a
# carrier), so this runs the studio's own NVIDIA Linux install (oneshot-setup-rtx-6000.sh) into the volume on the first
# start, then the studio itself (scripts/app.sh). Next to it: the Pod guard (auto-stop, same as Choppers), a web
# terminal, and the shared models linked from the volume. Everything of ours lives in /opt/choppers.
#
# Everything the studio keeps goes to /workspace/imagination (it never writes to /workspace/choppers,
# /workspace/ComfyUI, /workspace/models or /workspace/freefield):
#   home/    HOME: uv's Python, Playwright's browser, caches, so a new Pod reuses them
#   opt/     PREFIX: the studio's Python environment, its ComfyUI and the CUDA engines built for this GPU
#   models/  SPARK_MODELS: the weights (or links to the shared copies, link_models.py)
#   studio/  STUDIO_HOME: projects, renders, settings, the access key
#   passcode, install.log, guard.log, terminal.log, duplicates.txt
#
# Pod environment (all optional):
#   IMAGINATION_PASSCODE      the studio's access key; the Choppers app sets it so "Open" signs in by itself
#   IMAGINATION_SETUP_FLAGS   install flags (docs/installation.md#install-flags), e.g. "--music --voice"; default: the core
#   HF_TOKEN                  for the gated models (FLUX3-K, Stable Audio Open)
#   CHOPPERS_GUARD=0          no auto-stop     CHOPPERS_TERMINAL=0   no web terminal
#   IMAGINATION_LINK_MODELS=0 don't link shared models     IMAGINATION_DEDUPE=0  keep duplicates (only list them)
#   TS_AUTHKEY                a Tailscale auth key: the Pod joins your tailnet (tailscale.sh), for brains and agents
#   IMAGINATION_TAILSCALE=0   no Tailscale     IMAGINATION_BUILD_CACHE=0  don't keep the build on the volume (global volumes)
set -u
D=/workspace/imagination
APP=/opt/imagination
mkdir -p "$D/home" "$D/opt" "$D/models" "$D/studio"
export HOME="$D/home" PREFIX="$D/opt" SPARK_MODELS="$D/models" STUDIO_HOME="$D/studio"
export HOST=0.0.0.0 PORT=7870 IMAGINATION_DATA="$D" IMAGINATION_ROOT="$APP"
BASE_PATH="/usr/local/cuda/bin:$PATH"
export PATH="$HOME/.local/bin:$BASE_PATH"
# uv's download cache on the Pod's own disk, not the network volume (hard links don't work across the two and the
# volume is slow for many small files); the environment itself still goes to the volume (PREFIX)
export UV_CACHE_DIR="${UV_CACHE_DIR:-/root/.cache/uv}" UV_LINK_MODE=copy
# RunPod's proxy reaches the studio as https://<pod id>-7870.proxy.runpod.net: the studio refuses names it doesn't know
if [ -n "${RUNPOD_POD_ID:-}" ]; then
  export STUDIO_ALLOWED_HOSTS="${RUNPOD_POD_ID}-7870.proxy.runpod.net${STUDIO_ALLOWED_HOSTS:+,$STUDIO_ALLOWED_HOSTS}"
fi
log() { printf '[choppers] %s\n' "$*"; }

# RunPod's global volumes (and some network ones) refuse part of what a Python environment needs: symbolic links,
# setting permissions or file times ("Operation not permitted"). Probe once; on such a volume the environment, uv's
# Python and the engines go to the Pod's own disk (built again on each new Pod, about 10 to 15 minutes), while the
# models, the studio folder and the logs stay on the volume.
probe="$D/.probe-$$"
volume_ok() {
  rm -rf "$probe" && mkdir -p "$probe" && : > "$probe/f" && chmod 755 "$probe/f" && touch -d '2020-01-01' "$probe/f" \
    && ln -s f "$probe/l" && [ -L "$probe/l" ] && mv "$probe/f" "$probe/g"
}
export IMAGINATION_VOLUME_OK=1
if volume_ok 2>/dev/null; then
  LINKS_OK=1
else
  IMAGINATION_VOLUME_OK=0 LINKS_OK=0; ln -s f "$probe/l2" 2>/dev/null && [ -L "$probe/l2" ] && LINKS_OK=1
  log "this volume refuses some file operations (a global volume?): the studio's environment goes on the Pod's own disk"
  mkdir -p /root/imagination/home /root/imagination/opt
  export HOME=/root/imagination/home PREFIX=/root/imagination/opt
  # nothing of the volume in PATH: every program the studio starts (nvidia-smi every few seconds, ffmpeg, git) would
  # first look for itself there, and on a global volume each such look-up of a missing file is a slow remote call;
  # they piled up until the studio stopped answering
  export PATH="$HOME/.local/bin:$BASE_PATH"
  [ "$LINKS_OK" = 1 ] || export IMAGINATION_LINK_MODELS=0   # no links possible: shared models can't be linked here
  # a refused chmod/utime of a volume path is skipped, not raised, in the studio's Python (pyshim/sitecustomize.py):
  # it took features down (push notifications' keys) while the volume keeps no permissions anyway
  export PYTHONPATH="/opt/choppers/pyshim${PYTHONPATH:+:$PYTHONPATH}"
  # the install marker belongs with the environment
  INSTALLED_FILE=/root/imagination/installed
fi
rm -rf "$probe" 2>/dev/null

# ---- the passcode = the studio's access key (app/access.py: <studio folder>/access-key, 0600) --------------------
# The app sets IMAGINATION_PASSCODE; without it the studio's own key is kept (or made once). Either way it's also in
#   cat /workspace/imagination/passcode
KEY="$STUDIO_HOME/access-key"
pass="${IMAGINATION_PASSCODE:-}"
[ -n "$pass" ] || pass="$(head -n1 "$KEY" 2>/dev/null)"
[ -n "$pass" ] || pass="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
(umask 077; printf '%s\n' "$pass" > "$KEY"; printf '%s\n' "$pass" > "$D/passcode")
chmod 600 "$KEY" "$D/passcode"

# ---- the agents' tools and sign-ins (Claude Code, Codex, ...): where HOME is on the Pod's own disk they're kept as one
#      file on the volume (keep_signins.sh), so a new Pod doesn't install them and sign in again ---------------------------
if [ "$IMAGINATION_VOLUME_OK" = 0 ]; then
  bash /opt/choppers/keep_signins.sh restore 2>&1 | tee -a "$D/signins.log"
  bash /opt/choppers/keep_signins.sh watch >> "$D/signins.log" 2>&1 &
fi

# ---- Pod guard: stops the Pod when idle (the Choppers app's Auto-stop settings on the volume) ----------------------
if [ "${CHOPPERS_GUARD:-1}" != "0" ]; then
  CHOPPERS_GUARD_FOR=imagination COMFY_URL="http://127.0.0.1:${SPARK_COMFY_PORT:-8190}" \
    python3 -u /opt/choppers/pod_guard.py run >> "$D/guard.log" 2>&1 &
fi

# ---- web terminal on port 7681: user "imagination", password = the passcode --------------------------------------
# The image has no RunPod /start.sh, so RunPod's own Web Terminal, SSH and Jupyter don't run on it.
# -d 3: errors and warnings only (ttyd's default level also logs every request and the login, encoded, at start).
if [ "${CHOPPERS_TERMINAL:-1}" != "0" ] && command -v ttyd >/dev/null; then
  (cd /workspace && exec ttyd -d 3 -p 7681 -W -t titleFixed="Imagination Studio Pod" -c "imagination:$pass" bash) \
    >> "$D/terminal.log" 2>&1 &
fi

# ---- Tailscale (userspace networking): the studio's brains and agents answer only on the machine itself or through
#      its Tailscale address; `tailscale serve` gives the studio a https://<name>.<tailnet>.ts.net address ----------------
if [ "${IMAGINATION_TAILSCALE:-1}" != "0" ] && command -v tailscaled >/dev/null; then
  bash /opt/choppers/tailscale.sh >> "$D/tailscale.log" 2>&1 &
fi

# ---- shared models: link what's already on the volume instead of downloading it again ------------------------------
python3 /opt/choppers/link_models.py || log "link_models failed; the studio downloads what it needs"

# ---- install (first start, a new version, or new flags) -------------------------------------------------------------
FLAGS="${IMAGINATION_SETUP_FLAGS:-}"
VRAM_MB="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc 0-9)"
GPUS="$(nvidia-smi -L 2>/dev/null | grep -c '^GPU' || true)"
[ "${GPUS:-0}" -le 1 ] || export STUDIO_GPU="${STUDIO_GPU:-0}"   # several cards: the studio needs one named
if [ -n "$VRAM_MB" ] && [ "$VRAM_MB" -lt 90000 ] && [[ " $FLAGS " != *" --image-only "* ]] && [ "${STUDIO_ALLOW_SMALL_VRAM:-0}" != 1 ]; then
  log "this GPU has $((VRAM_MB / 1024)) GB: video needs a 96 GB card (RTX Pro 6000), so pictures only (--image-only)"
  FLAGS="$FLAGS --image-only"
fi
# the CUDA engines are built for this GPU's architecture: a Pod on another kind of GPU builds them again
CAP="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ')"
if [ -n "$CAP" ] && [ -f "$D/gpu_arch" ] && [ "$(cat "$D/gpu_arch")" != "$CAP" ]; then
  log "GPU architecture changed ($(cat "$D/gpu_arch") -> $CAP): rebuilding the engines"
  rm -f "$PREFIX/tf-h3/commit" "$PREFIX/music3/commit" "$PREFIX/drama3/commit"
  rm -f "${INSTALLED_FILE:-$D/installed}"
fi
WANT="$(cat "$APP/VERSION") $CAP$FLAGS"
if [ ! -x "$PREFIX/venv/bin/python" ] || [ "$(cat "${INSTALLED_FILE:-$D/installed}" 2>/dev/null)" != "$WANT" ]; then
  log "installing Imagination Studio $(cat "$APP/VERSION") into $D (flags:${FLAGS:- none, the core}). Log: $D/install.log"
  # a page on port 7870 says what's going on until the studio is up
  python3 /opt/choppers/status_page.py "$D/install.log" &
  STATUS=$!
  # keep the Pod up while installing (compiling the engines alone uses neither the GPU nor the network)
  ( while sleep 240; do python3 /opt/choppers/pod_guard.py extend 15 >/dev/null 2>&1; done ) &
  KEEP=$!
  python3 /opt/choppers/pod_guard.py extend 15 >/dev/null 2>&1
  {
    echo "==> $(date -u '+%F %T UTC') install $WANT"
    # what CUDA 13's PyTorch needs from the host: an NVIDIA driver 580 or newer
    DRV="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 | tr -d ' ')"
    echo "  GPU: $(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null | head -1), driver ${DRV:-?}, $(df -h --output=avail "$D" | tail -1 | tr -d ' ') free on the volume"
    if [ -n "$DRV" ] && [ "${DRV%%.*}" -lt 580 ] 2>/dev/null; then
      echo "  ✗ this Pod's NVIDIA driver is $DRV; the studio's PyTorch (CUDA 13) needs 580 or newer. Terminate the Pod and deploy again (another machine), or pick CUDA 13 in RunPod's filter."
    fi
    ok=1
    # a global volume: the build is on the Pod's own disk, so a new Pod unpacks the one saved on the volume (build_cache.sh)
    cached=0
    if [ "$IMAGINATION_VOLUME_OK" = 0 ] && [ ! -x "$PREFIX/venv/bin/python" ] && bash /opt/choppers/build_cache.sh restore "$WANT"; then
      [ -x "$PREFIX/venv/bin/python" ] && [ "$(cat "$INSTALLED_FILE" 2>/dev/null)" = "$WANT" ] && cached=1
    fi
    if [ "$cached" = 1 ]; then
      echo "==> installed (from the saved build)"
    else
      if [ -x "$PREFIX/venv/bin/python" ] && [ "$(cat "$PREFIX/VERSION" 2>/dev/null)" != "$(cat "$APP/VERSION")" ]; then
        bash "$APP/oneshot-setup-rtx-6000.sh" --upgrade --yes || ok=0
      fi
      # shellcheck disable=SC2086
      bash "$APP/oneshot-setup-rtx-6000.sh" --yes --no-render $FLAGS < /dev/null || ok=0
      [ "$ok" = 1 ] && echo "$WANT" > "${INSTALLED_FILE:-$D/installed}" && echo "==> installed"
      if [ "$ok" = 1 ] && [ "$IMAGINATION_VOLUME_OK" = 0 ]; then bash /opt/choppers/build_cache.sh save "$WANT"; fi
    fi
    [ -z "$CAP" ] || echo "$CAP" > "$D/gpu_arch"
  } 2>&1 | tee -a "$D/install.log"
  kill "$KEEP" "$STATUS" 2>/dev/null
  wait "$STATUS" 2>/dev/null
  [ -s "${INSTALLED_FILE:-$D/installed}" ] || log "the install didn't finish (see $D/install.log); starting what's there"
  # the shared models again: files the install has just made room for, and the duplicates list
  python3 /opt/choppers/link_models.py >/dev/null 2>&1 || true
fi

[ -x "$PREFIX/venv/bin/python" ] || { log "no studio environment: see $D/install.log"; exec python3 /opt/choppers/status_page.py "$D/install.log" --failed; }
# The studio runs under a loop: if it stops (a crash, or its own Quit/restart, which expects its desktop launcher to
# start it again), it's started again here instead of leaving port 7870 dead. Its output: /workspace/imagination/studio.log
log "starting the studio on port 7870 (log: $D/studio.log)"
cd "$APP" || exit 1
while true; do
  echo "==> $(date -u '+%F %T UTC') studio starting" >> "$D/studio.log"
  bash "$APP/scripts/app.sh" >> "$D/studio.log" 2>&1
  code=$?
  echo "==> $(date -u '+%F %T UTC') studio stopped (exit $code); starting it again in 5 s" | tee -a "$D/studio.log"
  sleep 5
done
