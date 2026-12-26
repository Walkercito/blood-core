#!/usr/bin/env bash
# Makes scripts/bc.profdata again, which tells scripts/build.sh the code to make fast: scripts/profile.sh
set -euo pipefail
cd "$(dirname "$0")/.."

command -v llvm-profdata >/dev/null || { echo "profile.sh needs llvm-profdata, of LLVM 23 or later" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
scripts/build.sh "$work/bc" "generate=$work/raw"
timeout 300 python3 -B scripts/profile.py "$work/bc"
llvm-profdata merge -sparse -o scripts/bc.profdata "$work"/raw/*.profraw
