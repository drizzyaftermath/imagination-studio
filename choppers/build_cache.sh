#!/usr/bin/env bash
# Ours (Choppers): on a volume that refuses file permissions and links (a RunPod global volume) the studio's Python
# environment, uv's Python and the CUDA engines are built on the Pod's own disk (/root/imagination), which takes 10 to
# 15 minutes on every new Pod. This keeps that build as ONE file on the volume (one big sequential file is fast even
# there) and unpacks it on the next Pod instead of building again.
#
#   build_cache.sh restore KEY   unpack the cache made for KEY (the version, GPU architecture and install flags)
#   build_cache.sh save KEY      make it (after a successful install); the older cache is deleted
#
# The cache is /workspace/imagination/buildcache/build-<hash of KEY>.tar, a few GB to 20 GB. The agents' sign-ins are not
# in it (keep_signins.sh keeps those). IMAGINATION_BUILD_CACHE=0 turns it off. Output goes to the install log.
set -u
D="${IMAGINATION_DATA:-/workspace/imagination}"
ROOT="${IMAGINATION_LOCAL_ROOT:-/root/imagination}"
DIR="$D/buildcache"
[ "${IMAGINATION_BUILD_CACHE:-1}" != 0 ] || exit 1
[ -n "${2:-}" ] || { echo "usage: $0 restore|save KEY" >&2; exit 2; }
FILE="$DIR/build-$(printf '%s' "$2" | md5sum | cut -c1-16).tar"
parent="$(dirname "$ROOT")"; name="$(basename "$ROOT")"
hd="$name/$(basename "${HOME:-/root/imagination/home}")"   # the Pod's HOME inside the build folder
EXCL=(--exclude="$hd/.claude" --exclude="$hd/.claude.json" --exclude="$hd/.claude.json.backup"
      --exclude="$hd/.codex" --exclude="$hd/.copilot" --exclude="$name/tailscale")

case "${1:-}" in
  restore)
    [ -s "$FILE" ] || { echo "  no build cache for this version and GPU yet"; exit 1; }
    echo "==> unpacking the saved build ($(du -h "$FILE" | cut -f1)) instead of building it again"
    if tar -xf "$FILE" -C "$parent"; then
      echo "  ✓ build unpacked"
    else
      echo "  ! the cache didn't unpack: building it from scratch"
      rm -rf "$ROOT/opt" "$ROOT/home" "$ROOT/installed"; mkdir -p "$ROOT/opt" "$ROOT/home"
      rm -f "$FILE"; exit 1
    fi ;;
  save)
    mkdir -p "$DIR" || exit 1
    need=$(du -sb "$ROOT/opt" "$ROOT/home" "$ROOT/installed" 2>/dev/null | awk '{s+=$1} END {print int(s/1024/1024/1024*1.1)+1}')
    free=$(df -BG --output=avail "$D" 2>/dev/null | tail -1 | tr -dc 0-9)
    if [ -n "$free" ] && [ "$free" -lt "$need" ]; then
      echo "  ! not enough room on the volume to keep the build (needs about ${need} GB, ${free} GB free): not saved"; exit 1
    fi
    echo "==> saving the build on the volume (about ${need} GB) so the next Pod starts faster"
    if tar -cf "$FILE.tmp" -C "$parent" "${EXCL[@]}" "$name/opt" "$hd" "$name/installed" && mv -f "$FILE.tmp" "$FILE"; then
      find "$DIR" -name 'build-*.tar' ! -name "$(basename "$FILE")" -delete 2>/dev/null
      echo "  ✓ build saved: $FILE"
    else
      rm -f "$FILE.tmp"; echo "  ! couldn't save the build (the next Pod builds it again)"; exit 1
    fi ;;
  *) echo "usage: $0 restore|save KEY" >&2; exit 2 ;;
esac
