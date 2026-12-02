# -*- coding: utf-8 -*-
"""Minimal QR Code generator (byte mode, versions 1-20, levels L/M/Q/H). Pure Python, no dependencies."""

# version -> {level: (ec_per_block, blocks1, data1, blocks2, data2)}
_T = {
 1: ("L", 7, 1, 19, 0, 0), }
_RAW = """
1  7 1 19 0 0 | 10 1 16 0 0 | 13 1 13 0 0 | 17 1 9 0 0
2  10 1 34 0 0 | 16 1 28 0 0 | 22 1 22 0 0 | 28 1 16 0 0
3  15 1 55 0 0 | 26 1 44 0 0 | 18 2 17 0 0 | 22 2 13 0 0
4  20 1 80 0 0 | 18 2 32 0 0 | 26 2 24 0 0 | 16 4 9 0 0
5  26 1 108 0 0 | 24 2 43 0 0 | 18 2 15 2 16 | 22 2 11 2 12
6  18 2 68 0 0 | 16 4 27 0 0 | 24 4 19 0 0 | 28 4 15 0 0
7  20 2 78 0 0 | 18 4 31 0 0 | 18 2 14 4 15 | 26 4 13 1 14
8  24 2 97 0 0 | 22 2 38 2 39 | 22 4 18 2 19 | 26 4 14 2 15
9  30 2 116 0 0 | 22 3 36 2 37 | 20 4 16 4 17 | 24 4 12 4 13
10 18 2 68 2 69 | 26 4 43 1 44 | 24 6 19 2 20 | 28 6 15 2 16
11 20 4 81 0 0 | 30 1 50 4 51 | 28 4 22 4 23 | 24 3 12 8 13
12 24 2 92 2 93 | 22 6 36 2 37 | 26 4 20 6 21 | 28 7 14 4 15
13 26 4 107 0 0 | 22 8 37 1 38 | 24 8 20 4 21 | 22 12 11 4 12
14 30 3 115 1 116 | 24 4 40 5 41 | 20 11 16 5 17 | 24 11 12 5 13
15 22 5 87 1 88 | 24 5 41 5 42 | 30 5 24 7 25 | 24 11 12 7 13
16 24 5 98 1 99 | 28 7 45 3 46 | 24 15 19 2 20 | 30 3 15 13 16
17 28 1 107 5 108 | 28 10 46 1 47 | 28 1 22 15 23 | 28 2 14 17 15
18 30 5 120 1 121 | 26 9 43 4 44 | 28 17 22 1 23 | 28 2 14 19 15
19 28 3 113 4 114 | 26 3 44 11 45 | 26 17 21 4 22 | 26 9 13 16 14
20 28 3 107 5 108 | 26 3 41 13 42 | 30 15 24 5 25 | 28 15 15 10 16
"""
_LEVELS = "LMQH"
TABLE = {}
for _ln in _RAW.strip().splitlines():
    _v, _rest = _ln.split(None, 1)
    TABLE[int(_v)] = {lv: tuple(int(x) for x in part.split()) for lv, part in zip(_LEVELS, _rest.split("|"))}

_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
          9: [6, 26, 46], 10: [6, 28, 50], 11: [6, 30, 54], 12: [6, 32, 58], 13: [6, 34, 62], 14: [6, 26, 46, 66],
          15: [6, 26, 48, 70], 16: [6, 26, 50, 74], 17: [6, 30, 54, 78], 18: [6, 30, 56, 82], 19: [6, 30, 58, 86],
          20: [6, 34, 62, 90]}
_FMT = {"L": 1, "M": 0, "Q": 3, "H": 2}

# GF(256)
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gmul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_gen(n):
    g = [1]
    for i in range(n):
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= c
            ng[j + 1] ^= _gmul(c, _EXP[i])
        g = ng
    return g


def _rs_rem(data, n):
    gen = _rs_gen(n)
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for i in range(n):
                rem[i] ^= _gmul(gen[i + 1], f)
    return rem


def _capacity(version, level):
    ec, b1, d1, b2, d2 = TABLE[version][level]
    return b1 * d1 + b2 * d2


def _bits_needed(version, n):
    return 4 + (8 if version < 10 else 16) + 8 * n


