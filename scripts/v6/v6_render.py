"""Render front/back and native-resolution corner views from independently fitted source quadrilaterals."""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

import cv2 as cv
import numpy as np
from v6_sources import SIDES, WORK, detect_codes, digest
from v6_verify import run

NAMES = ("front", "back", "tl", "tr", "bl", "br")
STAGING = WORK / "rendered"
MAX_SIDE = 1600


def native(raw, info):
    h, w = raw.shape[:2]
    x0, y0, x1, y1 = info["frame"]
    x0, y0, x1, y1 = round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h)
    turns = info["turns"]
    uw, uh = (y1 - y0, x1 - x0) if turns % 2 else (x1 - x0, y1 - y0)
    quad = np.asarray(info["quad"], np.float32)
    # A narrow margin keeps edge pixels and worn corners in view.
    quad += np.array([[-3, -3], [3, -3], [3, 3], [-3, 3]], np.float32)
    quad *= np.array([uw / 660, uh / 1100], np.float32)
    u, v = quad.T
    x, y = ((u, v), (uh - 1 - v, u), (uw - 1 - u, uh - 1 - v), (v, uw - 1 - u))[turns]
    source = np.column_stack([x + x0, y + y0]).astype(np.float32)
    if np.any(source < 0) or np.any(source[:, 0] >= w) or np.any(source[:, 1] >= h):
        raise ValueError("crop_out_of_frame")
    lengths = np.linalg.norm(source - np.roll(source, 1, axis=0), axis=1)
    width, height = round(float(lengths[1::2].mean())), round(float(lengths[::2].mean()))
    if min(width, height) < 320:
        raise ValueError("too_small")
    if max(abs(lengths[1] - lengths[3]) / width, abs(lengths[0] - lengths[2]) / height) > 0.046:
        raise ValueError("strong_perspective")
    target = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], np.float32)
    # Store source landscape images clockwise so the production loader's CCW
    # rotation yields the upright face with its correctly mapped corner order.
    if turns % 2:
        target = target[:, ::-1].copy()
        target[:, 0] = height - 1 - target[:, 0]
        width, height = height, width
    matrix = cv.getPerspectiveTransform(source, target)
    im = cv.warpPerspective(raw, matrix, (width, height), flags=cv.INTER_LINEAR)
    if "clip_scores" in info:
        from v6_refine import refine

        im, offsets = refine(im, info["clip_scores"])
        top, bottom, left, right = offsets
        info["removed_outside_paper"] = offsets
        width, height = im.shape[1], im.shape[0]
        bounds = np.array(
            [[left, top], [left + width - 1, top], [left + width - 1, top + height - 1], [left, top + height - 1]],
            np.float32,
        )
        if turns % 2:
            bounds = np.roll(bounds, -1, axis=0)
        source = cv.perspectiveTransform(bounds[None], np.linalg.inv(matrix))[0]
        if min(width, height) < 320:
            raise ValueError("too_small_after_clip_check")
    info.update(raw_size=[w, h], source_quad=source.round(2).astype(float).tolist(), native_size=[width, height])
    return im


def corners(im):
    h, w = im.shape[:2]
    side = round(min(h, w) * 0.22)
    for name in NAMES[2:]:
        x = 0 if name[1] == "l" else w - side
        y = 0 if name[0] == "t" else h - side
        yield name, cv.resize(im[y : y + side, x : x + side], (320, 320), interpolation=cv.INTER_LANCZOS4)


def fingerprint(gray):
    if gray.shape[0] < gray.shape[1]:
        gray = cv.rotate(gray, cv.ROTATE_90_COUNTERCLOCKWISE)
    small = cv.resize(gray, (32, 32), interpolation=cv.INTER_AREA)
    dct = cv.dct(small.astype(np.float32))[:8, :8]
    bits = np.packbits(dct > np.median(dct))
    return bits.tobytes().hex(), base64.b64encode(small.tobytes()).decode()


def prepare(r):
    if r["reason"]:
        return r
    images = {}
    for side in SIDES:
        meta = r["scans"][side]
        binary = Path(r["original_image_paths"][side]).read_bytes()
        if binary.startswith(b"\xff\xd8") and b"\xff\xd9" not in binary[-2048:]:
            raise ValueError("truncated_jpeg")
        raw = cv.imdecode(np.frombuffer(binary, np.uint8), cv.IMREAD_COLOR | cv.IMREAD_IGNORE_ORIENTATION)
        if raw is None:
            raise ValueError("raw_decode")
        meta["sha256"] = hashlib.sha256(binary).hexdigest()
        im = native(raw, meta)
        del raw, binary
        if side == "front":
            images.update(corners(im))
        scale = min(1.0, MAX_SIDE / max(im.shape[:2]))
        images[side] = cv.resize(im, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA) if scale < 1 else im
    if r["scans"]["front"]["sha256"] == r["scans"]["back"]["sha256"]:
        raise ValueError("same_original")
    output = {}
    r["paths"] = {}
    r["image_hashes"] = {}
    r["perceptual_hashes"] = {}
    r["thumbs"] = {}
    folder = Path("cards") / digest(r["id"])[:2] / r["id"]
    for side in NAMES:
        ok, jpg = cv.imencode(".jpg", images[side], [cv.IMWRITE_JPEG_QUALITY, 93])
        if not ok:
            raise RuntimeError("encoding failed")
        data = jpg.tobytes()
        gray = cv.imdecode(jpg, cv.IMREAD_GRAYSCALE)
        if gray is None or gray.shape != images[side].shape[:2]:
            raise ValueError("encoded_decode")
        if side in SIDES:
            if float(cv.meanStdDev(gray)[1][0, 0]) < 10:
                raise ValueError("blank_face")
            r["perceptual_hashes"][side], r["thumbs"][side] = fingerprint(gray)
            r["scans"][side]["saved_size"] = list(gray.shape[::-1])
        if detect_codes(gray):
            raise ValueError("exposed_code_" + side)
        r["image_hashes"][side] = hashlib.sha256(data).hexdigest()
        r["paths"][side] = str(folder / (side + ".jpg"))
        output[side] = data
    if len(set(r["image_hashes"].values())) != 6:
        raise ValueError("repeated_view")
    (STAGING / folder).mkdir(parents=True, exist_ok=True)
    for k, data in output.items():
        path = STAGING / r["paths"][k]
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    return r


def render(r):
    try:
        return prepare(r)
    except ValueError as exc:
        r["reason"] = str(exc)
        return r


if __name__ == "__main__":
    run("render", "geometry", render)
