"""Screenshots between a client and the gateway: each one crosses the network once, and only the part that changed.

A chat body is a 4-byte length, a JSON header {"chat": request, "frames": [...]} and the picture bytes. The request
names its pictures as localdive-image:<key>. A frame is a full picture, or the changed rectangles over an older one.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import struct

import numpy as np
from PIL import Image

CONTENT_TYPE = "application/x-localdive-chat"
TILE = 32
MAX_PARTS = 12
MAX_SIDE = 8192


class WireError(ValueError):
    pass


def frame_key(frame: Image.Image) -> str:
    return hashlib.sha256(repr(frame.size).encode() + frame.convert("RGB").tobytes()).hexdigest()


def jpeg_url(frame: Image.Image, quality: int) -> str:
    buffer = io.BytesIO()
    frame.convert("RGB").save(buffer, "JPEG", quality=quality, subsampling=0)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _avif(frame: Image.Image) -> bytes:
    buffer = io.BytesIO()
    frame.save(buffer, "AVIF", quality=80, speed=9, subsampling="4:4:4")
    return buffer.getvalue()


def changed_parts(old: Image.Image, new: Image.Image) -> list[tuple[int, int, int, int]] | None:
    """Rectangles (left, top, right, bottom) that cover every differing pixel; None when a full picture is better."""
    if old.size != new.size:
        return None
    w, h = new.size
    diff = (np.asarray(old.convert("RGB")) != np.asarray(new.convert("RGB"))).any(2)
    rows, cols = -(-h // TILE), -(-w // TILE)
    padded = np.zeros((rows * TILE, cols * TILE), dtype=bool)
    padded[:h, :w] = diff
    tiles = padded.reshape(rows, TILE, cols, TILE).any((1, 3))
    boxes: list[list[int]] = []
    for y in range(rows):
        xs = np.flatnonzero(tiles[y])
        if not len(xs):
            continue
        for run in np.split(xs, np.flatnonzero(np.diff(xs) > 4) + 1):  # far apart things stay separate
            left, right = int(run[0]), int(run[-1]) + 1
            above = next((b for b in boxes if b[3] == y and b[0] < right + 2 and left < b[2] + 2), None)
            if above is not None:
                above[0], above[2], above[3] = min(above[0], left), max(above[2], right), y + 1
            else:
                boxes.append([left, y, right, y + 1])
    area = sum((r - l) * (b - t) for l, t, r, b in boxes)
    if len(boxes) > MAX_PARTS or area > 0.7 * rows * cols:
        return None
    return [(l * TILE, t * TILE, min(w, r * TILE), min(h, b * TILE)) for l, t, r, b in boxes]


def pack_frame(key: str, frame: Image.Image, base: tuple[str, Image.Image] | None) -> tuple[dict, list[bytes]]:
    frame = frame.convert("RGB")
    parts = changed_parts(base[1], frame) if base is not None else None
    if parts is None:
        data = _avif(frame)
        return {"key": key, "size": frame.size, "base": None, "parts": [[0, 0, len(data)]]}, [data]
    blobs = [_avif(frame.crop(box)) for box in parts]
    return ({"key": key, "size": frame.size, "base": base[0],
             "parts": [[box[0], box[1], len(blob)] for box, blob in zip(parts, blobs)]}, blobs)


def pack(chat: dict, frames: list[tuple[dict, list[bytes]]]) -> bytes:
    header = json.dumps({"chat": chat, "frames": [head for head, _ in frames]}).encode("utf-8")
    return b"".join([struct.pack(">I", len(header)), header, *(blob for _, blobs in frames for blob in blobs)])


def unpack(body: bytes) -> tuple[dict, list[tuple[dict, list[bytes]]]]:
    try:
        size, = struct.unpack_from(">I", body)
        header, at = json.loads(body[4:4 + size]), 4 + size
        frames = []
        for head in header["frames"]:
            blobs = []
            for _, _, length in head["parts"]:
                if type(length) is not int or length < 0 or at + length > len(body):
                    raise WireError()
                blobs.append(body[at:at + length])
                at += length
            frames.append((head, blobs))
        if at != len(body) or not isinstance(header["chat"], dict):
            raise WireError()
        return header["chat"], frames
    except (struct.error, KeyError, TypeError, ValueError) as exc:
        raise WireError("invalid body") from exc


def build(head: dict, blobs: list[bytes], base: Image.Image | None) -> Image.Image:
    """The full picture, on the gateway."""
    try:
        w, h = head["size"]
        if not (type(w) is type(h) is int and 0 < w <= MAX_SIDE and 0 < h <= MAX_SIDE):
            raise WireError()
        frame = Image.new("RGB", (w, h)) if base is None else base.copy()
        if frame.size != (w, h):
            raise WireError()
        for (x, y, _), blob in zip(head["parts"], blobs):
            with Image.open(io.BytesIO(blob), formats=["AVIF"]) as part:
                if not (type(x) is type(y) is int and 0 <= x and 0 <= y
                        and x + part.width <= w and y + part.height <= h):
                    raise WireError()
                frame.paste(part.convert("RGB"), (x, y))
        return frame
    except (OSError, KeyError, TypeError, ValueError, SyntaxError) as exc:
        raise WireError("invalid frame") from exc
