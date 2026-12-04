#!/usr/bin/env bash
# Builds dist/airkeys-zero_<version>_<arch>.deb (arm64 since 0.3.0: the
# package carries native speech libraries). Needs dpkg-deb and gzip (Debian/
# Ubuntu, the CardputerZero itself, or the GitHub Actions runner), the pinned
# libvosk.so in .cache/vosk/ and the pinned Moonshine Voice libraries in
# .cache/moonshine/: scripts/fetch-vosk.sh and scripts/fetch-moonshine.sh are
# run first, which download them (curl and python3) unless the cached copies
# already match their pins. Without network, give them the wheels (or Vosk's
# zip) with
#     VOSK_FROM=path/to/vosk-0.3.45-py3-none-manylinux2014_aarch64.whl \
#     MOONSHINE_FROM=path/to/moonshine_voice-0.1.6-py3-none-manylinux_2_34_aarch64.whl \
#         bash scripts/build-deb.sh
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(python3 -c 'import re;print(re.search(r"__version__ = \"(.+?)\"", open("airkeys/__init__.py").read()).group(1))')
# One place says the architecture: the control file (the store checks that the
# file name matches it).
ARCH=$(sed -n 's/^Architecture: *//p' packaging/debian/control)

# The vendored library, checked against the last of fetch-vosk.sh's three pins
# once more here: whatever is in .cache, only those bytes are packaged.
LIBVOSK=.cache/vosk/libvosk.so
PIN=$(sed -n 's/^PATCHED_SHA256=//p' scripts/fetch-vosk.sh)
if [ -n "${VOSK_FROM:-}" ]; then
    bash scripts/fetch-vosk.sh --from "$VOSK_FROM"
else
    bash scripts/fetch-vosk.sh
fi
if [ -L "$LIBVOSK" ] || [ "$(sha256sum < "$LIBVOSK" | cut -d' ' -f1)" != "$PIN" ]; then
    echo "$LIBVOSK does not match its pin" >&2
    exit 1
fi

# Moonshine Voice's two libraries, checked the same way against
# fetch-moonshine.sh's pins: libmoonshine.so and the ONNX Runtime it needs,
# both exactly as in the pinned wheel. Nothing else from the wheel is packaged.
MOONSHINE_LIB=.cache/moonshine/libmoonshine.so
ORT_LIB=.cache/moonshine/libonnxruntime-ab8c4363.so.1
if [ -n "${MOONSHINE_FROM:-}" ]; then
    bash scripts/fetch-moonshine.sh --from "$MOONSHINE_FROM"
else
    bash scripts/fetch-moonshine.sh
fi
for lib in "$MOONSHINE_LIB=LIBMOONSHINE_SHA256" "$ORT_LIB=LIBORT_SHA256"; do
    file=${lib%=*}
    pin=$(sed -n "s/^${lib#*=}=//p" scripts/fetch-moonshine.sh)
    if [ -z "$pin" ] || [ -L "$file" ] || [ "$(sha256sum < "$file" | cut -d' ' -f1)" != "$pin" ]; then
        echo "$file does not match its pin" >&2
        exit 1
    fi
done

ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT
chmod 0755 "$ROOT"      # the package's "./" entry

