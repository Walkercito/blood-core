#!/usr/bin/env bash
# Runs the package between real processes in own network namespaces: scripts/proof.sh [CASE...]
set -euo pipefail
cd "$(dirname "$0")/.."

readonly CASES="nat-plain nat-one-random nat-both-random udp-blocked proxy two-addresses v6-direct v6-relay dual-stack stale-v6 full-socket strangers floods cores bc-direct bc-relay bc-proxy bc-deaf bc-mute"
readonly RELAY4=203.0.113.10 RELAY6=fd00::10

if [ "${1:-}" != inside ]; then
    for tool in unshare ip nft tc ss cc python3 blood; do
        command -v "$tool" >/dev/null || { echo "proof.sh needs $tool" >&2; exit 1; }
    done
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    { scripts/lab.sh "$work/lab" && scripts/build.sh "$work/bc"; } >"$work/build.log" 2>&1 || { cat "$work/build.log" >&2; exit 1; }
    status=0
    runs=()
    for name in ${*:-$CASES}; do
        mkdir "$work/$name"
        (
            if timeout -k 5 120 unshare -Urnmpf --mount-proc --kill-child "$0" inside "$work" "$name" >"$work/$name/said" 2>"$work/$name/errors"; then
                echo "ok $name: $(cat "$work/$name/said")"
            else
                echo "not ok $name: $(cat "$work/$name/said" "$work/$name/errors")"
                tail -n 15 "$work/$name"/*.log 2>/dev/null | grep -vE "bc[irs]1_"
                exit 1
            fi
        ) &
        runs+=($!)
    done
    for run in "${runs[@]}"; do wait "$run" || status=1; done
    exit $status
fi

lab=$2/lab here=$2/$3 name=$3
mount -t tmpfs none /run
ip link set lo up
in_ns() { ip netns exec "$@"; }
fail() { echo "$*"; exit 1; }
milliseconds() { echo $(($(date +%s%N) / 1000000)); }

allow_v6() { in_ns "$1" sh -c 'for i in all default lo; do echo 0 >/proc/sys/net/ipv6/conf/$i/disable_ipv6; done'; }
public() {
    ip netns add pub
    allow_v6 pub
    in_ns pub ip link add br0 type bridge
    in_ns pub ip addr add $RELAY4/24 dev br0
    in_ns pub ip addr add $RELAY6/64 dev br0 nodad
    in_ns pub ip link set br0 up
    in_ns pub ip link set lo up
}
# host NAME ADDRESS...: a computer on the public net.
host() {
    local name=$1 at
    shift
    ip netns add "$name"
    allow_v6 "$name"
    ip link add eth0 netns "$name" type veth peer name "to$name" netns pub
    in_ns pub ip link set "to$name" master br0 up
    for at in "$@"; do in_ns "$name" ip addr add "$at" dev eth0 $([[ $at == *:* ]] && echo nodad); done
    in_ns "$name" ip link set eth0 up
    in_ns "$name" ip link set lo up
}
# behind NAME NUMBER plain|random: a computer behind an own router that changes addresses.
behind() {
    local name=$1 number=$2 kind=$3 how=masquerade
    ip netns add "nat$name"
    ip netns add "$name"
    ip link add "out$name" netns "nat$name" type veth peer name "to$name" netns pub
    ip link add "in$name" netns "nat$name" type veth peer name eth0 netns "$name"
    in_ns pub ip link set "to$name" master br0 up
    in_ns "nat$name" ip addr add "203.0.113.$number/24" dev "out$name"
    in_ns "nat$name" ip addr add "10.$number.0.1/24" dev "in$name"
    in_ns "nat$name" ip link set "out$name" up
    in_ns "nat$name" ip link set "in$name" up
    in_ns "nat$name" sysctl -qw net.ipv4.ip_forward=1
    in_ns "$name" ip addr add "10.$number.0.2/24" dev eth0
    in_ns "$name" ip link set eth0 up
    in_ns "$name" ip link set lo up
    in_ns "$name" ip route add default via "10.$number.0.1"
    [ "$kind" = random ] && how="masquerade fully-random"
    in_ns "nat$name" nft -f - <<RULES
table ip home {
    chain out { type nat hook postrouting priority 100; oifname "out$name" $how; }
    chain own { type filter hook input priority 0; policy drop; iifname "in$name" accept; ct state established,related accept; }
    chain through { type filter hook forward priority 0; policy drop; iifname "in$name" accept; ct state established,related accept; }
}
RULES
}
# drops NAME RULE: the computer sends nothing that fits the rule, and nobody tells it.
drops() { in_ns "$1" nft "add table inet wall; add chain inet wall out { type filter hook output priority 0; }; add rule inet wall out $2 drop"; }

declare -A orders
# core NAME NAMESPACE lab-arguments...
core() {
    local name=$1 space=$2 to
    shift 2
    rm -f "$here/$name.in"
    mkfifo "$here/$name.in"
    in_ns "$space" "$lab" "$@" <"$here/$name.in" >>"$here/$name.log" 2>&1 &
    exec {to}>"$here/$name.in"
    orders[$name]=$to
}
tell() { echo "$2" >&"${orders[$1]}"; }
# await NAME PATTERN [TENTHS]: the last line that fits.
await() {
    for _ in $(seq "${3:-150}"); do
        if grep -E "$2" "$here/$1.log" | tail -1 | grep .; then return; fi
        sleep 0.1
    done
    fail "$1 never said '$2'"
}
found() {
    core a a found "$here/a" "$1" home a
    await a '^up' >/dev/null
}
relay() {
    tell a card
    core relay pub serve "$here/relay" "$1" "$(await a '^card' | cut -d' ' -f2)"
    tell a "relay $(await relay '^up' | cut -d' ' -f3) ${2:-$1}"
    await a '^done relay' >/dev/null
    [ -z "${2:-}" ] || tell a "resolve $2 $1"
    sleep 1
}
invite() {
    tell a invite
    await a '^invite' | cut -d' ' -f2
}
joined() {
    core "$1" "$1" join "$here/$1" "$2" "$(invite)" "$1"
    await "$1" '^news ready' >/dev/null
}
# expect NAME WAY [SECONDS]: how it reaches `a`.
expect() {
    local got=
    for _ in $(seq "${3:-10}"); do
        tell "$1" "where a"
        sleep 1
        got=$(grep '^where' "$here/$1.log" | tail -1)
        if [[ $got == "where a $2"* ]]; then echo -n "$1 is ${got#where a }; "; return; fi
    done
    fail "$1 reaches a so: '$got', not '$2'"
}
tcp_of() { in_ns "$1" ss -Htn state established | wc -l; }

nat() {
    public
    behind a 1 "$1"
    behind b 2 "$2"
    found 0.0.0.0:0
    relay $RELAY4:7000
    joined b 0.0.0.0:0
    sleep 5
    expect b "$3"
}

udp_blocked() {
    public
    host a 203.0.113.1/24
    host b 203.0.113.2/24
    found 0.0.0.0:0
    relay $RELAY4:7000
    drops b "meta l4proto udp"
    local began=$(milliseconds)
    joined b 0.0.0.0:0
    echo -n "joined in $(($(milliseconds) - began)) ms; "
    expect b relayed
    [ "$(tcp_of b)" = 1 ] || fail "$(tcp_of b) TCP connections"
    in_ns b nft flush ruleset
    expect b direct 75
    sleep 3
    [ "$(tcp_of b)" = 0 ] || fail "TCP stays although UDP works"
    echo "TCP is closed after UDP came back"
}

through_proxy() {
    public
    host a 203.0.113.1/24
    host b 203.0.113.2/24
    found 0.0.0.0:0
    relay $RELAY4:443 relay.test:443
    in_ns pub python3 scripts/proxy.py $RELAY4 3128 relay.test $RELAY4 'ann:open/sesame' >"$here/proxy.log" &
    in_ns b nft "add table inet wall; add chain inet wall out { type filter hook output priority 0; policy drop; }; add rule inet wall out tcp dport 3128 accept"
    export HTTPS_PROXY=http://ann:open%2Fsesame@$RELAY4:3128
    joined b 0.0.0.0:0
    expect b relayed
    grep -q 'sesame' "$here"/[ab].log "$here/relay.log" && fail "the password is in a log"
    echo "$(head -1 "$here/proxy.log")"
}

two_addresses() {
    ip addr add 10.0.0.1/24 dev lo
    ip addr add 10.0.0.2/24 dev lo
    echo 0 >/proc/sys/net/ipv6/conf/all/disable_ipv6
    echo 0 >/proc/sys/net/ipv6/conf/lo/disable_ipv6
    ip addr add fd00::1/64 dev lo nodad
    ip addr add fd00::2/64 dev lo nodad
    local at
    for at in 0.0.0.0:7000 '[::]:7001'; do
        "$lab" host quic echo "$here/seed${at##*:}" "$at" >"$here/host${at##*:}.log" 2>&1 &
        until grep -q '^up' "$here/host${at##*:}.log"; do sleep 0.05; done
    done
    for at in 10.0.0.1:7000 10.0.0.2:7000 10.0.0.1:7001 10.0.0.2:7001 '[fd00::1]:7001' '[fd00::2]:7001'; do
        timeout 5 "$lab" drive quic echo "$here/seed${at##*:}" "$at" 100 >"$here/drive.log" 2>&1 || fail "$at does not answer"
        echo -n "$at "
    done
    echo "answer from where they were asked"
}

v6_direct() {
    public
    host a fd00::1/64
    host b fd00::2/64
    found '[::]:0'
    joined b '[::]:0'
    expect b 'direct [fd00::1]'
}

v6_relay() {
    public
    host a fd00::1/64
    host b fd00::2/64
    drops b "ip6 daddr fd00::1"
    drops a "ip6 daddr fd00::2"
    found '[::]:0'
    relay "[$RELAY6]:7000"
    joined b '[::]:0'
    sleep 5
    expect b relayed
}

dual_stack() {
    public
    host a 203.0.113.1/24 fd00::1/64
    host b 203.0.113.2/24
    host c fd00::3/64
    found '[::]:0'
    joined b 0.0.0.0:0
    joined c '[::]:0'
    expect b 'direct 203.0.113.1'
    expect c 'direct [fd00::1]'
}

stale_v6() {
    public
    host a 203.0.113.1/24 fd00::1/64
    host b 203.0.113.2/24 fd00::2/64
    found '[::]:0'
    drops b "ip6 daddr fd00::/64"
    local began=$(milliseconds) took
    joined b '[::]:0'
    took=$(($(milliseconds) - began))
    [ $took -lt 2000 ] || fail "joined only after $took ms"
    expect b 'direct 203.0.113.1'
    echo "joined in $took ms"
}

counted() { awk -v want="$1" '$1 == "Udp:" { if (!names) { names = split($0, name) } else for (i = 2; i <= names; i++) if (name[i] == want) print $i }' /proc/net/snmp; }

# The queue of a slow device keeps what the socket sent. Two windows do not fill the send buffer that the package asks for,
# so the shim makes it small.
full_socket() {
    ip link set lo mtu 1500
    tc qdisc add dev lo root tbf rate 400mbit burst 32k limit 100m
    cc -shared -fPIC -o "$here/small.so" -x c - <<'SHIM'
#define _GNU_SOURCE
#include <dlfcn.h>
#include <sys/socket.h>
int setsockopt(int fd, int level, int name, const void *value, socklen_t len) {
    int (*real)(int, int, int, const void *, socklen_t) = dlsym(RTLD_NEXT, "setsockopt"), small = 32768;
    return real(fd, level, name, level == SOL_SOCKET && name == SO_SNDBUF ? &small : value, len);
}
SHIM
    export LD_PRELOAD=$here/small.so
    "$lab" host quic echo "$here/seed" 127.0.0.1:7000 >"$here/host.log" 2>&1 &
    until grep -q '^up' "$here/host.log"; do sleep 0.05; done
    timeout 30 "$lab" drive quic pour "$here/seed" 127.0.0.1:7000 64 >"$here/pour.log" 2>&1 &
    local pour=$!
    timeout 30 "$lab" drive quic echo "$here/seed" 127.0.0.1:7000 200 >"$here/echo.log" 2>&1 || fail "no answer beside the load"
    wait $pour || fail "the connection was lost"
    [ "$(counted SndbufErrors)" -gt 0 ] || fail "the socket was never full"
    echo "$(tail -qn 1 "$here/pour.log"); beside it $(tail -qn 1 "$here/echo.log"); the socket was full $(counted SndbufErrors) times"
}

# Real addresses use up the handshakes of strangers. A member comes back in that time, also after a restart of the core.
strangers() {
    ip addr add 10.0.0.1/24 dev lo
    ip addr add 10.0.0.2/24 dev lo
    ip addr add 10.0.0.3/24 dev lo
    ip route add local 10.66.0.0/16 dev lo
    local own=$$ began round
    in_ns() { shift; "$@"; }
    found 10.0.0.1:7000
    joined b 10.0.0.2:0
    sleep 2
    tell b quit
    sleep 0.5
    timeout 60 python3 scripts/flood.py strangers 7000 0 20 100 >"$here/sent" &
    sleep 3
    for round in before after; do
        rm "$here/b.log"
        began=$(milliseconds)
        core b - open "$here/b" 10.0.0.2:0
        await b '^news up' 50 >/dev/null
        echo -n "the member is back in $(($(milliseconds) - began)) ms $round a restart of the core; "
        tell b quit
        sleep 0.5
        [ $round = before ] || break
        tell a quit
        sleep 0.5
        core a - open "$here/a" 10.0.0.1:7000
        sleep 5
    done
    core c - join "$here/c" 10.0.0.3:0 "$(invite)" c
    sleep 3
    grep -q '^news ready' "$here/c.log" && echo "a new one got in too" || echo "a new one has to wait"
}

resident() { awk '/^Pss:/ {print $2}' "/proc/$1/smaps_rollup"; }
used() { awk '{print ($14 + $15) * 10}' "/proc/$1/stat"; }

floods() {
    local each=4 keys=6000 most=8192 host port kind old victim before flood fresh
    "$lab" host quic echo "$here/seed" 127.0.0.1:0 >"$here/host.log" 2>&1 &
    host=$!
    until grep -q '^up' "$here/host.log"; do sleep 0.05; done
    port=$(awk '/^up/ {print $2}' "$here/host.log")
    for kind in garbage first token peer; do
        timeout 30 "$lab" drive quic typing "$here/seed" "127.0.0.1:$port" $keys >"$here/old.log" 2>&1 &
        old=$!
        sleep 0.3
        victim=$(ss -Huan | awk '{n = split($4, a, ":"); print a[n]}' | grep -vx "$port" | head -1)
        before=$(used $host)
        timeout 30 python3 scripts/flood.py $kind "$port" "$victim" $each "${RATE:-100000}" >"$here/sent" &
        flood=$!
        sleep 1
        fresh=$(timeout 20 "$lab" drive quic echo "$here/seed" "127.0.0.1:$port" 1000) || fail "$kind: nobody new gets in"
        wait $flood
        wait $old || fail "$kind: the connection from before was lost"
        [ "$(resident $host)" -lt $most ] || fail "$kind: $(resident $host) KiB"
        printf '\n    %s: %s packets/s, %s ms of cpu in %s s, %s KiB; before: %s; during: %s' $kind $(($(cat "$here/sent") / each)) $(($(used $host) - before)) $each "$(resident $host)" "$(tail -1 "$here/old.log")" "$fresh"
    done
}

# apart BC direct|relay|proxy|deaf|mute: `bc` itself between two computers, which cannot talk directly in the cases relay and proxy.
apart() {
    local bc=$1
    public
    host a 203.0.113.1/24
    host b 203.0.113.2/24
    echo "$RELAY4 relay.test" >/run/hosts
    mount --bind /run/hosts /etc/hosts
    printf '#!/bin/sh\nexec ip netns exec "$HOST" %s "$@"\n' "$bc" >"$here/bc"
    chmod +x "$here/bc"
    if [ "$2" = proxy ]; then
        in_ns pub python3 scripts/proxy.py $RELAY4 3128 relay.test $RELAY4 'ann:open/sesame' >"$here/proxy.log" &
        in_ns b nft "add table inet wall; add chain inet wall out { type filter hook output priority 0; policy drop; }; add rule inet wall out oifname lo accept; add rule inet wall out tcp dport 3128 accept"
    elif [ "$2" = relay ]; then
        drops a "ip daddr 203.0.113.2"
        drops b "ip daddr 203.0.113.1"
    fi
    timeout 110 python3 -B scripts/apart.py "$here/bc" "$here" "$2"
    [ "$2" != proxy ] || grep -qx "asked for relay.test:443" "$here/proxy.log" || fail "the proxy got no name"
}

case $name in
    nat-plain) nat plain plain direct ;;
    nat-one-random) nat plain random relayed ;;
    nat-both-random) nat random random relayed ;;
    udp-blocked) udp_blocked ;;
    proxy) through_proxy ;;
    two-addresses) two_addresses ;;
    v6-direct) v6_direct ;;
    v6-relay) v6_relay ;;
    dual-stack) dual_stack ;;
    stale-v6) stale_v6 ;;
    full-socket) full_socket ;;
    strangers) strangers ;;
    floods) floods ;;
    cores) timeout 80 python3 -B scripts/cores.py "$2/bc" "$lab" "$here" ;;
    bc-direct) apart "$2/bc" direct ;;
    bc-relay) apart "$2/bc" relay ;;
    bc-proxy) apart "$2/bc" proxy ;;
    bc-deaf) apart "$2/bc" deaf ;;
    bc-mute) apart "$2/bc" mute ;;
    *) fail "no such case" ;;
esac
