#!/usr/bin/env python3
"""Generate the Desktop idle-state watermark mask from docs/images/logo.svg (stdlib only).

    python3 tools/generate_watermark.py          # (re)write src/desktop/styles/watermark.generated.ts
    python3 tools/generate_watermark.py --check  # exit 1 on drift, writing nothing

Decodes the one 1024 px 1-bit palette PNG embedded in the logo, nearest-downsamples it to 256 px and re-encodes a
1-bit PNG whose index 0 (the logo background) is transparent, so CSS `mask-image` paints only the hand-and-orb art
in a theme colour. Anything unexpected in the source fails closed instead of emitting a partial mask.
"""

from __future__ import annotations

import base64
import os
import re
import struct
import sys
import tempfile
import zlib
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_REL = "docs/images/logo.svg"
OUTPUT_REL = "src/desktop/styles/watermark.generated.ts"
GENERATOR_REL = "tools/generate_watermark.py"
SOURCE_PX, OUT_PX = 1024, 256
PNG_SIG = b"\x89PNG\r\n\x1a\n"
DATA_URI_RE = re.compile(rb"data:image/png;base64,([A-Za-z0-9+/=]+)")


def _chunks(png: bytes) -> list[tuple[bytes, bytes]]:
    if not png.startswith(PNG_SIG):
        raise ValueError("not a PNG")
    out, pos = [], len(PNG_SIG)
    while pos < len(png):
        if pos + 8 > len(png):
            raise ValueError("truncated PNG chunk header")
        (length,), kind = struct.unpack(">I", png[pos:pos + 4]), png[pos + 4:pos + 8]
        body = png[pos + 8:pos + 8 + length]
        crc = png[pos + 8 + length:pos + 12 + length]
        if len(body) != length or len(crc) != 4 or struct.unpack(">I", crc)[0] != zlib.crc32(kind + body):
            raise ValueError(f"corrupt {kind!r} chunk")
        out.append((kind, body))
        pos += 12 + length
        if kind == b"IEND":
            return out
    raise ValueError("PNG has no IEND")


def _is_source(png: bytes) -> bool:
    """True for a 1024x1024, 1-bit, palette, non-interlaced PNG (the dithered logo art)."""
    try:
        kind, ihdr = _chunks(png)[0]
    except ValueError:
        return False
    return kind == b"IHDR" and ihdr == struct.pack(">IIBBBBB", SOURCE_PX, SOURCE_PX, 1, 3, 0, 0, 0)


def decode_rows(png: bytes) -> list[bytes]:
    """Unfiltered 1-bit rows (``SOURCE_PX // 8`` bytes each) of the source PNG."""
    chunks = _chunks(png)
    plte = [body for kind, body in chunks if kind == b"PLTE"]
    if len(plte) != 1 or len(plte[0]) != 6:
        raise ValueError("source PNG must carry exactly one two-colour palette")
    raw = zlib.decompress(b"".join(body for kind, body in chunks if kind == b"IDAT"))
    stride = SOURCE_PX // 8
    if len(raw) != SOURCE_PX * (stride + 1):
        raise ValueError("source PNG image data has the wrong size")
    rows: list[bytes] = []
    prev = bytes(stride)
    for y in range(SOURCE_PX):
        ftype, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):  # bpp rounds up to 1 byte for 1-bit images
            a, b, c = (line[i - 1] if i else 0), prev[i], (prev[i - 1] if i else 0)
            if ftype == 0:
                pred = 0
            elif ftype == 1:
                pred = a
            elif ftype == 2:
                pred = b
            elif ftype == 3:
                pred = (a + b) // 2
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if pa <= pb and pa <= pc else b if pb <= pc else c
            else:
                raise ValueError(f"unknown PNG filter type {ftype}")
            line[i] = (line[i] + pred) & 0xFF
        rows.append(bytes(line))
        prev = rows[-1]
    return rows


def downsample(rows: Sequence[bytes]) -> list[bytes]:
    """Nearest-neighbour 1024 -> 256: each output pixel takes the source pixel at its cell centre."""
    step = SOURCE_PX // OUT_PX
    out: list[bytes] = []
    for y in range(OUT_PX):
        src = rows[y * step + step // 2]
        packed = bytearray(OUT_PX // 8)
        for x in range(OUT_PX):
            sx = x * step + step // 2
            if (src[sx >> 3] >> (7 - (sx & 7))) & 1:
                packed[x >> 3] |= 0x80 >> (x & 7)
        out.append(bytes(packed))
    return out


def encode_mask(rows: Sequence[bytes]) -> bytes:
    """1-bit palette PNG: index 0 transparent black, index 1 opaque white (only alpha matters to a mask)."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    idat = zlib.compress(b"".join(b"\x00" + row for row in rows), 9)
    return (PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", OUT_PX, OUT_PX, 1, 3, 0, 0, 0))
            + chunk(b"PLTE", b"\x00\x00\x00\xff\xff\xff") + chunk(b"tRNS", b"\x00")
            + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


def render(root: Path) -> str:
    """The TypeScript module text for ``root``'s logo; raises ValueError/OSError when the source is unusable."""
    svg = (root / SOURCE_REL).read_bytes()
    # The same image sits under both `xlink:href` and `href`; distinct art would make the mask ambiguous.
    sources = {png for png in (base64.b64decode(m.group(1)) for m in DATA_URI_RE.finditer(svg)) if _is_source(png)}
    if len(sources) != 1:
        raise ValueError(f"{SOURCE_REL} must embed exactly one {SOURCE_PX}px 1-bit palette PNG, found {len(sources)}")
    uri = "data:image/png;base64," + base64.b64encode(encode_mask(downsample(decode_rows(sources.pop())))).decode()
    return (f"// GENERATED by {GENERATOR_REL} from {SOURCE_REL}: do not edit.\n"
            f"/** {OUT_PX}px alpha mask of the Factonio hand-and-orb art for CSS `mask-image`. */\n"
            f"export const WATERMARK_MASK = '{uri}'\n")


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def staleness(root: Path) -> str | None:
    """Why the generated mask is out of date, or ``None`` when it matches a fresh render."""
    try:
        expected = render(root).encode("utf-8")
    except (OSError, ValueError, zlib.error) as exc:
        return f"cannot generate from {SOURCE_REL}: {exc}"
    try:
        current = (root / OUTPUT_REL).read_bytes()
    except OSError:
        current = None
    return None if current == expected else f"out of date with {SOURCE_REL}"


def main(argv: Sequence[str], root: Path = REPO_ROOT) -> int:
    if list(argv) not in ([], ["--check"]):
        print(f"usage: python3 {GENERATOR_REL} [--check]", file=sys.stderr)
        return 2
    if argv:
        reason = staleness(root)
        if reason:
            print(f"{OUTPUT_REL} is {reason}; run python3 {GENERATOR_REL}", file=sys.stderr)
            return 1
        print(f"OK: {OUTPUT_REL} is up to date")
        return 0
    try:
        text = render(root)
    except (OSError, ValueError, zlib.error) as exc:
        print(f"error: cannot generate {OUTPUT_REL}: {exc}; nothing was written", file=sys.stderr)
        return 2
    _write_atomic(root / OUTPUT_REL, text.encode("utf-8"))
    print(f"wrote {OUTPUT_REL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
