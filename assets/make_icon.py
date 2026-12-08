#!/usr/bin/env python3
"""Draw the app icon: a flat-panel dish sending signal arcs to a satellite, on the
dashboard's own dark tile and palette.

Writes, next to this script:
    starlink_monitor.ico   16-256 px, each size drawn on its own (not one image
                           scaled), with simpler drawings at the small sizes
    starlink_monitor.png   256 px, for the Tk window icon off Windows

Usage:  python assets/make_icon.py [--preview OUT.png]
Needs Pillow. Re-run it after changing the drawing, then rebuild the exe.
"""
import argparse
import math
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SS = 8                                   # supersampling factor per size

# The dashboard's palette (starlink_dashboard.py)
BG_TOP, BG_BOTTOM = (28, 35, 48), (13, 17, 23)        # tile gradient
BORDER = (48, 54, 61)
FACE_HI, FACE_LO = (230, 237, 243), (166, 176, 188)   # panel face gradient
EDGE = (88, 96, 108)                                   # panel thickness
GRID = (139, 148, 158)
BLUE = (88, 166, 255)
WHITE = (230, 237, 243)

# Geometry, in units of the tile (0..1)
PANEL = [(0.10, 0.60), (0.40, 0.42), (0.57, 0.70), (0.27, 0.88)]  # TL, TR, BR, BL
SAT = (0.755, 0.245)


def lerp(a, b, t):
    return tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


def centroid(pts):
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def draw(size):
    """Render one icon size. Small sizes drop the grid, the border and an arc."""
    n = size * SS
    small = size <= 24
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))

    # tile: rounded square with a vertical gradient
    inset = 0 if small else round(0.03 * n)
    radius = round((0.16 if small else 0.20) * n)
    grad = Image.new("RGBA", (n, n))
    gd = ImageDraw.Draw(grad)
    for y in range(n):
        gd.line([(0, y), (n, y)], fill=lerp(BG_TOP, BG_BOTTOM, y / (n - 1)) + (255,))
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [inset, inset, n - 1 - inset, n - 1 - inset], radius=radius, fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    if not small:
        d.rounded_rectangle([inset, inset, n - 1 - inset, n - 1 - inset],
                            radius=radius, outline=BORDER + (255,),
                            width=max(SS, round(0.012 * n)))

    px = lambda p: (p[0] * n, p[1] * n)  # noqa: E731

    # signal arcs from the panel center toward the satellite
    c = centroid(PANEL)
    ang = math.degrees(math.atan2(SAT[1] - c[1], SAT[0] - c[0]))   # PIL: clockwise
    half = 32
    radii = (0.30, 0.43) if small else (0.27, 0.38, 0.49)
    width = (0.075 if small else 0.05) * n
    for i, r in enumerate(radii):
        rr = r * n
        alpha = 255 if small else (255, 220, 175)[i]
        box = [c[0] * n - rr, c[1] * n - rr, c[0] * n + rr, c[1] * n + rr]
        d.arc(box, ang - half, ang + half, fill=BLUE + (alpha,), width=round(width))
        # round the arc ends
        for a in (ang - half, ang + half):
            ex = c[0] * n + (rr - width / 2) * math.cos(math.radians(a))
            ey = c[1] * n + (rr - width / 2) * math.sin(math.radians(a))
            d.ellipse([ex - width / 2, ey - width / 2, ex + width / 2, ey + width / 2],
                      fill=BLUE + (alpha,))

    # panel thickness: the face shifted down, drawn first in a darker gray
    depth = (0.035 if small else 0.03)
    d.polygon([px((x, y + depth)) for x, y in PANEL], fill=EDGE + (255,))
    # panel face with a gradient (top-left light to bottom-right darker)
    face = Image.new("RGBA", (n, n))
    fd = ImageDraw.Draw(face)
    for y in range(n):
        fd.line([(0, y), (n, y)], fill=lerp(FACE_HI, FACE_LO, y / (n - 1)) + (255,))
    fmask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(fmask).polygon([px(p) for p in PANEL], fill=255)
    img.paste(face, (0, 0), fmask)
    d = ImageDraw.Draw(img)
    if size >= 48:                       # phased-array tiles: a 3 x 3 grid
        tl, tr, br, bl = PANEL
        gw = max(SS, round(0.008 * n))
        for k in (1 / 3, 2 / 3):
            a = (tl[0] + (tr[0] - tl[0]) * k, tl[1] + (tr[1] - tl[1]) * k)
            b = (bl[0] + (br[0] - bl[0]) * k, bl[1] + (br[1] - bl[1]) * k)
            d.line([px(a), px(b)], fill=GRID + (255,), width=gw)
            a = (tl[0] + (bl[0] - tl[0]) * k, tl[1] + (bl[1] - tl[1]) * k)
            b = (tr[0] + (br[0] - tr[0]) * k, tr[1] + (br[1] - tr[1]) * k)
            d.line([px(a), px(b)], fill=GRID + (255,), width=gw)

    # satellite: a body with two solar wings across the line to the dish;
    # at the small sizes just a dot
    sx, sy = px(SAT)
    if small:
        r = 0.075 * n
        d.ellipse([sx - r, sy - r, sx + r, sy + r], fill=WHITE + (255,))
    else:
        ux, uy = (SAT[0] - c[0]), (SAT[1] - c[1])
        L = math.hypot(ux, uy)
        ux, uy = ux / L, uy / L                      # along the link
        vx, vy = -uy, ux                             # across it: the wing axis

        def quad(cx, cy, half_v, half_u):
            return [(cx + vx * sv * half_v + ux * su * half_u,
                     cy + vy * sv * half_v + uy * su * half_u)
                    for sv, su in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
        body = 0.038 * n
        wing_len, wing_w, gap = 0.085 * n, 0.038 * n, 0.013 * n
        for s in (-1, 1):
            off = body + gap + wing_len / 2
            d.polygon(quad(sx + vx * s * off, sy + vy * s * off, wing_len / 2, wing_w),
                      fill=BLUE + (255,))
        d.polygon(quad(sx, sy, body, body), fill=WHITE + (255,))

    return img.resize((size, size), Image.LANCZOS)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--preview", help="also write a sheet of every size to this PNG")
    args = ap.parse_args()
    images = {s: draw(s) for s in SIZES}
    big = images[256]
    big.save(HERE / "starlink_monitor.png")
    big.save(HERE / "starlink_monitor.ico", sizes=[(s, s) for s in SIZES],
             append_images=[images[s] for s in SIZES if s != 256])
    print("wrote", HERE / "starlink_monitor.ico", "and", HERE / "starlink_monitor.png")
    if args.preview:
        # each size at 1:1, then the small ones enlarged 4x (nearest) to judge pixels
        w = sum(SIZES) + 10 * len(SIZES) + 10
        h = 256 + 20 + 4 * 48 + 20
        sheet = Image.new("RGBA", (w, h), (246, 248, 250, 255))
        x = 10
        for s in SIZES:
            sheet.alpha_composite(images[s], (x, 10 + 256 - s))
            x += s + 10
        x = 10
        for s in (16, 20, 24, 32, 48):
            z = images[s].resize((s * 4, s * 4), Image.NEAREST)
            sheet.alpha_composite(z, (x, 286))
            x += s * 4 + 10
        sheet.save(args.preview)
        print("preview", args.preview)


if __name__ == "__main__":
    main()
