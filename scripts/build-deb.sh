#!/usr/bin/env bash
# Builds dist/airkeys-zero_<version>_all.deb. Needs dpkg-deb (Debian/Ubuntu,
# the CardputerZero itself, or the GitHub Actions runner).
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(python3 -c 'import re;print(re.search(r"__version__ = \"(.+?)\"", open("airkeys/__init__.py").read()).group(1))')
ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT
chmod 0755 "$ROOT"      # the package's "./" entry

# Every path follows the CardputerZero store's install rules: in /usr/bin,
# /usr/lib, systemd's unit directory... only names starting with the package
# name, and no file of another package's. (The only change to another service,
# bluetoothd's options, is made by airkeys-zero-bluetooth when the user asks.)
# airkeys-zero-update is the other root helper: the app runs it through sudo
# only when the user chooses Update now (see airkeys/update_root.py). Neither
# is setuid, and no sudoers rule is shipped. Both services run as the
# "airkeys-zero" user, never root: airkeysd, and airkeys-zero-coex, which
# keeps WiFi/Bluetooth coexistence on with CAP_NET_ADMIN alone (see
# airkeys/btcoex.py).
install -d "$ROOT/DEBIAN" "$ROOT/usr/bin" "$ROOT/usr/lib/airkeys-zero/airkeys" \
    "$ROOT/usr/lib/systemd/system" \
    "$ROOT/usr/share/APPLaunch/applications" "$ROOT/usr/share/APPLaunch/share/images" \
    "$ROOT/usr/share/doc/airkeys-zero"
install -m 644 airkeys/*.py "$ROOT/usr/lib/airkeys-zero/airkeys/"
install -m 755 packaging/bin/airkeysd packaging/bin/airkeys-zero-coex "$ROOT/usr/lib/airkeys-zero/"
install -m 755 packaging/bin/airkeys-zero packaging/bin/airkeys-zero-bluetooth \
    packaging/bin/airkeys-zero-update "$ROOT/usr/bin/"
install -m 644 packaging/airkeys-zero.service packaging/airkeys-zero-coex.service \
    "$ROOT/usr/lib/systemd/system/"
install -m 644 packaging/airkeys-zero.desktop "$ROOT/usr/share/APPLaunch/applications/"
install -m 644 assets/airkeys-zero.png assets/airkeys-zero_80.png "$ROOT/usr/share/APPLaunch/share/images/"
install -m 644 README.md LICENSE "$ROOT/usr/share/doc/airkeys-zero/"
# Installed-Size as dpkg-gencontrol counts the payload: each file rounded up
# to KiB, plus 1 KiB per directory including the root (on any filesystem).
SIZE=$(cd "$ROOT" && { find . -path ./DEBIAN -prune -o -type f -printf '%s\n';
                       find . -path ./DEBIAN -prune -o -type d -printf '1024\n'; } \
       | awk '{ s += int(($1 + 1023) / 1024) } END { print s }')
sed -e "s/@VERSION@/$VERSION/" -e "s/@SIZE@/$SIZE/" packaging/debian/control > "$ROOT/DEBIAN/control"
(cd "$ROOT" && find usr -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums)
install -m 755 packaging/debian/postinst packaging/debian/prerm packaging/debian/postrm "$ROOT/DEBIAN/"

mkdir -p dist
OUT="dist/airkeys-zero_${VERSION}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT"
echo "$OUT"
