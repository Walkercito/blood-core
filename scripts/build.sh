#!/usr/bin/env bash
# Builds bc: scripts/build.sh [OUT [PGO]]. PGO is `off` for a build without the profile, or `generate=DIR` for one that makes it.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.blood/bin:$PATH"

[ -d .blood/pkgs ] || blood pkg fetch
scripts/native.sh
# A Mac has no timeout.
command -v timeout >/dev/null || timeout() { perl -e 'alarm shift; exec @ARGV' "$@"; }
build() { timeout 300 blood build --opt s --pgo "$1" -o "$out"; }
out=${1:-bc}
if [ $# -gt 1 ]; then
    build "$2"
    exit
fi
log=$(mktemp)
trap 'rm -f "$log"' EXIT
if ! build use=scripts/bc.profdata 2>&1 | tee "$log"; then
    grep -q 'could not read the profile' "$log" || exit 1
    echo "build: this clang is too old for scripts/bc.profdata (LLVM 23), so bc is built without it and is slower" >&2
    build off
fi
