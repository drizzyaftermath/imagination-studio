#!/usr/bin/env bash
# Pulls Keys-Wasserman/Imagination-Studio-by-keys-Wasserman's new commits into our copy, on your own computer:
#   bash choppers/sync_upstream.sh            # merge upstream/main into main and push (the image rebuilds)
#   bash choppers/sync_upstream.sh --check    # only say how far behind we are
# The same as the "Sync from upstream" button in GitHub › Actions. Use this one when that reports a conflict:
# git stops at the conflict, you fix the files, `git commit`, `git push`.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
git remote get-url upstream >/dev/null 2>&1 || git remote add upstream https://github.com/Keys-Wasserman/Imagination-Studio-by-keys-Wasserman
git fetch upstream main
behind=$(git rev-list --count HEAD..upstream/main)
echo "Upstream has $behind new commit(s)."
[ "${1:-}" = "--check" ] && { git log --oneline HEAD..upstream/main | head -30; exit 0; }
[ "$behind" = 0 ] && exit 0
git checkout main
git pull --ff-only origin main
git merge --no-edit upstream/main
git push origin main
echo "Merged and pushed. GitHub builds ghcr.io/drizzyaftermath/imagination-studio:latest now (Actions tab)."
