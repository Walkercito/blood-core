#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

readonly IDLE_SECONDS=30 CONNECTIONS=400 PINGS=20000 MEBIBYTES=2048
work=$(mktemp -d)
lab=$work/lab
trap 'pkill -P $$ || true; rm -rf "$work"' EXIT
scripts/lab.sh "$lab" >/dev/null

resident() { awk '/^Pss:/ {print $2}' "/proc/$1/smaps_rollup"; }
milliseconds() { awk '{print ($14 + $15) * 10}' "/proc/$1/stat"; }
wakeups() { awk '/ctxt/ {n += $2} END {print n}' "/proc/$1/status"; }
await() {
    for _ in $(seq 600); do
        if [ "$(grep -c "$1" "$2" 2>/dev/null)" = "${3:-1}" ]; then return; fi
        sleep 0.05
    done
    echo "measure: '$1' never came: $(tail -n 3 "$2")" >&2
    exit 1
}
host() {
    "$lab" host "$2" "$3" "$work/$1.seed" "$4" >"$work/$1.log" &
    pid=$!
    await '^up' "$work/$1.log"
}
at() { echo "127.0.0.1:$(awk '/^up/ {print $2}' "$work/$1.log")"; }
idle() {
    local what=$1 pid=$2 cpu woke
    cpu=$(milliseconds "$pid") woke=$(wakeups "$pid")
    sleep $IDLE_SECONDS
    echo "idle: $what: $(($(milliseconds "$pid") - cpu)) ms of cpu, $(($(wakeups "$pid") - woke)) wakeups in $IDLE_SECONDS s, $(resident "$pid") KiB"
}

for load in echo pour; do
    amount=$([ $load = echo ] && echo $PINGS || echo $MEBIBYTES)
    host quic-$load quic $load 127.0.0.1:0
    before=$(milliseconds "$pid")
    result=$(timeout 60 "$lab" drive quic $load "$work/quic-$load.seed" "$(at quic-$load)" $amount | tail -1)
    echo "quic $load: $result; the host used $(($(milliseconds "$pid") - before)) ms of cpu"
    host unix-$load unix $load "$work/$load.sock"
    echo "unix $load: $(timeout 60 "$lab" drive unix $load - "$work/$load.sock" $amount | tail -1)"
done

host many quic echo 127.0.0.1:0
many=$pid empty=$(resident "$pid")
"$lab" drive quic many "$work/many.seed" "$(at many)" $CONNECTIONS >"$work/drive.log" &
await handshake "$work/drive.log"
cat "$work/drive.log"
echo "memory: $empty KiB with no connection, $((($(resident "$many") - empty) / CONNECTIONS)) KiB more for each of $CONNECTIONS"

for spaces in 1 10; do
    mkdir "$work/idle$spaces"
    "$lab" idle $spaces "$work/idle$spaces" >"$work/idle$spaces.log" &
    pids[spaces]=$!
done
for spaces in 1 10; do await 'news ready' "$work/idle$spaces.log" $spaces; done
sleep 3
watches=()
idle "$CONNECTIONS connections" "$many" & watches+=($!)
idle "1 space with one peer, both ends in this process" "${pids[1]}" & watches+=($!)
idle "10 spaces with one peer each, both ends in this process" "${pids[10]}" & watches+=($!)
wait "${watches[@]}"