def _codewords(data, version, level):
    ec, b1, d1, b2, d2 = TABLE[version][level]
    cap = b1 * d1 + b2 * d2
    bits = [0, 1, 0, 0]
    cc = 8 if version < 10 else 16
    bits += [(len(data) >> i) & 1 for i in range(cc - 1, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, cap * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    i = 0
    while len(cw) < cap:
        cw.append(pad[i % 2])
        i += 1
    blocks, pos = [], 0
    for cnt, dl in ((b1, d1), (b2, d2)):
        for _ in range(cnt):
            blocks.append(cw[pos:pos + dl])
            pos += dl
    ecs = [_rs_rem(b, ec) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        for b in blocks:
            if i < len(b):
                out.append(b[i])
    for i in range(ec):
        for e in ecs:
            out.append(e[i])
    return out


def _penalty(m):
    n = len(m)
    p = 0
    for grid in (m, [list(r) for r in zip(*m)]):
        for row in grid:
            run, prev = 1, row[0]
            for c in row[1:]:
                if c == prev:
                    run += 1
                else:
                    if run >= 5:
                        p += 3 + run - 5
                    run, prev = 1, c
            if run >= 5:
                p += 3 + run - 5
            s = "".join("1" if c else "0" for c in row)
            for pat in ("10111010000", "00001011101"):
                i = s.find(pat)
                while i != -1:
                    p += 40
                    i = s.find(pat, i + 1)
    for y in range(n - 1):
        for x in range(n - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                p += 3
    dark = sum(sum(1 for c in r if c) for r in m)
    p += 10 * (abs(dark * 20 - n * n * 10) // (n * n))
    return p


def make(text, level="M"):
    """Return QR matrix (list of rows of bools) for text (str or bytes)."""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    level = level.upper()
    version = next((v for v in range(1, 21) if _bits_needed(v, len(data)) <= 8 * _capacity(v, level)), None)
    if version is None:
        raise ValueError("النص طويل جداً لرمز QR (الحد الأقصى ~%d بايت)" % ((8 * _capacity(20, level) - 20) // 8))
    size = 17 + 4 * version
    mod = [[False] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def setf(x, y, v):
        mod[y][x] = bool(v)
        fn[y][x] = True

    for i in range(size):
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    setf(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    pos = _ALIGN[version]
    n = len(pos)
    for i in range(n):
        for j in range(n):
            if (i == 0 and j == 0) or (i == 0 and j == n - 1) or (i == n - 1 and j == 0):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    setf(pos[i] + dx, pos[j] + dy, max(abs(dx), abs(dy)) != 1)

    def fmt_bits(mask):
        d = _FMT[level] << 3 | mask
        r = d
        for _ in range(10):
            r = (r << 1) ^ ((r >> 9) * 0x537)
        bits = (d << 10 | r) ^ 0x5412
        for i in range(6):
            setf(8, i, (bits >> i) & 1)
        setf(8, 7, (bits >> 6) & 1)
        setf(8, 8, (bits >> 7) & 1)
        setf(7, 8, (bits >> 8) & 1)
        for i in range(9, 15):
            setf(14 - i, 8, (bits >> i) & 1)
        for i in range(8):
            setf(size - 1 - i, 8, (bits >> i) & 1)
        for i in range(8, 15):
            setf(8, size - 15 + i, (bits >> i) & 1)
        setf(8, size - 8, True)

    fmt_bits(0)
    if version >= 7:
        r = version
        for _ in range(12):
            r = (r << 1) ^ ((r >> 11) * 0x1F25)
        bits = version << 12 | r
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            setf(a, b, (bits >> i) & 1)
            setf(b, a, (bits >> i) & 1)

    cw = _codewords(data, version, level)
    i = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x] and i < len(cw) * 8:
                    mod[y][x] = bool((cw[i >> 3] >> (7 - (i & 7))) & 1)
                    i += 1
        right -= 2

    def apply(mask):
        for y in range(size):
            for x in range(size):
                if fn[y][x]:
                    continue
                inv = (
                    (x + y) % 2 == 0, y % 2 == 0, x % 3 == 0, (x + y) % 3 == 0,
                    (x // 3 + y // 2) % 2 == 0, x * y % 2 + x * y % 3 == 0,
                    (x * y % 2 + x * y % 3) % 2 == 0, ((x + y) % 2 + x * y % 3) % 2 == 0)[mask]
                if inv:
                    mod[y][x] = not mod[y][x]

    best, best_p = 0, None
    for mask in range(8):
        apply(mask)
        fmt_bits(mask)
        p = _penalty(mod)
        if best_p is None or p < best_p:
            best, best_p = mask, p
        apply(mask)
    apply(best)
    fmt_bits(best)
    return mod


def to_svg(matrix, margin=2, dark="#000", light="#fff"):
    """SVG string (viewBox in modules, scales to any size)."""
    n = len(matrix)
    d = []
    for y, row in enumerate(matrix):
        x = 0
        while x < n:
            if row[x]:
                s = x
                while x < n and row[x]:
                    x += 1
                d.append("M%d %dh%dv1h-%dz" % (s + margin, y + margin, x - s, x - s))
            else:
                x += 1
    t = n + 2 * margin
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" shape-rendering="crispEdges" '
            'width="100%%" height="100%%"><rect width="%d" height="%d" fill="%s"/><path d="%s" fill="%s"/></svg>') % (
        t, t, t, t, light, "".join(d), dark)
