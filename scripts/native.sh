#!/usr/bin/env bash
# Builds the static libraries that bc links, into .blood/native/out: scripts/native.sh. Only the first run needs the network.
set -euo pipefail
cd "$(dirname "$0")/.."

readonly OPENSSL=4.1.1 OPENSSL_SHA256=cb6a1080edd2f71fd0cf785d57df479fe67998aa166151f407cb50e50db8fc62
readonly NGTCP2=1.27.0 NGTCP2_SHA256=47a45831928b84f6829834326820b25ecc5728a4971dd1b0cbd7dd4aed99c4d7
# No configuration file, module or environment variable may change what the library does, and TLS 1.3 is all that bc speaks.
readonly OPENSSL_WITHOUT="no-shared no-module no-dso no-autoload-config no-legacy no-apps no-docs no-tests no-ui-console
    no-tls1 no-tls1_1 no-tls1_2 no-dtls no-psk no-srtp no-srp no-comp no-ocsp no-ct no-cms no-ts no-cmp no-http no-ech
    no-quic no-nextprotoneg no-sock no-gost no-rfc3779 no-uplink no-deprecated
    no-aria no-bf no-blake2 no-camellia no-cast no-des no-dh no-dsa no-ec2m no-idea no-lms no-md4 no-mdc2 no-ml-dsa
    no-rc2 no-rc4 no-rmd160 no-scrypt no-seed no-siphash no-siv no-slh-dsa no-sm2 no-sm3 no-sm4 no-whirlpool no-argon2
    no-err no-autoerrinit no-ssl-trace no-async no-thread-pool no-default-thread-pool no-multiblock no-ocb
    no-integrity-only-ciphers no-cmac no-hmac-drbg-kdf no-kbkdf no-krb5kdf no-pvkkdf no-snmpkdf no-sshkdf no-sskdf
    no-x942kdf no-x963kdf no-ikev2kdf no-srtpkdf"

# A Mac has no timeout, and no sha256sum before version 15.
command -v timeout >/dev/null || timeout() { perl -e 'alarm shift; exec @ARGV' "$@"; }
command -v sha256sum >/dev/null || sha256sum() { shasum -a 256 "$@"; }

readonly kept=$PWD/.blood/native
readonly built=$kept/out
recipe=$(sha256sum <scripts/native.sh)
mkdir -p "$kept"
if [ "$(cat "$built/recipe" 2>/dev/null)" != "$recipe" ]; then
    work=$(mktemp -d "$kept/work.XXXXXX")
    trap 'rm -rf "$work"' EXIT
    # source URL SHA256: unpacks an archive below $work, after its hash was checked.
    source_of() {
        local archive=$kept/${1##*/}
        if [ ! -f "$archive" ]; then
            timeout 600 curl -fsSL --proto '=https' --proto-redir '=https' -o "$work/archive" "$1"
            echo "$2  $work/archive" | sha256sum -c - >/dev/null
            mv "$work/archive" "$archive"
        fi
        echo "$2  $archive" | sha256sum -c - >/dev/null
        tar -xf "$archive" -C "$work" --no-same-owner
    }
    source_of "https://github.com/openssl/openssl/releases/download/openssl-$OPENSSL/openssl-$OPENSSL.tar.gz" $OPENSSL_SHA256
    source_of "https://github.com/ngtcp2/ngtcp2/releases/download/v$NGTCP2/ngtcp2-$NGTCP2.tar.xz" $NGTCP2_SHA256

    # No path of this computer and no date goes into the libraries: two builds give the same bytes.
    out=$work/root/nonexistent
    export SOURCE_DATE_EPOCH=0
    # With C23, the default of a new gcc, strtol is another function, and the program needs glibc 2.38 to start.
    export CFLAGS="-O2 -fPIC -std=gnu11 -ffunction-sections -fdata-sections -fno-unwind-tables -fno-asynchronous-unwind-tables"
    {
        cd "$work/openssl-$OPENSSL" &&
        # shellcheck disable=SC2086
        CFLAGS="${CFLAGS/-O2/-Os}" ./Configure $OPENSSL_WITHOUT --prefix=/nonexistent --libdir=lib --openssldir=/nonexistent &&
        make -j"$(getconf _NPROCESSORS_ONLN)" build_libs &&
        make install_dev DESTDIR="$work/root" &&
        cd "$work/ngtcp2-$NGTCP2" &&
        OPENSSL_CFLAGS=-I$out/include OPENSSL_LIBS="-L$out/lib -lssl -lcrypto" \
            ./configure --prefix=/nonexistent --enable-lib-only --disable-shared --with-openssl &&
        make -j"$(getconf _NPROCESSORS_ONLN)" install DESTDIR="$work/root"
    } >"$work/log" 2>&1 || { tail -n 30 "$work/log" >&2; exit 1; }
    mkdir "$out/licenses"
    cp "$work/openssl-$OPENSSL/LICENSE.txt" "$out/licenses/openssl-$OPENSSL"
    cp "$work/ngtcp2-$NGTCP2/COPYING" "$out/licenses/ngtcp2-$NGTCP2"
    # Without this folder the compiler and the linker would silently take the libraries of the system.
    echo '/// Only scripts/native.sh makes this file: a build that finds it has the pinned libraries.' >"$out/include/bc_pinned.h"
    echo "$recipe" >"$out/recipe"
    rm -rf "$built"
    mv "$out" "$built"
fi
