#!/usr/bin/env bash
# Tries a module of this repository with a real account, before it is published:
#
#   scripts/try-module.sh payfit
#
# Runs on this computer only, with a paperwoob checkout (next to this repository,
# or PAPERWOOB=/path): nothing is sent to Paperless. Your credentials are asked
# by paperwoob, encrypted in a temporary directory, and deleted at the end with
# the website session. The documents stay in ~/Downloads/paperwoob-try-<module>.
set -euo pipefail

module=${1:?usage: scripts/try-module.sh MODULE}
root=$(cd "$(dirname "$0")/.." && pwd)
paperwoob=${PAPERWOOB:-$root/../paperwoob}
output=${OUTPUT:-$HOME/Downloads/paperwoob-try-$module}

[ -d "$root/modules/$module" ] || { echo "no module $module in $root/modules" >&2; exit 1; }
[ -f "$paperwoob/pyproject.toml" ] || { echo "no paperwoob checkout in $paperwoob" >&2; exit 1; }

umask 077
data=$(mktemp -d "${TMPDIR:-/tmp}/paperwoob-try.XXXXXX")
trap 'rm -rf "$data"' EXIT

cli() { uv run --frozen --no-dev --project "$paperwoob" paperwoob "$@"; }

export PAPERWOOB_DATA_DIR=$data PAPERWOOB_ALLOW_UNSIGNED_REPOSITORIES=true
cli version # prepares paperwoob the first time, which takes a minute
PAPERWOOB_SECRET_KEY=$(cli generate-key 2>/dev/null)
export PAPERWOOB_SECRET_KEY

cli account add try --module "$module" --modules-dir "$root/modules"

echo
echo "1/2 Login and download to $output"
cli sync try --modules-dir "$root/modules" --output "$output"

echo
echo "2/2 Second run, as a schedule would do it: no question allowed"
cli sync try --modules-dir "$root/modules" --output "$output" --non-interactive

echo
echo "Both runs succeeded. Check the documents in $output, then delete them."
