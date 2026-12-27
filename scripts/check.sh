#!/usr/bin/env bash
# Checks the repository: scripts/check.sh [lint|test|scenarios]. Without a word it does all three, and builds bc before the scenarios.
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.blood/bin:$PATH:$HOME/.local/bin"

logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT

sources() {
    if grep -nE '(^|[[:space:]])//([^/]|$)' --include='*.blood' --include='*.c' --include='*.h' --exclude-dir=.blood --exclude-dir=.native -r .; then
        echo "check: only /// docstrings are allowed" >&2
        exit 1
    fi
    if ! command -v dprint >/dev/null; then
        echo "check: dprint is missing: install version 0.67.1 from https://github.com/dprint/dprint/releases" >&2
        exit 1
    fi
    dprint check
    python3 -B scripts/version.py --check
    scripts/native.sh
    blood check
}
# What a hostile peer may send to the C code that runs before TLS has proved who it is.
hostile() {
    local native=.native/out
    timeout 120 cc -std=c11 -Wall -Wextra -Werror -g -O1 -fsanitize=address,undefined -fno-sanitize-recover=undefined \
        -I "$native/include" link/hostile_test.c link/tcp.c -o "$logs/hostile.run" \
        "$native"/lib/lib{ngtcp2_crypto_ossl,ngtcp2,ssl,crypto}.a &&
        timeout 60 "$logs/hostile.run"
}
# Runs the steps at the same time, and then shows what each one said.
together() {
    local step failed=0
    declare -A jobs
    for step in "$@"; do
        case $step in hostile) hostile ;; build) scripts/build.sh ;; *) blood "$step" ;; esac >"$logs/$step" 2>&1 &
        jobs[$step]=$!
    done
    for step in "$@"; do
        wait "${jobs[$step]}" || failed=1
        cat "$logs/$step"
    done
    return "$failed"
}
scenarios() { timeout 400 python3 -B scripts/e2e.py ./bc; }

case ${1:-all} in
    lint)
        sources
        together lint
        ;;
    test)
        scripts/native.sh
        together test hostile
        ;;
    scenarios) scenarios ;;
    all)
        sources
        together lint test build hostile
        scenarios
        ;;
    *)
        echo "usage: scripts/check.sh [lint|test|scenarios]" >&2
        exit 2
        ;;
esac
