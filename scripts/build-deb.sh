#!/usr/bin/env bash
# Builds dist/airkeys-zero_<version>_all.deb. Needs dpkg-deb (Debian/Ubuntu,
# the CardputerZero itself, or the GitHub Actions runner).
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(python3 -c 'import re;print(re.search(r"__version__ = \"(.+?)\"", open("airkeys/__init__.py").read()).group(1))')
ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT

install -d "$ROOT/DEBIAN" "$ROOT/usr/bin" "$ROOT/usr/lib/airkeys-zero/airkeys" \
    "$ROOT/usr/lib/systemd/system/bluetooth.service.d" "$ROOT/usr/lib/sysusers.d" \
    "$ROOT/usr/share/APPLaunch/applications" "$ROOT/usr/share/APPLaunch/share/images" \
    "$ROOT/usr/share/doc/airkeys-zero"
install -m 644 airkeys/*.py "$ROOT/usr/lib/airkeys-zero/airkeys/"
install -m 755 packaging/bin/airkeysd packaging/bin/airkeys-zero "$ROOT/usr/bin/"
install -m 644 packaging/airkeys-zero.service "$ROOT/usr/lib/systemd/system/"
install -m 644 packaging/airkeys-zero.sysusers "$ROOT/usr/lib/sysusers.d/airkeys-zero.conf"
install -m 644 packaging/bluetooth-airkeys.conf "$ROOT/usr/lib/systemd/system/bluetooth.service.d/airkeys-zero.conf"
install -m 644 packaging/airkeys-zero.desktop "$ROOT/usr/share/APPLaunch/applications/"
install -m 644 assets/airkeys-zero.png assets/airkeys-zero_80.png "$ROOT/usr/share/APPLaunch/share/images/"
install -m 644 README.md LICENSE "$ROOT/usr/share/doc/airkeys-zero/"
sed "s/@VERSION@/$VERSION/" packaging/debian/control > "$ROOT/DEBIAN/control"
install -m 755 packaging/debian/postinst packaging/debian/prerm packaging/debian/postrm "$ROOT/DEBIAN/"

mkdir -p dist
OUT="dist/airkeys-zero_${VERSION}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT"
echo "$OUT"
