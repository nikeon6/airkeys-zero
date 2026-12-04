#!/usr/bin/env bash
# Fetches the libvosk.so that the package vendors, into .cache/vosk/libvosk.so
# (.cache/ is not in git). Run at build time on any Linux with curl and
# python3 (it needs no patchelf):
#
#     scripts/fetch-vosk.sh                 download the pinned PyPI wheel
#     scripts/fetch-vosk.sh --from FILE     use a copy downloaded beforehand:
#                                           the same wheel, or the GitHub
#                                           release zip vosk-linux-aarch64-0.3.45.zip
#
# Three sha256 pins, and any mismatch stops the build:
#   1. the file: the official Vosk 0.3.45 aarch64 wheel from PyPI (its digest
#      matches PyPI's own JSON record), or the GitHub release zip;
#   2. the library inside it, vosk/libvosk.so (the same bytes in both);
#   3. the library after one change: its DT_NEEDED entry for libatomic.so.1
#      is removed, as "patchelf --remove-needed libatomic.so.1" does (0.18.0,
#      byte for byte), so the package needs no libatomic1. libvosk uses none
#      of its symbols. Only the dynamic section's entries move up one slot.
# Nothing else is downloaded, and nothing native is ever fetched at run time.
# Nothing is done when the cached file already matches the last pin.
set -euo pipefail
cd "$(dirname "$0")/.."

WHEEL_URL=https://files.pythonhosted.org/packages/a4/23/3130a69fa0bf4f5566a52e415c18cd854bf561547bb6505666a6eb1bb625/vosk-0.3.45-py3-none-manylinux2014_aarch64.whl
WHEEL_SIZE=2368543
WHEEL_SHA256=54efb47dd890e544e9e20f0316413acec7f8680d04ec095c6140ab4e70262704
ZIP_SHA256=45e95d37755deb07568e79497d7feba8c03aee5a9e071df29961aa023fd94541
SO_SHA256=0e9df29f060a93cf3df3263a4d3635e1b75688a5fd84e86ade1599372e3c9597
PATCHED_SHA256=a860aee40b01d5680cbad8736c1f4b2e015034b4dd318c4c6f14d0ce95bce502
OUT=.cache/vosk/libvosk.so

FROM=
case "${1:-}" in
    "") ;;
    --from) FROM=${2:?usage: $0 [--from FILE]} ;;
    *) echo "usage: $0 [--from FILE]" >&2; exit 2 ;;
esac

sha256() { python3 -I -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }

if [ -f "$OUT" ] && [ ! -L "$OUT" ] && [ "$(sha256 "$OUT")" = "$PATCHED_SHA256" ]; then
    echo "$OUT already matches the pin"
    exit 0
fi

mkdir -p .cache/vosk
TMP=$(mktemp -d .cache/vosk/tmp.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
if [ -n "$FROM" ]; then
    cp -- "$FROM" "$TMP/src"
else
    curl --proto =https --tlsv1.2 --fail --silent --show-error --location \
        --max-filesize $((WHEEL_SIZE * 2)) --retry 3 -o "$TMP/src" "$WHEEL_URL"
fi

python3 -I - "$TMP/src" "$TMP/libvosk.so" "$WHEEL_SHA256" "$ZIP_SHA256" \
    "$SO_SHA256" "$PATCHED_SHA256" <<'PY'
import hashlib
import struct
import sys
import zipfile

src, out, wheel_pin, zip_pin, so_pin, patched_pin = sys.argv[1:]
MEMBERS = {wheel_pin: "vosk/libvosk.so", zip_pin: "vosk-linux-aarch64-0.3.45/libvosk.so"}


def fail(msg):
    sys.exit("fetch-vosk: " + msg)


def sha(data):
    return hashlib.sha256(data).hexdigest()


with open(src, "rb") as f:
    digest = sha(f.read())
if digest not in MEMBERS:
    fail("%s is not the pinned wheel or zip (sha256 %s)" % (src, digest))
with zipfile.ZipFile(src) as z:
    info = z.getinfo(MEMBERS[digest])
    if info.file_size > 16 << 20:
        fail("libvosk.so is too big")
    lib = bytearray(z.read(info))
if sha(lib) != so_pin:
    fail("libvosk.so does not match its pin")

# Remove DT_NEEDED libatomic.so.1 from an ELF64 little-endian aarch64 library:
# the other entries of the dynamic section move up one slot and a DT_NULL
# fills the last one. Nothing else changes.
if lib[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", lib, 0x12)[0] != 183:
    fail("libvosk.so is not an ELF64 aarch64 library")
phoff, = struct.unpack_from("<Q", lib, 0x20)
phentsize, phnum = struct.unpack_from("<HH", lib, 0x36)
heads = [struct.unpack_from("<IIQQQQQQ", lib, phoff + i * phentsize) for i in range(phnum)]
dynamic = [h for h in heads if h[0] == 2]           # PT_DYNAMIC
if len(dynamic) != 1:
    fail("libvosk.so has no single dynamic section")
off, size = dynamic[0][2], dynamic[0][5]
entries = [struct.unpack_from("<qQ", lib, off + 16 * k) for k in range(size // 16)]
strtab = [v for t, v in entries if t == 5]          # DT_STRTAB, an address
loads = [h for h in heads if h[0] == 1 and len(strtab) == 1 and h[3] <= strtab[0] < h[3] + h[5]]
if not loads:
    fail("libvosk.so's string table is not in a loaded segment")
strings = strtab[0] - loads[0][3] + loads[0][2]


def name(at):
    start = strings + at
    return bytes(lib[start:lib.index(b"\0", start)])


atomic = [k for k, (t, v) in enumerate(entries) if t == 1 and name(v) == b"libatomic.so.1"]
if len(atomic) != 1:
    fail("libvosk.so does not need libatomic.so.1 exactly once")
kept = entries[:atomic[0]] + entries[atomic[0] + 1:] + [(0, 0)]
for k, (tag, value) in enumerate(kept):
    struct.pack_into("<qQ", lib, off + 16 * k, tag, value)
if sha(lib) != patched_pin:
    fail("the patched libvosk.so does not match its pin")
with open(out, "wb") as f:
    f.write(lib)
print("libvosk.so: %s" % patched_pin)
PY

chmod 0644 "$TMP/libvosk.so"
mv -f "$TMP/libvosk.so" "$OUT"
echo "$OUT"
