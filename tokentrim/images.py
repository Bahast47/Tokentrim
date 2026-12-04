"""Image helpers.

* image_size / image_tokens / make_png: standard library only.
* shrink: optional, needs Pillow (`pip install pillow`).

Token cost follows Anthropic's published formula: images are first scaled to fit
1568 px on the long edge and ~1.15 megapixels, then cost (width * height) / 750 tokens.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import math
import struct
import zlib

try:
    from PIL import Image  # type: ignore
except Exception:  # pragma: no cover - depends on environment
    Image = None

UNKNOWN_IMAGE_TOKENS = 1600  # cost of an image we can't measure (URL images etc.)


def have_pillow() -> bool:
    return Image is not None


def image_size(data: bytes) -> "tuple[int, int] | None":
    """(width, height) of a PNG, JPEG, GIF or WebP image, read from its header."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        kind = data[12:16]
        if kind == b"VP8X":
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
        if kind == b"VP8 ":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if kind == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker == 0xFF or marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 1 if marker == 0xFF else 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            i += 2 + length
    return None


def image_tokens(width: int, height: int) -> int:
    if width <= 0 or height <= 0:
        return UNKNOWN_IMAGE_TOKENS
    scale = min(1.0, 1568 / max(width, height), math.sqrt(1_150_000 / (width * height)))
    return max(1, math.ceil((width * scale) * (height * scale) / 750))


def b64decode(data: str) -> bytes:
    try:
        return base64.b64decode(data, validate=False)
    except (binascii.Error, ValueError):
        return b""


def tokens_for_b64(data: str) -> "tuple[int, tuple[int, int] | None]":
    size = image_size(b64decode(data)) if data else None
    return (image_tokens(*size) if size else UNKNOWN_IMAGE_TOKENS), size


_SHRINK_CACHE: "dict[tuple[str, int], str | None]" = {}


def shrink_b64(data: str, max_px: int) -> "str | None":
    """Downscale a base64 image so its long edge is <= max_px. None if not needed/possible."""
    if Image is None or not data:
        return None
    key = (hashlib.sha1(data.encode("ascii", "ignore")).hexdigest(), max_px)
    if key in _SHRINK_CACHE:  # agents re-send the same screenshots on every step
        return _SHRINK_CACHE[key]
    result = None
    raw = b64decode(data)
    size = image_size(raw)
    if size and max(size) > max_px and raw[:6] not in (b"GIF87a", b"GIF89a"):  # skip animations
        try:
            with Image.open(io.BytesIO(raw)) as im:
                fmt = im.format or "PNG"
                im.load()
                small = im.copy()
            small.thumbnail((max_px, max_px), Image.LANCZOS)
            if fmt == "JPEG" and small.mode not in ("RGB", "L"):
                small = small.convert("RGB")
            out = io.BytesIO()
            small.save(out, format=fmt, **({"quality": 90} if fmt == "JPEG" else {}))
            result = base64.b64encode(out.getvalue()).decode("ascii")
        except Exception:
            result = None
    if len(_SHRINK_CACHE) > 256:
        _SHRINK_CACHE.clear()
    _SHRINK_CACHE[key] = result
    return result


def make_png(width: int, height: int, bands=((235, 240, 245), (40, 90, 200), (250, 250, 250))) -> bytes:
    """A simple striped RGB PNG, created without any dependencies (used for examples and tests)."""
    band_rows = [b"\x00" + bytes(colour) * width for colour in bands]
    raw = b"".join(band_rows[(y * len(bands)) // max(height, 1)] for y in range(height))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def png_b64(width: int, height: int) -> str:
    return base64.b64encode(make_png(width, height)).decode("ascii")