# Every path follows the CardputerZero store's install rules: in /usr/bin,
# /usr/lib, systemd's unit directory... only names starting with the package
# name, and no file of another package's. (The only change to another service,
# bluetoothd's options, is made by airkeys-zero-bluetooth when the user asks.)
# airkeys-zero-update and airkeys-zero-desktop are the other root helpers: the
# app runs them through sudo only when the user chooses Update now, or when
# voice dictation pauses the HDMI desktop (see airkeys/update_root.py and
# airkeys/desktop.py). None is setuid, and no sudoers rule is shipped. Both
# services run as the "airkeys-zero" user, never root: airkeysd, and
# airkeys-zero-coex, which keeps WiFi/Bluetooth coexistence on with
# CAP_NET_ADMIN alone (see airkeys/btcoex.py). The voice worker
# (airkeys-zero-voice) and the speech libraries are private to the app, so
# they live in /usr/lib/airkeys-zero, not on PATH: libvosk.so, and Moonshine
# Voice's pair flat in /usr/lib/airkeys-zero/moonshine/ (libmoonshine.so finds
# ONNX Runtime next to itself through its $ORIGIN RPATH, and the worker loads
# both by absolute path anyway). Their provenance and licences are in
# THIRD-PARTY-NOTICES. ONNX Runtime's own notices, for the code inside it, are
# onnxruntime-ThirdPartyNotices.txt.gz: 320 KB of text, gzipped as Debian
# Policy 12.3 asks of big documents (-n: no file name or time stamp inside, so
# the same text always gives the same bytes).
install -d "$ROOT/DEBIAN" "$ROOT/usr/bin" "$ROOT/usr/lib/airkeys-zero/airkeys" \
    "$ROOT/usr/lib/airkeys-zero/moonshine" "$ROOT/usr/lib/systemd/system" \
    "$ROOT/usr/share/APPLaunch/applications" "$ROOT/usr/share/APPLaunch/share/images" \
    "$ROOT/usr/share/doc/airkeys-zero"
install -m 644 airkeys/*.py "$ROOT/usr/lib/airkeys-zero/airkeys/"
install -m 755 packaging/bin/airkeysd packaging/bin/airkeys-zero-coex \
    packaging/bin/airkeys-zero-voice "$ROOT/usr/lib/airkeys-zero/"
install -m 644 "$LIBVOSK" "$ROOT/usr/lib/airkeys-zero/"
install -m 644 "$MOONSHINE_LIB" "$ORT_LIB" "$ROOT/usr/lib/airkeys-zero/moonshine/"
install -m 755 packaging/bin/airkeys-zero packaging/bin/airkeys-zero-bluetooth \
    packaging/bin/airkeys-zero-update packaging/bin/airkeys-zero-desktop "$ROOT/usr/bin/"
install -m 644 packaging/airkeys-zero.service packaging/airkeys-zero-coex.service \
    "$ROOT/usr/lib/systemd/system/"
install -m 644 packaging/airkeys-zero.desktop "$ROOT/usr/share/APPLaunch/applications/"
install -m 644 assets/airkeys-zero.png assets/airkeys-zero_80.png "$ROOT/usr/share/APPLaunch/share/images/"
install -m 644 README.md LICENSE packaging/THIRD-PARTY-NOTICES "$ROOT/usr/share/doc/airkeys-zero/"
gzip -9n -c packaging/licenses/onnxruntime-ThirdPartyNotices.txt \
    > "$ROOT/usr/share/doc/airkeys-zero/onnxruntime-ThirdPartyNotices.txt.gz"
chmod 644 "$ROOT/usr/share/doc/airkeys-zero/onnxruntime-ThirdPartyNotices.txt.gz"
# Installed-Size as dpkg-gencontrol counts the payload: each file rounded up
# to KiB, plus 1 KiB per directory including the root (on any filesystem).
SIZE=$(cd "$ROOT" && { find . -path ./DEBIAN -prune -o -type f -printf '%s\n';
                       find . -path ./DEBIAN -prune -o -type d -printf '1024\n'; } \
       | awk '{ s += int(($1 + 1023) / 1024) } END { print s }')
sed -e "s/@VERSION@/$VERSION/" -e "s/@SIZE@/$SIZE/" packaging/debian/control > "$ROOT/DEBIAN/control"
(cd "$ROOT" && find usr -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums)
install -m 755 packaging/debian/postinst packaging/debian/prerm packaging/debian/postrm "$ROOT/DEBIAN/"

mkdir -p dist
OUT="dist/airkeys-zero_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT"
echo "$OUT"
