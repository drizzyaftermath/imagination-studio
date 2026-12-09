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
#   IMAGINATION_LINK_MODELS=0 don't link shared models     IMAGINATION_DEDUPE=1  replace duplicates with links
set -u
D=/workspace/imagination
APP=/opt/imagination
mkdir -p "$D/home" "$D/opt" "$D/models" "$D/studio"
export HOME="$D/home" PREFIX="$D/opt" SPARK_MODELS="$D/models" STUDIO_HOME="$D/studio"
export HOST=0.0.0.0 PORT=7870 IMAGINATION_DATA="$D" IMAGINATION_ROOT="$APP"
export PATH="$HOME/.local/bin:/usr/local/cuda/bin:$PATH"
# RunPod's proxy reaches the studio as https://<pod id>-7870.proxy.runpod.net: the studio refuses names it doesn't know
if [ -n "${RUNPOD_POD_ID:-}" ]; then
  export STUDIO_ALLOWED_HOSTS="${RUNPOD_POD_ID}-7870.proxy.runpod.net${STUDIO_ALLOWED_HOSTS:+,$STUDIO_ALLOWED_HOSTS}"
fi
log() { printf '[choppers] %s\n' "$*"; }

# ---- the passcode = the studio's access key (app/access.py: <studio folder>/access-key, 0600) --------------------
# The app sets IMAGINATION_PASSCODE; without it the studio's own key is kept (or made once). Either way it's also in
#   cat /workspace/imagination/passcode
KEY="$STUDIO_HOME/access-key"
pass="${IMAGINATION_PASSCODE:-}"
[ -n "$pass" ] || pass="$(head -n1 "$KEY" 2>/dev/null)"
[ -n "$pass" ] || pass="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
(umask 077; printf '%s\n' "$pass" > "$KEY"; printf '%s\n' "$pass" > "$D/passcode")
chmod 600 "$KEY" "$D/passcode"

# ---- Pod guard: stops the Pod when idle (the Choppers app's Auto-stop settings on the volume) ----------------------
if [ "${CHOPPERS_GUARD:-1}" != "0" ]; then
  CHOPPERS_GUARD_FOR=imagination COMFY_URL="http://127.0.0.1:${SPARK_COMFY_PORT:-8190}" \
    python3 -u /opt/choppers/pod_guard.py run >> "$D/guard.log" 2>&1 &
fi

# ---- web terminal on port 7681: user "imagination", password = the passcode --------------------------------------
# The image has no RunPod /start.sh, so RunPod's own Web Terminal, SSH and Jupyter don't run on it.
if [ "${CHOPPERS_TERMINAL:-1}" != "0" ] && command -v ttyd >/dev/null; then
  (cd /workspace && exec ttyd -p 7681 -W -t titleFixed="Imagination Studio Pod" -c "imagination:$pass" bash) \
    >> "$D/terminal.log" 2>&1 &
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
  rm -f "$D/installed"
fi
WANT="$(cat "$APP/VERSION") $CAP$FLAGS"
if [ ! -x "$PREFIX/venv/bin/python" ] || [ "$(cat "$D/installed" 2>/dev/null)" != "$WANT" ]; then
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
    ok=1
    if [ -x "$PREFIX/venv/bin/python" ] && [ "$(cat "$PREFIX/VERSION" 2>/dev/null)" != "$(cat "$APP/VERSION")" ]; then
      bash "$APP/oneshot-setup-rtx-6000.sh" --upgrade --yes || ok=0
    fi
    # shellcheck disable=SC2086
    bash "$APP/oneshot-setup-rtx-6000.sh" --yes --no-render $FLAGS < /dev/null || ok=0
    [ "$ok" = 1 ] && echo "$WANT" > "$D/installed" && echo "==> installed"
    [ -z "$CAP" ] || echo "$CAP" > "$D/gpu_arch"
  } 2>&1 | tee -a "$D/install.log"
  kill "$KEEP" "$STATUS" 2>/dev/null
  wait "$STATUS" 2>/dev/null
  [ -s "$D/installed" ] || log "the install didn't finish (see $D/install.log); starting what's there"
  # the shared models again: files the install has just made room for, and the duplicates list
  python3 /opt/choppers/link_models.py >/dev/null 2>&1 || true
fi

[ -x "$PREFIX/venv/bin/python" ] || { log "no studio environment: see $D/install.log"; exec python3 /opt/choppers/status_page.py "$D/install.log" --failed; }
log "starting the studio on port 7870"
cd "$APP" && exec bash "$APP/scripts/app.sh"
