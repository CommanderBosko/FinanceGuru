#!/usr/bin/env bash
#
# check-lag.sh — is the NixOS flake.lock behind FinanceGuru's main?
#
# Usage: check-lag.sh [LOCKED_REV]   LOCKED_REV replaces the locked revision (for testing)
# Env:   NIXOS_REPO                  default /home/bosko/NixOS
#
# Changes nothing except what `git fetch` updates.
# status: up-to-date | docs-only (nothing that goes into the app changed) | behind
# Exit: 0 the check ran | non-zero something could not be read

set -euo pipefail

NIXOS="${NIXOS_REPO:-/home/bosko/NixOS}"
APP="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"

git -C "$NIXOS" fetch -q origin
git -C "$APP" fetch -q origin

locked="${1:-$(git -C "$NIXOS" show origin/main:flake.lock |
  jq -er '.nodes[.nodes.root.inputs.financeguru].locked.rev')}"
locked="$(git -C "$APP" rev-parse --verify "$locked^{commit}")"
latest="$(git -C "$APP" rev-parse origin/main)"

if ! git -C "$APP" merge-base --is-ancestor "$locked" "$latest"; then
  echo "check-lag: locked revision $locked is not on origin/main" >&2
  exit 1
fi

if [ "$locked" = "$latest" ]; then
  status=up-to-date
elif git -C "$APP" diff --quiet "$locked" "$latest" -- src share flake.nix flake.lock pyproject.toml; then
  status=docs-only
else
  status=behind
fi

hosts="$(git -C "$NIXOS" grep -l 'inputs\.financeguru\.packages' origin/main -- hosts |
  sed -E 's#^origin/main:hosts/([^/]+)/.*#\1#' | sort -u | paste -sd' ')"

ci="$(gh run list -R CommanderBosko/FinanceGuru --commit "$latest" --json status,conclusion --jq '
  if length == 0 then "no-runs"
  elif any(.[]; .status != "completed") then "running"
  elif all(.[]; .conclusion == "success") then "success"
  else "failure" end')"

pr="$(gh pr list -R CommanderBosko/NixOS --state open --search 'financeguru in:title' \
  --json url,title --jq '.[] | "\(.url) \(.title)"')"

printf 'locked:  %s\nlatest:  %s\nstatus:  %s\nhosts:   %s\nci:      %s\nopen-pr: %s\n' \
  "${locked:0:7}" "${latest:0:7}" "$status" "$hosts" "$ci" "${pr:-none}"

if [ "$status" != up-to-date ]; then
  echo "commits:"
  git -C "$APP" log --no-merges --format='  %h %s' "$locked..$latest"
fi
