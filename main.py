#!/usr/bin/env python3
"""Hamster vs. Croissant: a wordless comedy image, drawn from scratch.

Pure Python 3.13 standard library. A tiny software rasterizer renders the
scene at 2x and box-downsamples to a 1024x1024 PNG (/output/entry.png,
plus a best-effort local output.png copy) with its
own PNG encoder. Deterministic: same bytes on every run. No text, no
letters, no captions anywhere in the picture -- the joke is all visual.
"""
import math
import os
import random
import struct
import zlib

W = H = 1024
SS = 2                      # supersampling factor
IW, IH = W * SS, H * SS


def mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t + 0.5) for i in range(3))


class Canvas:
    def __init__(self):
        self.px = bytearray(IW * IH * 3)

    def _blend(self, idx, color, alpha):
        if alpha >= 0.999:
            self.px[idx] = color[0]
            self.px[idx + 1] = color[1]
            self.px[idx + 2] = color[2]
        elif alpha > 0.001:
            ia = 1.0 - alpha
            self.px[idx] = int(self.px[idx] * ia + color[0] * alpha + 0.5)
            self.px[idx + 1] = int(self.px[idx + 1] * ia + color[1] * alpha + 0.5)
            self.px[idx + 2] = int(self.px[idx + 2] * ia + color[2] * alpha + 0.5)

    def fill_rows(self, y0, y1, top, bottom):
        """Vertical gradient band, full width (coords in output space)."""
        for y in range(int(y0 * SS), int(y1 * SS)):
            t = (y / SS - y0) / max(1.0, y1 - y0)
            c = mix(top, bottom, min(1.0, max(0.0, t)))
            row = bytes(c) * IW
            self.px[y * IW * 3:(y + 1) * IW * 3] = row

    def _span(self, y, x0, x1, color, alpha):
        """Fill one horizontal run (internal coords) fast."""
        x0 = max(0, x0)
        x1 = min(IW - 1, x1)
        if x1 < x0 or y < 0 or y >= IH:
            return
        base = (y * IW + x0) * 3
        n = x1 - x0 + 1
        if alpha >= 0.999:
            self.px[base:base + n * 3] = bytes(color) * n
        elif alpha > 0.001:
            ia = 1.0 - alpha
            r, g, b = color[0] * alpha, color[1] * alpha, color[2] * alpha
            px = self.px
            for i in range(base, base + n * 3, 3):
                px[i] = int(px[i] * ia + r + 0.5)
                px[i + 1] = int(px[i + 1] * ia + g + 0.5)
                px[i + 2] = int(px[i + 2] * ia + b + 0.5)

    def ellipse(self, cx, cy, rx, ry, color, alpha=1.0, ang=0.0):
        # Row-span fill: solve the rotated-ellipse quadratic per scanline.
        cx, cy, rx, ry = cx * SS, cy * SS, rx * SS, ry * SS
        ca, sa = math.cos(ang), math.sin(ang)
        exty = math.sqrt((rx * sa) ** 2 + (ry * ca) ** 2) + 1
        y0, y1 = max(0, int(cy - exty)), min(IH - 1, int(cy + exty))
        a = (ca / rx) ** 2 + (sa / ry) ** 2
        for y in range(y0, y1 + 1):
            dy = y - cy
            b = 2.0 * dy * (ca * sa / rx ** 2 - sa * ca / ry ** 2)
            c = (dy * sa / rx) ** 2 + (dy * ca / ry) ** 2 - 1.0
            disc = b * b - 4.0 * a * c
            if disc < 0:
                continue
            root = math.sqrt(disc)
            xa = cx + (-b - root) / (2.0 * a)
            xb = cx + (-b + root) / (2.0 * a)
            self._span(y, int(math.ceil(xa)), int(math.floor(xb)), color, alpha)

    def circle(self, cx, cy, r, color, alpha=1.0):
        self.ellipse(cx, cy, r, r, color, alpha)

    def poly(self, pts, color, alpha=1.0):
        # Scanline polygon fill.
        pts = [(x * SS, y * SS) for x, y in pts]
        ys = [p[1] for p in pts]
        y0, y1 = max(0, int(min(ys))), min(IH - 1, int(max(ys)))
        n = len(pts)
        for y in range(y0, y1 + 1):
            nodes = []
            j = n - 1
            for i in range(n):
                xi, yi = pts[i]
                xj, yj = pts[j]
                if (yi > y) != (yj > y):
                    nodes.append(xi + (y - yi) * (xj - xi) / (yj - yi))
                j = i
            nodes.sort()
            for k in range(0, len(nodes) - 1, 2):
                self._span(y, int(math.ceil(nodes[k])),
                           int(math.floor(nodes[k + 1])), color, alpha)

    def rect(self, x0, y0, x1, y1, color, alpha=1.0):
        for y in range(max(0, int(y0 * SS)), min(IH, int(y1 * SS))):
            self._span(y, int(x0 * SS), int(x1 * SS) - 1, color, alpha)

    def rrect(self, x0, y0, x1, y1, r, color, alpha=1.0):
        self.rect(x0 + r, y0, x1 - r, y1, color, alpha)
        self.rect(x0, y0 + r, x1, y1 - r, color, alpha)
        for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r),
                       (x0 + r, y1 - r), (x1 - r, y1 - r)):
            self.circle(cx, cy, r, color, alpha)

    def line(self, x0, y0, x1, y1, width, color, alpha=1.0):
        """Thick round-capped segment (capsule)."""
        x0, y0, x1, y1 = x0 * SS, y0 * SS, x1 * SS, y1 * SS
        r = width * SS / 2.0
        dx, dy = x1 - x0, y1 - y0
        length2 = dx * dx + dy * dy or 1.0
        bx0 = max(0, int(min(x0, x1) - r - 2))
        bx1 = min(IW - 1, int(max(x0, x1) + r + 2))
        by0 = max(0, int(min(y0, y1) - r - 2))
        by1 = min(IH - 1, int(max(y0, y1) + r + 2))
        for y in range(by0, by1 + 1):
            base = y * IW * 3
            for x in range(bx0, bx1 + 1):
                t = ((x - x0) * dx + (y - y0) * dy) / length2
                t = 0.0 if t < 0 else (1.0 if t > 1 else t)
                ex = x - (x0 + t * dx)
                ey = y - (y0 + t * dy)
                if ex * ex + ey * ey <= r * r:
                    self._blend(base + x * 3, color, alpha)

    def arc(self, cx, cy, rx, ry, a0, a1, width, color, alpha=1.0, steps=40):
        prev = None
        for i in range(steps + 1):
            a = a0 + (a1 - a0) * i / steps
            p = (cx + rx * math.cos(a), cy + ry * math.sin(a))
            if prev is not None:
                self.line(prev[0], prev[1], p[0], p[1], width, color, alpha)
            prev = p

    def downsample(self):
        out = bytearray(W * H * 3)
        src = self.px
        stride = IW * 3
        for y in range(H):
            r0 = (2 * y) * stride
            r1 = r0 + stride
            o = y * W * 3
            for x in range(W):
                i = x * 6
                j = o + x * 3
                out[j] = (src[r0 + i] + src[r0 + i + 3] + src[r1 + i] + src[r1 + i + 3] + 2) >> 2
                out[j + 1] = (src[r0 + i + 1] + src[r0 + i + 4] + src[r1 + i + 1] + src[r1 + i + 4] + 2) >> 2
                out[j + 2] = (src[r0 + i + 2] + src[r0 + i + 5] + src[r1 + i + 2] + src[r1 + i + 5] + 2) >> 2
        return bytes(out)


