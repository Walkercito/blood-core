#!/usr/bin/env bash
# Builds the program of the proofs: scripts/lab.sh OUT
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.blood/bin:$PATH"

scripts/native.sh
timeout 300 blood build bc.lab.main --release -o "$1"
if ldd "$1" | grep -vE 'linux-vdso|libc\.so\.6|/ld-linux'; then
    echo "lab: the program must need no shared library except libc" >&2
    exit 1
fi
