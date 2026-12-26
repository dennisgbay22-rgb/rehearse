"""A QR code for a short text, such as the address that a phone opens to be paired (phone.py). Bytes, error correction level M."""
from __future__ import annotations

CODEWORDS = (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26)  # for error correction, in each block, by version
BLOCKS = (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)


def _room(version):
    """How many codewords a version has, for data and error correction together."""
    n = (16 * version + 128) * version + 64
    if version > 1:
        k = version // 7 + 2
        n -= (25 * k - 10) * k - 55 + (36 if version > 6 else 0)
    return n // 8


def _times(a, b):
    out = 0
    for i in range(7, -1, -1):
        out = (out << 1) ^ ((out >> 7) * 0x11D) ^ ((b >> i & 1) * a)
    return out


def _corrections(data, n):
    divisor, root = [0] * (n - 1) + [1], 1
    for _ in range(n):
        divisor = [_times(c, root) ^ (divisor[i + 1] if i + 1 < n else 0) for i, c in enumerate(divisor)]
        root = _times(root, 2)
    left = [0] * n
    for b in data:
        first = b ^ left[0]
        left = [x ^ _times(d, first) for x, d in zip(left[1:] + [0], divisor)]
    return left


def _codewords(data):
    """The version that fits, and its codewords in the order in which they are drawn."""
    for version in range(1, len(BLOCKS)):
        room, blocks, ecc = _room(version), BLOCKS[version], CODEWORDS[version]
        most, long = room - blocks * ecc, 16 if version > 9 else 8
        if 4 + long + 8 * len(data) <= 8 * most:
            break
    else:
        raise ValueError("too long for a QR code here")
    bits = "0100" + format(len(data), "0%db" % long) + "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, 8 * most - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [0xEC if i % 2 == 0 else 0x11 for i in range(most - len(words))]
    short, at, parts = blocks - room % blocks, 0, []
    for i in range(blocks):
        n = room // blocks - ecc + (i >= short)
        parts.append((words[at:at + n], _corrections(words[at:at + n], ecc)))
        at += n
    out = [d[i] for i in range(room // blocks - ecc + 1) for d, _ in parts if i < len(d)]
    return version, out + [e[i] for i in range(ecc) for _, e in parts]


def _check(value, by, bits):
    left = value
    for _ in range(bits):
        left = (left << 1) ^ ((left >> (bits - 1)) * by)
    return value << bits | left


MASKS = (lambda x, y: (x + y) % 2, lambda x, y: y % 2, lambda x, y: x % 3, lambda x, y: (x + y) % 3, lambda x, y: (x // 3 + y // 2) % 2,
         lambda x, y: x * y % 2 + x * y % 3, lambda x, y: (x * y % 2 + x * y % 3) % 2, lambda x, y: ((x + y) % 2 + x * y % 3) % 2)


def _ugly(rows):
    """How hard a drawing is to read for a camera, as the standard counts it."""
    size, out = len(rows), 0
    for lines in (rows, [list(c) for c in zip(*rows)]):
        for line in lines:
            text = "".join("1" if x else "0" for x in line)
            run = 1
            for a, b in zip(text, text[1:] + "x"):
                if a == b:
                    run += 1
                else:
                    out += run - 2 if run > 4 else 0
                    run = 1
            for i in range(size - 10):
                out += 40 * (text[i:i + 11] in ("10111010000", "00001011101"))
    for y in range(size - 1):
        for x in range(size - 1):
            out += 3 * (rows[y][x] == rows[y][x + 1] == rows[y + 1][x] == rows[y + 1][x + 1])
    dark = sum(map(sum, rows))
    return out + 10 * (abs(dark * 20 - size * size * 10) // (size * size))


def code(text):
    """The rows of the code, each a list of True (dark) and False."""
    version, words = _codewords(text.encode("utf-8"))
    size = version * 4 + 17
    rows, fixed = [[False] * size for _ in range(size)], [[False] * size for _ in range(size)]

    def put(x, y, dark):
        if 0 <= x < size and 0 <= y < size:
            rows[y][x], fixed[y][x] = bool(dark), True

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    if version > 1:
        k = version // 7 + 2
        step = (version * 4 + k * 2 + 1) // (k * 2 - 2) * 2
        at = [6] + [size - 7 - step * i for i in range(k - 1)][::-1]
        for cy in at:
            for cx in at:
                if (cx, cy) not in ((6, 6), (6, size - 7), (size - 7, 6)):
                    for dy in range(-2, 3):
                        for dx in range(-2, 3):
                            put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    if version > 6:
        about = _check(version, 0x1F25, 12)
        for i in range(18):
            put(size - 11 + i % 3, i // 3, about >> i & 1)
            put(i // 3, size - 11 + i % 3, about >> i & 1)

    def mark(mask):  # level M is 00
        about = _check(mask, 0x537, 10) ^ 0x5412
        for i in range(15):
            bit = about >> i & 1
            put(8, i if i < 6 else i + 1 if i < 8 else size - 15 + i, bit)
            put(size - 1 - i if i < 8 else 7 if i == 8 else 14 - i, 8, bit)
        put(8, size - 8, 1)

    mark(0)
    bits = iter("".join(format(w, "08b") for w in words))
    for right in range(size - 1, 0, -2):
        right -= right < 7
        for i in range(size):
            for x in (right, right - 1):
                y = size - 1 - i if (right + 1) & 2 == 0 else i
                if not fixed[y][x]:
                    rows[y][x] = next(bits, "0") == "1"
    plain, best = [r[:] for r in rows], None
    for mask, turn in enumerate(MASKS):
        for y in range(size):
            for x in range(size):
                if not fixed[y][x]:
                    rows[y][x] = plain[y][x] ^ (turn(x, y) == 0)
        mark(mask)
        ugly = _ugly(rows)
        if best is None or ugly < best[0]:
            best = ugly, [r[:] for r in rows]
    return best[1]


def in_a_terminal(rows, margin=2):
    """For a terminal, two rows in each line, dark on light whatever its colours are."""
    wide = len(rows) + 2 * margin
    empty = [False] * wide
    all_ = [empty] * margin + [[False] * margin + r + [False] * margin for r in rows] + [empty] * margin
    all_ += [empty] * (len(all_) % 2)
    return "\n".join("\x1b[30;107m" + "".join({(0, 0): " ", (1, 0): "▀", (0, 1): "▄", (1, 1): "█"}[(int(a), int(b))] for a, b in zip(all_[i], all_[i + 1])) + "\x1b[0m"
                     for i in range(0, len(all_), 2))
