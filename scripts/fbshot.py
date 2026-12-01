"""Screenshot of the CardputerZero LCD framebuffer (RGB565) to a PNG.

python3 scripts/fbshot.py out.png
"""

import sys

import numpy as np
from PIL import Image

W, H = 320, 170


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "screenshot.png"
    with open("/dev/fb0", "rb") as f:
        raw = f.read(W * H * 2)
    px = np.frombuffer(raw, dtype="<u2").reshape(H, W)
    rgb = np.dstack((((px >> 11) & 0x1F) << 3, ((px >> 5) & 0x3F) << 2, (px & 0x1F) << 3)).astype(np.uint8)
    Image.fromarray(rgb, "RGB").save(out)
    print(out)


if __name__ == "__main__":
    main()
