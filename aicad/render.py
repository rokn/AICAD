"""A small software renderer, so Claude can look at the part without a browser or GPU."""

import base64
import io

import numpy as np
from PIL import Image, ImageDraw

VIEWS = {
    "iso": ((1, -1.2, 0.9), (0, 0, 1)),
    "back": ((-1, 1.2, 0.9), (0, 0, 1)),
    "front": ((0, -1, 0), (0, 0, 1)),
    "right": ((1, 0, 0), (0, 0, 1)),
    "left": ((-1, 0, 0), (0, 0, 1)),
    "rear": ((0, 1, 0), (0, 0, 1)),
    "top": ((0, 0, 1), (0, 1, 0)),
    "bottom": ((0, 0, -1), (0, 1, 0)),
}
BACKGROUND = (226, 232, 227)
SS = 2  # supersampling


def _unit(v):
    v = np.asarray(v, float)
    return v / (np.linalg.norm(v) or 1)


def _arr(b64, dtype):
    return np.frombuffer(base64.b64decode(b64), dtype)


def _hex(color):
    return np.array([int(color[i : i + 2], 16) for i in (1, 3, 5)], float)


def render(parts, direction, up=(0, 0, 1), size=(480, 360)) -> Image.Image:
    w, h = size[0] * SS, size[1] * SS
    d = _unit(direction)
    if abs(d @ _unit(up)) > 0.999:
        up = (0, 1, 0)
    right = _unit(np.cross(up, d))
    basis = np.stack([right, np.cross(d, right), d], axis=1)

    meshes = []
    for p in parts:
        pos = _arr(p["positions"], "<f4").reshape(-1, 3) @ basis
        meshes.append((p, pos))
    image = np.empty((h * w, 3), np.uint8)
    image[:] = BACKGROUND
    if not meshes or not any(len(m[1]) for m in meshes):
        return Image.fromarray(image.reshape(h, w, 3)).resize(size)

    allp = np.concatenate([m[1] for m in meshes])
    lo, hi = allp.min(0), allp.max(0)
    span = np.maximum(hi - lo, 1e-6)
    scale = 0.86 * min(w / span[0], h / span[1])
    mid = (lo + hi) / 2

    def screen(p):
        out = np.empty_like(p, dtype=float)
        out[:, 0] = (p[:, 0] - mid[0]) * scale + w / 2
        out[:, 1] = h / 2 - (p[:, 1] - mid[1]) * scale
        out[:, 2] = p[:, 2]
        return out

    depth = np.full(h * w, -np.inf)
    light = _unit((-0.35, 0.55, 0.8))
    for p, pos in meshes:
        tri = _arr(p["indices"], "<u4").reshape(-1, 3)
        nrm = _arr(p["normals"], "<f4").reshape(-1, 3) @ basis
        s = screen(pos)[tri]
        shade = 0.42 + 0.58 * np.clip((nrm[tri].mean(1)) @ light, 0, 1)
        colors = np.clip(_hex(p["color"])[None] * shade[:, None], 0, 255)
        x0 = np.clip(np.floor(s[:, :, 0].min(1)), 0, w - 1).astype(int)
        x1 = np.clip(np.ceil(s[:, :, 0].max(1)), 0, w - 1).astype(int)
        y0 = np.clip(np.floor(s[:, :, 1].min(1)), 0, h - 1).astype(int)
        y1 = np.clip(np.ceil(s[:, :, 1].max(1)), 0, h - 1).astype(int)
        bw, count = x1 - x0 + 1, (x1 - x0 + 1) * (y1 - y0 + 1)
        # Rasterise in chunks of candidate pixels, fully vectorised.
        chunk = np.cumsum(count) // 3_000_000
        for c in np.unique(chunk):
            t = np.nonzero(chunk == c)[0]
            ids = np.repeat(t, count[t])
            k = np.arange(len(ids)) - np.repeat(np.cumsum(count[t]) - count[t], count[t])
            px, py = x0[ids] + k % bw[ids], y0[ids] + k // bw[ids]
            a, b, cc = s[ids, 0], s[ids, 1], s[ids, 2]
            den = (b[:, 1] - cc[:, 1]) * (a[:, 0] - cc[:, 0]) + (cc[:, 0] - b[:, 0]) * (a[:, 1] - cc[:, 1])
            with np.errstate(divide="ignore", invalid="ignore"):
                u = ((b[:, 1] - cc[:, 1]) * (px - cc[:, 0]) + (cc[:, 0] - b[:, 0]) * (py - cc[:, 1])) / den
                v = ((cc[:, 1] - a[:, 1]) * (px - cc[:, 0]) + (a[:, 0] - cc[:, 0]) * (py - cc[:, 1])) / den
                q = 1 - u - v
            ok = np.isfinite(q) & (np.abs(den) > 1e-9) & (u >= -1e-6) & (v >= -1e-6) & (q >= -1e-6)
            ids, flat = ids[ok], (py * w + px)[ok]
            z = u[ok] * a[ok, 2] + v[ok] * b[ok, 2] + q[ok] * cc[ok, 2]
            order = np.argsort(z, kind="stable")  # nearest is written last
            ids, flat, z = ids[order], flat[order], z[order]
            best = np.full(h * w, -1)
            best[flat] = np.arange(len(flat))
            hit = np.nonzero(best >= 0)[0]
            win = best[hit]
            closer = z[win] > depth[hit]
            hit, win = hit[closer], win[closer]
            depth[hit] = z[win]
            image[hit] = colors[ids[win]]

    bias = 0.006 * float(np.linalg.norm(span))
    for p, _ in meshes:
        seg = _arr(p["edges"], "<f4").reshape(-1, 2, 3)
        if not len(seg):
            continue
        a, b = screen(seg[:, 0] @ basis), screen(seg[:, 1] @ basis)
        n = np.maximum(np.ceil(np.abs(b - a)[:, :2].max(1)), 1).astype(int) + 1
        ids = np.repeat(np.arange(len(n)), n)
        k = np.arange(len(ids)) - np.repeat(np.cumsum(n) - n, n)
        f = (k / (n[ids] - 1))[:, None]
        pt = a[ids] * (1 - f) + b[ids] * f
        for dx, dy in ((0, 0), (1, 0), (0, 1)):
            x, y = np.round(pt[:, 0]).astype(int) + dx, np.round(pt[:, 1]).astype(int) + dy
            ok = (x >= 0) & (x < w) & (y >= 0) & (y < h)
            flat = (y * w + x)[ok]
            vis = pt[ok, 2] + bias >= depth[flat]
            image[flat[vis]] = (28, 38, 34)
    return Image.fromarray(image.reshape(h, w, 3)).resize(size, Image.LANCZOS)


def sheet(parts, views, user=None, size=(480, 360)) -> bytes:
    """Render named views side by side (two per row) as one PNG."""
    tiles = []
    for name in views:
        direction, up = user if name == "user" and user else VIEWS.get(name, VIEWS["iso"])
        img = render(parts, direction, up, size)
        if len(views) > 1:
            ImageDraw.Draw(img).text((10, 8), name, fill=(28, 38, 34), font_size=16)
        tiles.append(img)
    cols = 1 if len(tiles) == 1 else 2
    rows = -(-len(tiles) // cols)
    out = Image.new("RGB", (size[0] * cols, size[1] * rows), BACKGROUND)
    for i, img in enumerate(tiles):
        out.paste(img, (i % cols * size[0], i // cols * size[1]))
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()
