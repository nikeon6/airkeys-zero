#!/usr/bin/env bash
# Fetches the two native libraries of Moonshine Voice that the package
# vendors, into .cache/moonshine/ (.cache/ is not in git). Run at build time
# on any Linux with curl and python3:
#
#     scripts/fetch-moonshine.sh                download the pinned PyPI wheel
#     scripts/fetch-moonshine.sh --from FILE    use a copy of that same wheel
#                                               downloaded beforehand
#
# Three pins, each a size and a sha256, and any mismatch stops the build:
#   1. the file: the official moonshine_voice 0.1.6 wheel for Linux aarch64
#      (manylinux_2_34) from PyPI; its digest matches PyPI's own JSON record;
#   2. moonshine_voice/libmoonshine.so inside it: Moonshine Voice's C library;
#   3. moonshine_voice.libs/libonnxruntime-ab8c4363.so.1 inside it: the ONNX
#      Runtime 1.23.2 that libmoonshine.so was built against (the wheel's own
#      copy, under the name libmoonshine.so's DT_NEEDED asks for).
# Only those two members are read from the wheel, with Python's zipfile:
# nothing else in it (its Python code, its numpy requirement) is ever run,
# installed or kept. Both libraries are packaged byte for byte as they are in
# the wheel, flat in /usr/lib/airkeys-zero/moonshine/ (libmoonshine.so's
# DT_RPATH starts with $ORIGIN; the voice worker also loads ONNX Runtime first
# by its absolute path, so no search path is ever used). Nothing native is
# ever fetched at run time. Nothing is done when both cached files already
# match their pins.
#
# Why this code and the models may be shipped: Moonshine's LICENSE at v0.1.6
# (github.com/moonshine-ai/moonshine), lines 1-5 and 19-20:
#   "The code in this repo (https://github.com/moonshine-ai/moonshine), apart from
#   the source in core/third-party, is licensed under the MIT License. Moonshine
#   models are released under the MIT License by default, in every language and at
#   every size. This includes all streaming speech-to-text models and all
#   English-language models."
#   "Any speech-to-text model not named in that list is MIT, including every
#   streaming model and the English Tiny and Base models."
# The core/third-party code built into libmoonshine.so (Eigen, kaldi-native-
# fbank, kissfft, nlohmann/json, utf8proc) and ONNX Runtime have their own
# licences: see packaging/THIRD-PARTY-NOTICES.
set -euo pipefail
cd "$(dirname "$0")/.."

WHEEL_URL=https://files.pythonhosted.org/packages/83/88/c2088ad66599aa81db816a4c0f1d25d00d40d1d9781c76a132990a86bedd/moonshine_voice-0.1.6-py3-none-manylinux_2_34_aarch64.whl
WHEEL_SIZE=18744603
WHEEL_SHA256=41bfd82ca61f1878e4681c25cf1a6c8f2692a14c2ca88a6840ffa00c452891fe
LIBMOONSHINE=moonshine_voice/libmoonshine.so
LIBMOONSHINE_SIZE=12377585
LIBMOONSHINE_SHA256=f87ab5b01ffaa94cbd409bff96265024a44b8b4742e493ae43c8927ee7b17dff
LIBORT=moonshine_voice.libs/libonnxruntime-ab8c4363.so.1
LIBORT_SIZE=18764337
LIBORT_SHA256=29f74af77fb522994054ad6c4f5094997d8e6dd3ca2968eb5586f4bee25ccff4
OUT=.cache/moonshine

FROM=
case "${1:-}" in
    "") ;;
    --from) FROM=${2:?usage: $0 [--from FILE]} ;;
    *) echo "usage: $0 [--from FILE]" >&2; exit 2 ;;
esac

sha256() { python3 -I -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$1"; }

# Is FILE a regular file (not a link) with this sha256?
cached() { [ -f "$1" ] && [ ! -L "$1" ] && [ "$(sha256 "$1")" = "$2" ]; }

if cached "$OUT/${LIBMOONSHINE##*/}" "$LIBMOONSHINE_SHA256" \
        && cached "$OUT/${LIBORT##*/}" "$LIBORT_SHA256"; then
    echo "$OUT already matches the pins"
    exit 0
fi

mkdir -p "$OUT"
TMP=$(mktemp -d "$OUT/tmp.XXXXXX")
trap 'rm -rf "$TMP"' EXIT
if [ -n "$FROM" ]; then
    cp -- "$FROM" "$TMP/src"
else
    curl --proto =https --tlsv1.2 --fail --silent --show-error --location \
        --max-filesize $((WHEEL_SIZE * 2)) --retry 3 -o "$TMP/src" "$WHEEL_URL"
fi

python3 -I - "$TMP/src" "$TMP" "$WHEEL_SIZE" "$WHEEL_SHA256" \
    "$LIBMOONSHINE" "$LIBMOONSHINE_SIZE" "$LIBMOONSHINE_SHA256" \
    "$LIBORT" "$LIBORT_SIZE" "$LIBORT_SHA256" <<'PY'
import hashlib
import os
import sys
import zipfile

src, out, wheel_size, wheel_pin = sys.argv[1:5]
members = sys.argv[5:]                  # (name, size, sha256) for each library


def fail(msg):
    sys.exit("fetch-moonshine: " + msg)


def sha(data):
    return hashlib.sha256(data).hexdigest()


if os.path.getsize(src) != int(wheel_size):
    fail("%s is not the pinned wheel (size %d)" % (src, os.path.getsize(src)))
with open(src, "rb") as f:
    digest = sha(f.read())
if digest != wheel_pin:
    fail("%s is not the pinned wheel (sha256 %s)" % (src, digest))
with zipfile.ZipFile(src) as z:
    for k in range(0, len(members), 3):
        name, size, pin = members[k], int(members[k + 1]), members[k + 2]
        try:
            info = z.getinfo(name)
        except KeyError:
            fail("the wheel has no %s" % name)
        # The size first: nothing bigger than the pin is ever unpacked.
        if info.file_size != size:
            fail("%s is %d bytes, not %d" % (name, info.file_size, size))
        data = z.read(info)
        if len(data) != size or sha(data) != pin:
            fail("%s does not match its pin" % name)
        with open(os.path.join(out, os.path.basename(name)), "wb") as f:
            f.write(data)
        print("%s: %s" % (os.path.basename(name), pin))
PY

for lib in "$LIBMOONSHINE" "$LIBORT"; do
    chmod 0644 "$TMP/${lib##*/}"
    mv -f "$TMP/${lib##*/}" "$OUT/"
    echo "$OUT/${lib##*/}"
done
