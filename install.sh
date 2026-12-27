#!/bin/sh
# Installs bc in ~/.local/bin, or updates the one there and keeps its terminals running:
#
#   curl -fsSL https://raw.githubusercontent.com/Walkercito/blood-core/main/install.sh | sh
#
# BC_VERSION=0.1.0 picks a version. BC_RELEASES_URL is another place with the same files.
set -eu

releases=${BC_RELEASES_URL:-https://github.com/Walkercito/blood-core/releases}
bin=$HOME/.local/bin

fail() {
    echo "install: $*" >&2
    exit 1
}

# All of it is read before any of it runs: a download that is cut off does nothing.
main() {
    for tool in curl tar gzip; do
        command -v "$tool" >/dev/null || fail "$tool is missing"
    done
    case "$(uname -s)" in
        Linux) system=linux check=sha256sum needs="glibc 2.35 or later" ;;
        Darwin) system=macos check="shasum -a 256" needs="macOS 15 or later" ;;
        *) fail "bc runs on Linux and macOS; on Windows, run this inside WSL" ;;
    esac
    case "$(uname -m)" in
        x86_64 | amd64) arch=x86_64 ;;
        aarch64 | arm64) arch=arm64 ;;
        *) fail "there is no build for $(uname -m); build bc from its source" ;;
    esac
    [ "$system-$arch" != macos-x86_64 ] || fail "there is no build for a Mac with an Intel processor"
    command -v "${check%% *}" >/dev/null || fail "${check%% *} is missing"
    if [ -e "$bin/bc" ]; then
        was=$("$bin/bc" --version </dev/null 2>/dev/null) || was=
        case "$was" in
            "blood-core "*) ;;
            *) fail "another program is at $bin/bc, or a bc that does not run; move it away first" ;;
        esac
    fi

    if [ -n "${BC_VERSION:-}" ]; then from=$releases/download/v${BC_VERSION#v}; else from=$releases/latest/download; fi
    file=bc-$system-$arch.tar.gz
    mkdir -p "$bin"
    # Beside its place and not in /tmp, where programs may not be allowed to run.
    work=$(mktemp -d "$bin/.bc-install.XXXXXX")
    trap 'rm -rf "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    for name in "$file" SHA256SUMS; do
        curl -fsSL -o "$work/$name" "$from/$name" || fail "$from/$name could not be downloaded"
    done
    (cd "$work" && grep -F "  $file" SHA256SUMS | $check -c - >/dev/null 2>&1) || fail "$file is damaged: its SHA-256 is not the published one"
    tar -xzf "$work/$file" -C "$work" bc
    now=$("$work/bc" --version </dev/null) || fail "this bc does not run here: it needs $needs"

    if [ -z "${was:-}" ]; then
        mv "$work/bc" "$bin/bc"
        echo "$now is at $bin/bc"
    elif [ "$was" = "$now" ]; then
        echo "$now is already at $bin/bc"
    else
        "$bin/bc" update --from "$work/bc" >/dev/null
        echo "$bin/bc was $was and is $now"
    fi
    case ":$PATH:" in
        *":$bin:"*) ;;
        *) echo "add $bin to your PATH, before the folder of the calculator bc" ;;
    esac
}

main
