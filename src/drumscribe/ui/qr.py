"""A small QR code encoder for the room's join link (byte mode, error correction level M, versions 1–10, up to
213 bytes), drawn as SVG. Follows ISO/IEC 18004; written out here so the app needs no extra package and works offline.
"""

from __future__ import annotations

# level M: (ec codewords per block, [(blocks, data codewords per block), ...]) for versions 1..10
_M = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
          9: [6, 26, 46], 10: [6, 28, 50]}

# GF(256), polynomial x^8 + x^4 + x^3 + x^2 + 1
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


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs(data: list[int], n: int) -> list[int]:
    """Reed–Solomon remainder: n error correction codewords for data."""
    gen = [1]
    for i in range(n):  # product of (x - a^i)
        nxt = [0] * (len(gen) + 1)
        for j, c in enumerate(gen):
            nxt[j] ^= c
            nxt[j + 1] ^= _mul(c, _EXP[i])
        gen = nxt
    rem = [0] * n
    for d in data:
        f = d ^ rem[0]
        rem = rem[1:] + [0]
        for j in range(n):
            rem[j] ^= _mul(gen[j + 1], f)
    return rem


def _codewords(data: bytes) -> tuple[int, list[int]]:
    for v in range(1, 11):
        ec, groups = _M[v]
        cap = sum(b * k for b, k in groups)
        count_bits = 8 if v < 10 else 16
        if 4 + count_bits + 8 * len(data) <= cap * 8:
            break
    else:
        raise ValueError("text too long for a QR code here")
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range(count_bits - 1, -1, -1)]
    for byte in data:
        bits += [(byte >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, cap * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < cap:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    blocks, k = [], 0
    for b, size in groups:
        for _ in range(b):
            blocks.append(words[k:k + size])
            k += size
    eccs = [_rs(bl, ec) for bl in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out += [b[i] for b in blocks if i < len(b)]
    for i in range(ec):
        out += [e[i] for e in eccs]
    return v, out


def matrix(text: str) -> list[list[bool]]:
    v, words = _codewords(text.encode("utf-8"))
    n = 17 + 4 * v
    m = [[False] * n for _ in range(n)]
    fn = [[False] * n for _ in range(n)]

    def put(x: int, y: int, dark: bool) -> None:
        m[y][x] = dark
        fn[y][x] = True

    for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):  # finders with their separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < n and 0 <= y < n:
                    d = max(abs(dx), abs(dy))
                    put(x, y, d not in (2, 4))
    for i in range(n):  # timing
        if not fn[6][i]:
            put(i, 6, i % 2 == 0)
        if not fn[i][6]:
            put(6, i, i % 2 == 0)
    al = _ALIGN[v]
    for ay in al:
        for ax in al:
            if (ax == 6 and ay == 6) or (ax == 6 and ay == al[-1]) or (ax == al[-1] and ay == 6):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
    # reserve format and version areas (drawn after the mask is chosen)
    for i in range(9):
        fn[8][i] = fn[i][8] = True
    for i in range(8):
        fn[8][n - 1 - i] = fn[n - 1 - i][8] = True
    if v >= 7:
        for i in range(18):
            a, b = n - 11 + i % 3, i // 3
            fn[b][a] = fn[a][b] = True
    put(8, n - 8, True)  # the dark module
    # data, in two-column zigzag from the bottom right
    bits = [(w >> (7 - j)) & 1 for w in words for j in range(8)]
    i = 0
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(n):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = n - 1 - vert if upward else vert
                if not fn[y][x]:
                    m[y][x] = bool(bits[i]) if i < len(bits) else False
                    i += 1
        right -= 2

    masks = [
        lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
        lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
        lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
        lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
    ]

    def draw_format(g: list[list[bool]], mask: int) -> None:
        d = (0 << 3) | mask  # level M = 00
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits_ = ((d << 10) | rem) ^ 0x5412
        b = lambda k: bool((bits_ >> k) & 1)  # noqa: E731
        for k in range(6):
            g[k][8] = b(k)
        g[7][8], g[8][8], g[8][7] = b(6), b(7), b(8)
        for k in range(9, 15):
            g[8][14 - k] = b(k)
        for k in range(8):
            g[8][n - 1 - k] = b(k)
        for k in range(8, 15):
            g[n - 15 + k][8] = b(k)
        g[n - 8][8] = True
        if v >= 7:
            r = v
            for _ in range(12):
                r = (r << 1) ^ ((r >> 11) * 0x1F25)
            vb = (v << 12) | r
            for k in range(18):
                bit = bool((vb >> k) & 1)
                a, c = n - 11 + k % 3, k // 3
                g[c][a] = bit
                g[a][c] = bit

    def penalty(g: list[list[bool]]) -> int:
        p = 0
        for rows in (g, [list(c) for c in zip(*g)]):
            for row in rows:
                run, prev = 0, None
                for cell in row:
                    if cell == prev:
                        run += 1
                    else:
                        if run >= 5:
                            p += run - 2
                        run, prev = 1, cell
                if run >= 5:
                    p += run - 2
                s = "".join("1" if c else "0" for c in row)
                p += 40 * (s.count("10111010000") + s.count("00001011101"))
        for y in range(n - 1):
            for x in range(n - 1):
                if g[y][x] == g[y][x + 1] == g[y + 1][x] == g[y + 1][x + 1]:
                    p += 3
        dark = sum(map(sum, g))
        p += abs(dark * 20 - n * n * 10) // (n * n) * 10
        return p

    best = None
    for k, f in enumerate(masks):
        g = [[m[y][x] ^ (not fn[y][x] and f(x, y)) for x in range(n)] for y in range(n)]
        draw_format(g, k)
        score = penalty(g)
        if best is None or score < best[0]:
            best = (score, g)
    return best[1]


def svg(text: str, quiet: int = 4) -> str:
    g = matrix(text)
    n = len(g) + 2 * quiet
    path = "".join(f"M{x + quiet},{y + quiet}h1v1h-1z" for y, row in enumerate(g) for x, c in enumerate(row) if c)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{path}" fill="#000"/></svg>')