def png_bytes(rgb):
    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + rgb[y * W * 3:(y + 1) * W * 3] for y in range(H))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def write_png(path, rgb):
    png = png_bytes(rgb)
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


# ---------------------------------------------------------------- palette
CREAM = (250, 231, 199)
WALL_LO = (238, 205, 164)
TILE = (243, 219, 184)
TILE_LINE = (222, 190, 150)
WOOD = (176, 118, 72)
WOOD_D = (140, 88, 50)
WOOD_L = (205, 150, 98)
CABINET = (122, 148, 128)
CABINET_D = (96, 120, 102)
INK = (74, 44, 28)
GOLD = (222, 154, 62)
GOLD_L = (246, 193, 96)
GOLD_XL = (253, 222, 150)
GOLD_D = (176, 102, 36)
CRUST = (146, 76, 26)
FUR = (232, 168, 96)
FUR_D = (198, 128, 66)
FUR_L = (250, 226, 188)
PINK = (244, 164, 158)
RED = (204, 66, 58)
RED_D = (164, 44, 40)
TEAL = (84, 148, 150)
WHITE = (255, 252, 244)


def kitchen(cv, rng):
    cv.fill_rows(0, 742, CREAM, WALL_LO)
    # backsplash tiles
    for ty in range(430, 742, 62):
        cv.line(0, ty, 1024, ty, 3, TILE_LINE, 0.55)
        off = 60 if (ty // 62) % 2 else 0
        for tx in range(off, 1024, 124):
            cv.line(tx, ty, tx, ty + 62, 3, TILE_LINE, 0.45)
    # window, upper right, morning sun
    cv.rrect(688, 64, 972, 408, 18, (255, 248, 230))
    cv.rrect(706, 82, 954, 390, 12, (174, 216, 232))
    cv.rrect(706, 82, 954, 240, 12, (196, 230, 240))
    cv.circle(878, 152, 44, (255, 224, 130))
    cv.circle(878, 152, 58, (255, 224, 130), 0.35)
    for cx, cy, s in ((770, 150, 1.0), (760, 300, 0.8), (900, 300, 0.7)):
        cv.ellipse(cx, cy, 52 * s, 20 * s, WHITE, 0.9)
        cv.ellipse(cx - 34 * s, cy + 6 * s, 34 * s, 15 * s, WHITE, 0.9)
        cv.ellipse(cx + 36 * s, cy + 6 * s, 36 * s, 16 * s, WHITE, 0.9)
    cv.rect(706, 344, 954, 390, (168, 208, 152))         # meadow outside
    cv.ellipse(775, 356, 62, 24, (150, 196, 140))        # hill, kept in the pane
    cv.ellipse(898, 362, 50, 18, (136, 186, 128))
    cv.rect(688, 390, 972, 408, (255, 248, 230))         # sill over any spill
    cv.rect(688, 82, 706, 390, (255, 248, 230))
    cv.rect(954, 82, 972, 390, (255, 248, 230))
    cv.rect(824, 82, 836, 390, (255, 248, 230))
    cv.rect(706, 228, 954, 240, (255, 248, 230))
    # curtains
    for side, x in ((0, 688), (1, 972)):
        for i in range(5):
            cx = x + (16 + i * 13) * (1 if side == 0 else -1)
            cv.ellipse(cx, 210, 15, 158, RED if i % 2 else RED_D, 0.92)
        cv.circle(x + (30 if side == 0 else -30), 366, 10, (240, 190, 90))
    cv.line(672, 56, 988, 56, 9, WOOD_D)
    cv.circle(668, 56, 11, WOOD_D)
    cv.circle(992, 56, 11, WOOD_D)
    # sunbeam onto the counter
    cv.poly([(720, 390), (950, 390), (1024, 800), (560, 800)], (255, 226, 150), 0.16)
    # shelf with plain jars, upper left (no labels, no letters)
    cv.rect(58, 252, 452, 270, WOOD)
    cv.rect(58, 270, 452, 278, WOOD_D)
    for x, y in ((92, 278), (404, 278)):
        cv.poly([(x, y), (x + 16, y), (x, y + 34)], WOOD_D)
    jars = [(118, 168, 62, 84, (238, 214, 170), RED),
            (206, 188, 50, 64, (214, 232, 222), TEAL),
            (282, 150, 70, 102, (246, 226, 190), (240, 190, 90)),
            (378, 196, 46, 56, (232, 206, 190), RED_D)]
    for x, y, w, h, body, lid in jars:
        cv.rrect(x, y, x + w, y + h, 12, body)
        cv.rrect(x - 3, y - 14, x + w + 3, y + 4, 7, lid)
        cv.ellipse(x + w * 0.32, y + h * 0.4, w * 0.13, h * 0.3, WHITE, 0.45)
    # little potted herb on the shelf
    cv.poly([(448, 252), (492, 252), (484, 208), (456, 208)], (196, 104, 66))
    for dx, dy, r in ((-14, -34, 17), (2, -50, 20), (18, -32, 16), (0, -22, 15)):
        cv.circle(470 + dx, 208 + dy, r, (104, 164, 96))
    # hanging utensils (silhouettes only)
    cv.line(96, 352, 452, 352, 7, WOOD_D)
    for x in (150, 250, 350):
        cv.line(x, 352, x, 376, 5, INK)
    cv.ellipse(150, 416, 30, 40, (196, 200, 204))        # ladle bowl
    cv.ellipse(150, 410, 21, 30, (168, 174, 180))
    for i in range(4):                                    # spatula slots
        cv.rrect(226 + i * 16, 378, 236 + i * 16, 452, 5, (196, 200, 204))
    cv.rrect(220, 372, 286, 386, 6, (196, 200, 204))
    cv.arc(350, 416, 34, 42, -0.4, math.pi + 0.4, 6, (168, 174, 180))  # whisk loops
    cv.arc(350, 416, 20, 42, -0.4, math.pi + 0.4, 5, (196, 200, 204))
    # counter: wooden top, then cabinet front
    cv.fill_rows(742, 884, WOOD_L, WOOD)
    for i, y in enumerate(range(770, 884, 30)):
        cv.line(0, y, 1024, y + 6, 3, WOOD_D, 0.35)
    for _ in range(46):                                   # wood grain flecks
        x, y = rng.uniform(10, 1010), rng.uniform(752, 874)
        cv.line(x, y, x + rng.uniform(24, 70), y + rng.uniform(-2, 2), 2.5, WOOD_D, 0.22)
    cv.rect(0, 884, 1024, 898, WOOD_D)
    cv.fill_rows(898, 1024, CABINET, CABINET_D)
    for x in (70, 392, 714):
        cv.rrect(x, 922, x + 240, 1006, 10, CABINET_D, 0.55)
        cv.rrect(x + 12, 934, x + 228, 994, 8, CABINET, 0.8)
        cv.circle(x + 120, 964, 9, (240, 200, 120))


def shadow(cv, cx, cy, rx, ry, alpha=0.28):
    cv.ellipse(cx, cy, rx, ry, (90, 52, 26), alpha)


def croissant(cv, rng):
    """The enormous croissant: fat centre, tapering crescent horns."""
    shadow(cv, 712, 806, 268, 40, 0.30)
    # a plate it is being dragged off, tilted, at the right
    cv.ellipse(856, 796, 168, 34, (232, 238, 240))
    cv.ellipse(856, 790, 168, 34, WHITE)
    cv.ellipse(856, 790, 124, 23, (222, 232, 236))
    # segments along a shallow crescent arc, centre fat, horns thin
    segs = []
    for i in range(9):
        t = (i - 4) / 4.0                       # -1 .. 1
        cx = 712 + t * 238
        cy = 618 + (abs(t) ** 1.6) * 108 - (14 if abs(t) < 0.3 else 0)
        fat = 1.0 - 0.62 * abs(t) ** 1.35
        rx, ry = 96 * fat + 16, 118 * fat + 12
        ang = t * 0.72
        segs.append((cx, cy, rx, ry, ang, t))
    # draw horns first, fat centre last so layers overlap like real pastry
    for cx, cy, rx, ry, ang, t in sorted(segs, key=lambda s: -abs(s[5])):
        cv.ellipse(cx, cy + 7, rx + 5, ry + 5, CRUST)                 # baked rim
        cv.ellipse(cx, cy, rx, ry, GOLD_D)
        cv.ellipse(cx, cy - ry * 0.10, rx * 0.94, ry * 0.9, GOLD)
        cv.ellipse(cx - rx * 0.16, cy - ry * 0.34, rx * 0.62, ry * 0.52, GOLD_L)
        cv.ellipse(cx - rx * 0.24, cy - ry * 0.46, rx * 0.36, ry * 0.28, GOLD_XL, 0.95)
        # flaky layer arcs across the segment
        for k in (-0.45, 0.0, 0.45):
            cv.arc(cx + k * rx * 0.8, cy, rx * 0.30, ry * 0.86,
                   -1.25, 1.25, 5, CRUST, 0.35, steps=22)
        # toasted speckles
        for _ in range(7):
            a = rng.uniform(0, math.tau)
            rr = rng.uniform(0.15, 0.8)
            cv.ellipse(cx + math.cos(a) * rx * rr, cy + math.sin(a) * ry * rr,
                       rng.uniform(3, 7), rng.uniform(2, 4), CRUST, 0.4,
                       ang=rng.uniform(0, 3))
    # glossy butter sheen sweeping the top
    cv.arc(700, 640, 215, 128, math.pi * 1.16, math.pi * 1.68, 13, GOLD_XL, 0.35, steps=36)
    cv.arc(700, 646, 215, 128, math.pi * 1.24, math.pi * 1.5, 6, WHITE, 0.35, steps=28)
    # loose flakes clinging to the crust
    for _ in range(26):
        t = rng.uniform(-1, 1)
        cx = 712 + t * 238 + rng.uniform(-30, 30)
        cy = 618 + (abs(t) ** 1.6) * 108 + rng.uniform(-70, 40)
        cv.ellipse(cx, cy, rng.uniform(6, 13), rng.uniform(3, 6), GOLD_L, 0.9,
                   ang=rng.uniform(0, 3))


def hamster(cv):
    """Tiny, leaning back at 40 degrees, hauling with everything it has."""
    shadow(cv, 300, 818, 138, 26, 0.30)
    # dust puffs kicked up at the braced feet
    for cx, cy, r in ((176, 806, 20), (140, 792, 13), (404, 810, 15), (436, 798, 10)):
        cv.circle(cx, cy, r, (246, 228, 198), 0.5)
        cv.circle(cx - r * 0.4, cy - r * 0.4, r * 0.55, WHITE, 0.4)
    # tail puff
    cv.circle(194, 758, 25, FUR_L)
    cv.circle(186, 748, 13, WHITE)
    # legs: one braced forward, one dug in behind
    cv.line(318, 742, 398, 796, 40, FUR_D)               # front leg
    cv.ellipse(412, 802, 38, 16, FUR_D)                  # front foot, flat
    for dx in (-18, 0, 18):
        cv.line(430 + dx * 0.4, 792, 446 + dx * 0.4, 792, 5, INK, 0.5)
    cv.line(262, 752, 214, 800, 40, FUR_D)               # back leg
    cv.ellipse(202, 806, 36, 15, FUR_D)
    # body, tilted back against the load
    cv.ellipse(296, 672, 92, 112, FUR_D, ang=-0.42)
    cv.ellipse(290, 664, 88, 108, FUR, ang=-0.42)
    cv.ellipse(316, 700, 56, 76, FUR_L, ang=-0.42)       # belly
    cv.ellipse(258, 600, 52, 66, FUR_L, 0.55, ang=-0.42) # chest light
    # arms stretched forward, gripping the rope
    cv.line(338, 640, 428, 612, 34, FUR_D)
    cv.line(330, 686, 424, 646, 34, FUR)
    cv.circle(434, 610, 21, FUR_L)                       # paws clamped on rope
    cv.circle(430, 648, 21, FUR_L)
    for px, py in ((434, 610), (430, 648)):
        for k in (-1, 0, 1):
            cv.line(px + 8, py + k * 9 - 4, px + 20, py + k * 9, 4, INK, 0.55)
    # head, thrown back, cheeks puffed with effort
    cv.circle(196, 512, 34, FUR_D)                       # far ear
    cv.circle(196, 512, 18, PINK)
    cv.circle(268, 500, 36, FUR_D)                       # near ear
    cv.circle(268, 500, 20, PINK)
    cv.ellipse(240, 578, 86, 80, FUR_D)
    cv.ellipse(236, 572, 84, 78, FUR)
    cv.ellipse(286, 618, 52, 42, FUR_L)                  # stuffed cheek / muzzle
    cv.ellipse(196, 624, 40, 34, FUR_L, 0.8)
    cv.circle(196, 612, 17, PINK, 0.65)                  # blush of effort
    cv.ellipse(330, 598, 15, 11, PINK)                   # nose
    cv.circle(326, 594, 5, WHITE, 0.8)
    # squeezed-shut eye and a determined brow
    cv.arc(272, 566, 19, 13, 0.15 * math.pi, 0.95 * math.pi, 7, INK, steps=18)
    cv.line(246, 536, 296, 552, 9, INK)
    # gritted teeth
    cv.rrect(296, 630, 330, 654, 6, WHITE)
    cv.line(296, 642, 330, 642, 4, INK, 0.7)
    cv.line(307, 631, 307, 653, 3.5, INK, 0.6)
    cv.line(319, 631, 319, 653, 3.5, INK, 0.6)
    cv.arc(312, 628, 22, 12, 0.1 * math.pi, 0.9 * math.pi, 5, INK, steps=16)
    # whiskers, swept back by the strain
    for dy, bend in ((-14, -26), (0, -14), (14, -2)):
        cv.line(322, 606 + dy, 392, 592 + dy + bend, 3.5, INK, 0.55)
        cv.line(318, 612 + dy, 250, 640 + dy, 3, INK, 0.35)
    # red sweatband with tails flying behind (pure determination)
    cv.arc(238, 566, 84, 76, math.pi * 1.02, math.pi * 1.98, 26, RED, steps=36)
    cv.arc(238, 566, 84, 76, math.pi * 1.05, math.pi * 1.6, 9, RED_D, steps=20)
    cv.circle(160, 540, 15, RED_D)
    cv.poly([(152, 548), (84, 512), (96, 556), (150, 566)], RED)
    cv.poly([(154, 562), (92, 576), (118, 606), (158, 580)], RED_D)
    # sweat drops flying off
    for cx, cy, s in ((112, 516, 0.95), (380, 546, 0.8), (394, 490, 0.65), (128, 584, 0.7)):
        cv.poly([(cx, cy - 20 * s), (cx - 11 * s, cy + 8 * s), (cx + 11 * s, cy + 8 * s)],
                (140, 200, 235))
        cv.circle(cx, cy + 8 * s, 11 * s, (140, 200, 235))
        cv.circle(cx - 4 * s, cy + 4 * s, 4 * s, WHITE, 0.85)


def rope_and_props(cv, rng):
    # the rope: two taut strands from paws to a loop round the croissant horn
    for y0, y1 in ((610, 694), (648, 730)):
        cv.line(438, y0, 478, y1, 11, (168, 128, 82))
        # twisted-rope ticks
        for i in range(1, 5):
            t = i / 5.0
            x = 438 + (478 - 438) * t
            y = y0 + (y1 - y0) * t
            cv.line(x - 4, y - 6, x + 4, y + 6, 3.5, (120, 86, 48), 0.8)
    # loop cinched around the narrow horn tip (tip centre ~474,726)
    cv.ellipse(482, 722, 44, 40, (168, 128, 82), ang=0.35)
    cv.ellipse(482, 722, 33, 29, GOLD_D, ang=0.35)
    cv.ellipse(478, 716, 29, 25, GOLD, ang=0.35)
    cv.ellipse(470, 706, 17, 13, GOLD_L, ang=0.35)
    for a in (0.4, 1.2, 2.1, 3.0, 3.9, 4.8, 5.6):               # rope twist on the loop
        x = 482 + 39 * math.cos(a)
        y = 722 + 35 * math.sin(a)
        cv.line(x - 4, y - 4, x + 4, y + 4, 3.5, (120, 86, 48), 0.8)
    cv.circle(446, 700, 10, (140, 102, 60))                     # knot
    # scrape marks where the croissant is sliding
    for dy in (0, 14, 28):
        cv.line(560, 800 + dy, 880, 792 + dy, 4, WOOD_D, 0.4)
    # crumb trail bouncing behind the croissant
    for i in range(34):
        t = i / 33.0
        x = 560 + t * 440 + rng.uniform(-14, 14)
        y = 806 - abs(math.sin(t * 9.0)) * 46 * (1 - t * 0.5) + rng.uniform(-6, 10)
        r = rng.uniform(3, 9) * (1.1 - t * 0.5)
        cv.ellipse(x, y, r, r * 0.7, GOLD_D if i % 3 else GOLD_L, 0.95,
                   ang=rng.uniform(0, 3))
    for i in range(16):                                          # crumbs near the hamster too
        x = rng.uniform(360, 540)
        y = rng.uniform(770, 836)
        cv.ellipse(x, y, rng.uniform(3, 7), rng.uniform(2, 5), GOLD_L, 0.9,
                   ang=rng.uniform(0, 3))
    # a mug knocked on its side, tea puddle spreading (collateral damage)
    shadow(cv, 112, 824, 78, 16, 0.25)
    cv.ellipse(104, 824, 62, 15, (150, 96, 52), 0.55)
    cv.ellipse(88, 818, 40, 10, (170, 112, 62), 0.6)
    cv.ellipse(118, 788, 44, 40, TEAL, ang=0.9)
    cv.ellipse(118, 788, 34, 30, (110, 176, 178), ang=0.9)
    cv.ellipse(140, 766, 20, 15, (122, 78, 42), ang=0.9)         # tea surface
    cv.ellipse(140, 766, 13, 9, (150, 102, 58), ang=0.9)
    cv.arc(78, 756, 24, 20, math.pi * 0.7, math.pi * 1.9, 10, TEAL, steps=20)
    # a whisk dropped in the foreground, still wobbling
    shadow(cv, 590, 870, 118, 14, 0.2)
    cv.line(462, 868, 556, 840, 13, WOOD_D)
    cv.circle(458, 870, 10, WOOD_D)
    cv.line(550, 842, 580, 834, 16, (168, 174, 180))
    for spread in (-26, -9, 9, 26):
        cv.arc(634, 826 + spread * 0.35, 58, 26 + abs(spread) * 0.45,
               -0.45, math.pi * 0.8, 5, (178, 184, 190), steps=24)
    # jam jar wobbling at the counter edge, lid askew
    shadow(cv, 936, 812, 52, 13, 0.25)
    cv.rrect(900, 726, 972, 808, 14, (214, 70, 84))
    cv.rrect(900, 726, 972, 760, 14, (232, 102, 112))
    cv.ellipse(922, 766, 10, 30, WHITE, 0.4)
    cv.ellipse(942, 714, 40, 13, (240, 190, 90), ang=-0.28)
    cv.ellipse(942, 710, 40, 11, (250, 210, 120), ang=-0.28)
    # motion streaks: everything is moving left, heroically slowly
    for x, y, ln in ((452, 520, 66), (470, 566, 88),
                     (120, 668, 52), (96, 712, 66)):
        cv.line(x, y, x + ln, y, 7, WHITE, 0.65)
    # warm vignette: non-overlapping edge bands, strongest at the rim
    for i in range(0, 104, 4):
        a = 0.16 * (1.0 - i / 104.0) ** 2
        cv.rect(0, i, 1024, i + 4, (120, 70, 30), a)
        cv.rect(0, 1020 - i, 1024, 1024 - i, (120, 70, 30), a)
        cv.rect(i, i + 4, i + 4, 1020 - i, (120, 70, 30), a)
        cv.rect(1020 - i, i + 4, 1024 - i, 1020 - i, (120, 70, 30), a)


def main():
    rng = random.Random(20261226)
    cv = Canvas()
    kitchen(cv, rng)
    croissant(cv, rng)
    hamster(cv)
    rope_and_props(cv, rng)
    png = png_bytes(cv.downsample())

    def write_verified(path):
        # Write, then verify the size on disk; rewrite once if a short
        # write left a truncated file. Raises OSError to the caller.
        for _ in range(2):
            with open(path, "wb") as f:
                f.write(png)
            try:
                if os.path.getsize(path) == len(png):
                    return
            except OSError:
                return

    written = []
    # The grader reads /output/entry.png; its cwd may be read-only, so
    # that path is the primary (and only required) destination.
    try:
        os.makedirs("/output", exist_ok=True)
        write_verified("/output/entry.png")
        written.append("/output/entry.png")
    except OSError:
        pass
    # Convenience copy for local runs. Wrapped so a read-only cwd (as in
    # the grader sandbox) can never crash the program.
    try:
        write_verified("output.png")
        written.append("output.png")
    except OSError:
        pass
    print(f"{', '.join(written) or 'no writable destination'} "
          f"{W}x{H} {len(png)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
