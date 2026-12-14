#!/usr/bin/env bash
# Ours (Choppers): keeps the brains' and agents' command-line tools and their sign-ins (Claude Code, Codex, Copilot
# CLI) across new Pods where HOME is on the Pod's own disk (a volume that refuses file permissions, i.e. a RunPod
# global volume: see entry.sh). Their files need permissions and atomic renames that such a volume refuses, so they
# stay on the Pod's disk and are saved as one file on the volume, /workspace/imagination/signins.tgz (it holds
# sign-in tokens: keep the volume to yourself):
#
#   keep_signins.sh restore   unpack it into HOME (at start, before the studio)
#   keep_signins.sh watch     save it again whenever one of those files changes (checked every minute)
#   keep_signins.sh save      save it now
set -u
D="${IMAGINATION_DATA:-/workspace/imagination}"
FILE="$D/signins.tgz"
H="${HOME:?}"
PATHS=(.claude .claude.json .claude.json.backup .local/share/claude .local/bin/claude .codex .copilot
       .config/github-copilot .npm-global)

present() { local p; for p in "${PATHS[@]}"; do [ -e "$H/$p" ] || [ -L "$H/$p" ] && echo "$p"; done; }
stamp() { (cd "$H" && present | xargs -r find 2>/dev/null | xargs -r stat -c '%n %s %Y' 2>/dev/null) | md5sum; }

save() {
  local have; have="$(present)"
  [ -n "$have" ] || return 0
  (umask 077; cd "$H" && echo "$have" | xargs tar -czf "$FILE.tmp" 2>/dev/null) && mv -f "$FILE.tmp" "$FILE" \
    && echo "==> $(date -u '+%F %T UTC') saved the agents' sign-ins to $FILE"
}

case "${1:-}" in
  restore)
    [ -s "$FILE" ] || exit 0
    mkdir -p "$H" && tar -xzf "$FILE" -C "$H" && echo "==> restored the agents' sign-ins from $FILE" ;;
  save) save ;;
  watch)
    last="$(stamp)"
    while sleep 60; do
      now="$(stamp)"
      [ "$now" = "$last" ] && continue
      save && last="$now"
    done ;;
  *) echo "usage: $0 restore|save|watch" >&2; exit 2 ;;
esac
