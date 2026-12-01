"""Draws the AirKeys Zero icon in the flat style of the APPLaunch icons: a
raised blue keycap with an "A", wireless waves and a pointer, on a transparent
background. Drawn on a 100-unit grid at 2048 px and downsampled (anti-aliased).

python3 scripts/make_icon.py ->
    assets/airkeys-zero.png     100x100  APPLaunch icon
    assets/airkeys-zero_80.png   80x80   small launcher variant
    assets/icon-256.png         256x256  store icon
    assets/icon-512.png         512x512  README / social preview
"""

import math
import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "..", "assets")
S = 2048
K = S / 100.0

FACE_TOP = (98, 176, 255)
FACE_BOTTOM = (44, 122, 236)
SIDE = (27, 84, 178)
SIDE_DARK = (20, 64, 140)
GLYPH = (255, 255, 255)
WAVE = (61, 220, 132)
POINTER = (255, 200, 61)
POINTER_EDGE = (255, 255, 255)


def u(v):
    return v * K


def pts(points, dx=0.0, dy=0.0):
    return [(u(x + dx), u(y + dy)) for x, y in points]


def rounded_mask(box, radius):
    m = Image.new("L", (S, S), 0)
    ImageDraw.Draw(m).rounded_rectangle([u(v) for v in box], radius=u(radius), fill=255)
    return m


def vertical_gradient(top, bottom, y0, y1):
    """Full-size RGBA image: top colour above y0, bottom below y1, blend between."""
    g = Image.new("RGBA", (S, S))
    d = ImageDraw.Draw(g)
    a, b = int(u(y0)), int(u(y1))
    for y in range(S):
        t = min(1.0, max(0.0, (y - a) / float(max(1, b - a))))
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)) + (255,)
        d.line([(0, y), (S, y)], fill=c)
    return g


def shadow(mask, offset, blur, alpha, colour=(8, 18, 40)):
    sh = Image.new("RGBA", (S, S), colour + (0,))
    m = mask.filter(ImageFilter.GaussianBlur(u(blur)))
    m = ImageChops.offset(m, int(u(offset[0])), int(u(offset[1])))
    sh.putalpha(m.point(lambda v: int(v * alpha)))
    return sh


def arc_points(cx, cy, r, a0, a1, n=64):
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]


def arc_band(draw, cx, cy, r, width, a0, a1, fill):
    """A thick arc as one filled polygon (no seams) with round caps."""
    outer = arc_points(cx, cy, r + width / 2, a0, a1)
    inner = arc_points(cx, cy, r - width / 2, a0, a1)
    draw.polygon(pts(outer + inner[::-1]), fill=fill)
    for x, y in arc_points(cx, cy, r, a0, a1, n=1):
        rr = u(width / 2)
        draw.ellipse((u(x) - rr, u(y) - rr, u(x) + rr, u(y) + rr), fill=fill)


def draw():
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # --- keycap: soft shadow, side (3D), face with gradient, top sheen
    body = (9, 21, 75, 89)
    side_mask = rounded_mask((body[0], body[1] + 6, body[2], body[3] + 4), 16)
    face_mask = rounded_mask(body, 16)
    im.alpha_composite(shadow(side_mask, (0, 1.6), 2.2, 0.45))
    side = vertical_gradient(SIDE, SIDE_DARK, body[1] + 40, body[3] + 4)
    im.paste(side, (0, 0), side_mask)
    face = vertical_gradient(FACE_TOP, FACE_BOTTOM, body[1], body[3])
    im.paste(face, (0, 0), face_mask)
    sheen = Image.new("RGBA", (S, S), (255, 255, 255, 0))
    sheen_mask = rounded_mask((body[0] + 5, body[1] + 3, body[2] - 5, body[1] + 15), 9)
    sheen_mask = ImageChops.multiply(sheen_mask, face_mask).point(lambda v: int(v * 0.12))
    sheen.putalpha(sheen_mask)
    im.alpha_composite(sheen)

    # --- "A": outer shape minus its counter, so the face shows through
    glyph = Image.new("L", (S, S), 0)
    g = ImageDraw.Draw(glyph)
    g.polygon(pts([(26.5, 76), (37.4, 37), (46.6, 37), (57.5, 76), (49.6, 76), (47.2, 67.5),
                   (36.8, 67.5), (34.4, 76)]), fill=255)
    g.polygon(pts([(38.6, 60.2), (42.0, 47.6), (45.4, 60.2)]), fill=0)
    glyph_shadow = Image.new("RGBA", (S, S), (14, 60, 150, 0))
    glyph_shadow.putalpha(ImageChops.offset(glyph, 0, int(u(1.1))).point(lambda v: int(v * 0.55)))
    im.alpha_composite(glyph_shadow)
    im.paste(Image.new("RGBA", (S, S), GLYPH + (255,)), (0, 0), glyph)

    # --- wireless waves from the keycap's top-right corner
    d = ImageDraw.Draw(im)
    cx, cy = 72.0, 24.0
    for r in (8.5, 15.5, 22.5):
        arc_band(d, cx, cy, r, 4.6, 290, 340, WAVE)
    r = 2.7
    d.ellipse((u(cx - r), u(cy - r), u(cx + r), u(cy + r)), fill=WAVE)

    # --- pointer: soft shadow, thin white edge, yellow fill
    # Clear of the "A", resting on the keycap's bottom-right corner.
    tip = (63.5, 57.5)
    arrow = [(x * 0.92, y * 0.92) for x, y in
             [(0, 0), (0, 31), (7.6, 23.6), (12.6, 34.6), (18.2, 32.2), (13.2, 21.6), (22.4, 21.6)]]
    outer = Image.new("L", (S, S), 0)
    o = ImageDraw.Draw(outer)
    p = pts(arrow, *tip)
    o.polygon(p, fill=255)
    o.line(p + [p[0]], fill=255, width=int(u(3.6)), joint="curve")
    for x, y in p:
        rr = u(1.8)
        o.ellipse((x - rr, y - rr, x + rr, y + rr), fill=255)
    # A faint shadow in the keycap's own dark blue, not a dark halo.
    im.alpha_composite(shadow(outer, (0.3, 0.7), 0.7, 0.22, colour=SIDE_DARK))
    im.paste(Image.new("RGBA", (S, S), POINTER_EDGE + (255,)), (0, 0), outer)
    inner = Image.new("L", (S, S), 0)
    ImageDraw.Draw(inner).polygon(p, fill=255)
    inner = inner.filter(ImageFilter.MinFilter(int(u(1.0)) | 1))
    fill = vertical_gradient((255, 214, 92), (255, 182, 28), tip[1], tip[1] + 32)
    im.paste(fill, (0, 0), inner)
    return im


def main():
    os.makedirs(ASSETS, exist_ok=True)
    big = draw()
    for size, name in ((100, "airkeys-zero.png"), (80, "airkeys-zero_80.png"),
                       (256, "icon-256.png"), (512, "icon-512.png")):
        big.resize((size, size), Image.LANCZOS).save(os.path.join(ASSETS, name), optimize=True)
    print("icons written to", os.path.abspath(ASSETS))


if __name__ == "__main__":
    main()
