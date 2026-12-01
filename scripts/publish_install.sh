#!/usr/bin/env bash
# scripts/publish_install.sh
# ---------------------------------------------------------------
# Publishes pap.zip - the project as the office machines install it -
# to the latest release of RicardoSachs/pap-instalacion, replacing the
# one that is there. Run it from the development machine after pushing
# cambios_vc, so the download page never serves an older tablero than
# the fork holds.
#
# pap.zip is `git archive` of the branch with the folder `pap/` inside:
# only tracked files (no .env, no .venv, no data), the compiled
# dashboard included, and it unpacks straight to its final name.
#
# complementos-pap.zip (Python, wheels, chromedriver) is NOT rebuilt
# here: it only changes when requirements-oficina.txt does.
#
# Usage:  bash scripts/publish_install.sh [branch]     (default cambios_vc)
# Needs:  git, gh (authenticated), and the branch pushed to the fork.
# ---------------------------------------------------------------
set -euo pipefail

REPO="RicardoSachs/pap-instalacion"
BRANCH="${1:-cambios_vc}"
cd "$(dirname "$0")/.."

git fetch -q fork "$BRANCH"
if [ "$(git rev-parse "$BRANCH")" != "$(git rev-parse "fork/$BRANCH")" ]; then
  echo "Local $BRANCH and fork/$BRANCH differ: push first, so the zip matches the fork." >&2
  exit 1
fi

TAG="$(gh release view --repo "$REPO" --json tagName --jq .tagName)"
OUT="$(mktemp -d)/pap.zip"
git archive --format=zip --prefix=pap/ -o "$OUT" "$BRANCH"
gh release upload "$TAG" "$OUT" --repo "$REPO" --clobber
echo "pap.zip published to $REPO ($TAG) from $BRANCH at $(git rev-parse --short "$BRANCH")."
