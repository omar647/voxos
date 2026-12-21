#!/bin/bash
# Commit only your own changes without touching the shared index (several workers share one working tree).
# usage: scripts/commit_own.sh -m "message" [-p patchfile]... [path]...
#   path       : whole file as it is in the working tree (new, changed or deleted)
#   -p patch   : a patch (git diff format, relative to HEAD) applied on top, e.g. your hunk of docs/BACKLOG.md
# Builds the commit in a private index from HEAD, then moves the branch only if HEAD hasn't changed meanwhile
# (retries on top of the new HEAD if it has). The shared index and other workers' staged changes are untouched.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
msg=""; patches=(); paths=()
while [ $# -gt 0 ]; do
  case "$1" in
    -m) msg="$2"; shift 2;;
    -p) patches+=("$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"); shift 2;;
    *) paths+=("$1"); shift;;
  esac
done
[ -n "$msg" ] || { echo "need -m message" >&2; exit 2; }
[ ${#paths[@]} -gt 0 ] || [ ${#patches[@]} -gt 0 ] || { echo "nothing to commit" >&2; exit 2; }
ref=$(git symbolic-ref HEAD)
for try in 1 2 3 4 5; do
  old=$(git rev-parse HEAD)
  tmp=$(mktemp -t commit_own); rm -f "$tmp"
  export GIT_INDEX_FILE="$tmp"
  git read-tree "$old"
  for p in "${paths[@]+"${paths[@]}"}"; do
    if [ -e "$p" ]; then git add -f -- "$p"; else git rm -q --cached --ignore-unmatch -- "$p"; fi
  done
  for pf in "${patches[@]+"${patches[@]}"}"; do git apply --cached --recount --unidiff-zero "$pf"; done
  tree=$(git write-tree)
  unset GIT_INDEX_FILE; rm -f "$tmp"
  if [ "$tree" = "$(git rev-parse "$old^{tree}")" ]; then echo "no change against HEAD" >&2; exit 1; fi
  new=$(git commit-tree "$tree" -p "$old" -m "$msg")
  if git update-ref -m "commit_own: ${msg%%$'\n'*}" "$ref" "$new" "$old" 2>/dev/null; then
    # keep the shared index in step for the committed paths only
    git reset -q "$new" -- "${paths[@]+"${paths[@]}"}" $(for pf in "${patches[@]+"${patches[@]}"}"; do git apply --numstat "$pf" | cut -f3; done) 2>/dev/null || true
    git log --oneline -1 "$new"; exit 0
  fi
  echo "HEAD moved; retrying on the new HEAD" >&2
done
echo "gave up after 5 tries" >&2; exit 1
