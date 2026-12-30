"""What it takes to print a part on an FDM printer in PLA or ABS.

Works on the triangles from worker.mesh_part, so it is quick enough to run on
every version. Results are rules of thumb, not a slicer.
"""

import base64

import numpy as np

MATERIALS = {
    # density g/cm3, widest gap that bridges cleanly (mm)
    "PLA": dict(density=1.24, bridge=10),
    "ABS": dict(density=1.04, bridge=8),
}
SETUP = dict(material="PLA", nozzle=0.4, layer=0.2, bed=[256, 256, 256], clearance=0.2, walls=3, infill=15,
             speed="standard", price=20, orient="auto", color="#e8e4da")
SPEEDS = {"quality": 35, "standard": 60, "fast": 130}  # average mm/s, including travel and small features
OVERHANG = -0.735  # normals pointing further down than this need support; 45 degrees is 0.707, plus room for facets
DOWNS = [((0, 0, -1), "as modelled"), ((0, 0, 1), "upside down"), ((0, -1, 0), "on its front"),
         ((0, 1, 0), "on its back"), ((-1, 0, 0), "on its left side"), ((1, 0, 0), "on its right side")]


def _arr(b64, dtype):
    return np.frombuffer(base64.b64decode(b64), dtype)


def line_width(setup):
    return setup["nozzle"] * 1.125


def plastic(volume, area, setup):
    """Printed plastic in mm3: solid walls plus sparse infill."""
    shell = min(volume, area * line_width(setup) * setup["walls"] * 0.92)
    return shell + (volume - shell) * setup["infill"] / 100


def grams(volume, area, setup):
    return plastic(volume, area, setup) / 1000 * MATERIALS[setup["material"]]["density"]


class Solid:
    """Triangle data for one part, with the per-face facts that rotation does not change."""

    def __init__(self, mesh):
        self.name = mesh["name"]
        pos = _arr(mesh["positions"], "<f4").reshape(-1, 3).astype(float)
        idx = _arr(mesh["indices"], "<u4").reshape(-1, 3).astype(int)
        self.tri = pos[idx]
        self.face = _arr(mesh["faceOf"], "<u4").astype(int)
        self.info = mesh["faces"]
        cross = np.cross(self.tri[:, 1] - self.tri[:, 0], self.tri[:, 2] - self.tri[:, 0])
        length = np.linalg.norm(cross, axis=1)
        self.area = length / 2
        self.normal = cross / np.maximum(length, 1e-12)[:, None]
        # Mean width of each face, 2A/P, from the edges only one of its triangles uses.
        e = np.sort(np.concatenate([idx[:, [0, 1]], idx[:, [1, 2]], idx[:, [2, 0]]]), axis=1)
        owner = np.tile(self.face, 3)
        _, inverse, count = np.unique(e, axis=0, return_inverse=True, return_counts=True)
        border = count[inverse.reshape(-1)] == 1
        n = len(self.info)
        perimeter = np.bincount(owner[border], np.linalg.norm(pos[e[border, 0]] - pos[e[border, 1]], axis=1), n)
        self.face_area = np.bincount(self.face, self.area, n)
        self.face_width = 2 * self.face_area / np.maximum(perimeter, 1e-9)
        self.small_hole = np.array([i["kind"] == "cylinder" and i.get("radius", 99) <= 4 for i in self.info], bool)

    def stand(self, down, setup):
        """How it prints with `down` on the bed."""
        rot = rotation(down)
        z = self.tri @ rot[2]
        nz = self.normal @ rot[2]
        low = z.min()
        on_bed = z.max(1) < low + 0.05
        steep = (nz < OVERHANG) & ~on_bed
        xy = self.tri @ rot[:2].T
        n = len(self.info)
        lo, hi = np.full((n, 2), np.inf), np.full((n, 2), -np.inf)
        np.minimum.at(lo, self.face, xy.min(1))
        np.maximum.at(hi, self.face, xy.max(1))
        span = (hi - lo).min(1)
        flat = np.zeros(n, bool)
        flat[self.face[nz < -0.985]] = True
        bridged = flat & (span <= MATERIALS[setup["material"]]["bridge"])
        ignore = self.small_hole | (self.face_width <= 0.8) | bridged
        support = steep & ~ignore[self.face]
        rounded = support & (z.max(1) < low + 2)  # bottom fillets: rough, but not worth supports
        support &= ~rounded
        size = np.concatenate([np.ptp(xy.reshape(-1, 2), axis=0), [z.max() - low]])
        return dict(rot=rot, size=size, contact=float(self.area[on_bed & (nz < -0.9)].sum()), support=support, rounded=float(self.area[rounded].sum()),
                    support_area=float(self.area[support].sum()),
                    support_volume=float((self.area * -nz * (z.mean(1) - low))[support].sum()),
                    bridges=int((bridged & np.isin(np.arange(n), self.face[steep])).sum()))

    def best(self, setup):
        downs = list(DOWNS)
        for i in np.argsort(-self.face_area)[:12]:
            if self.info[i]["kind"] == "plane" and self.face_area[i] > 0.04 * self.area.sum():
                d = tuple(self.info[i]["normal"])
                if all(np.dot(d, o) < 0.999 for o, _ in downs):
                    downs.append((d, "on an angled face"))
        diag = np.linalg.norm(np.ptp(self.tri.reshape(-1, 3), axis=0)) or 1
        options = []
        for down, label in downs:
            s = self.stand(down, setup)
            footprint = max(s["size"][0] * s["size"][1], 1)
            score = 4 * s["support_area"] / self.area.sum() + 0.35 * s["size"][2] / diag - 0.5 * min(s["contact"] / footprint, 1)
            score += 0.5 * (s["contact"] < 20) + 2 * (not fits(s["size"], setup)) - 0.08 * (label == "as modelled")
            options.append((score, label, down, s))
        return min(options, key=lambda o: o[0])[1:]


def rotation(down):
    """Rows are the print axes, in model coordinates."""
    z = -np.asarray(down, float)
    z /= np.linalg.norm(z)
    x = np.array([1.0, 0, 0]) if abs(z[0]) < 0.9 else np.array([0, 1.0, 0])
    x -= z * (x @ z)
    x /= np.linalg.norm(x)
    return np.stack([x, np.cross(z, x), z])


def fits(size, setup):
    bx, by, bz = setup["bed"]
    x, y, z = size
    return z <= bz and ((x <= bx and y <= by) or (x <= by and y <= bx))


def thickness(points, normals, tri, tri_normals, reach):
    """Distance through the material behind each point. inf beyond `reach`, or where the far wall
    faces another way. Points are handled in small boxes that only look at triangles nearby."""
    out = np.full(len(points), np.inf, np.float32)
    lo, hi = tri.min(1), tri.max(1)
    cell = max(reach, float(np.linalg.norm(np.ptp(points, axis=0))) / 14)
    keys = np.floor(points / cell).astype(int)
    _, group = np.unique(keys, axis=0, return_inverse=True)
    order = np.argsort(group.reshape(-1), kind="stable")
    for ids in np.split(order, np.nonzero(np.diff(group.reshape(-1)[order]))[0] + 1):
        p, n = points[ids], normals[ids]
        ends = np.concatenate([p, p - n * reach])
        near = np.nonzero(((lo <= ends.max(0) + 0.01) & (hi >= ends.min(0) - 0.01)).all(1))[0]
        step = max(1, 2_000_000 // max(len(near), 1))
        for s in range(0, len(ids), step):
            if len(near):
                out[ids[s : s + step]] = _rays(p[s : s + step], -n[s : s + step], tri[near], tri_normals[near], reach)
    return out


def _rays(origin, direction, tri, tri_normals, reach):
    a = tri[:, 0].astype(np.float32)
    e1, e2 = (tri[:, 1] - tri[:, 0]).astype(np.float32), (tri[:, 2] - tri[:, 0]).astype(np.float32)
    d, o = direction.astype(np.float32)[:, None], origin.astype(np.float32)[:, None]
    p = np.cross(d, e2[None])
    det = (e1[None] * p).sum(-1)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        inv = 1 / det
        t0 = o - a[None]
        u = (t0 * p).sum(-1) * inv
        q = np.cross(t0, e1[None])
        v = (d * q).sum(-1) * inv
        t = (e2[None] * q).sum(-1) * inv
        t = np.where((np.abs(det) > 1e-9) & (u >= -1e-5) & (v >= -1e-5) & (u + v <= 1 + 1e-5) & (t > 5e-3) & (t <= reach), t, np.inf)
    k = t.argmin(1)
    facing = (tri_normals[k] * direction).sum(1) > 0.7
    return np.where(facing, t[np.arange(len(k)), k], np.inf)


def thin_area(solid, limit, samples=1500):
    """Estimated surface area where the wall is thinner than limit, and the thinnest wall seen."""
    rng = np.random.default_rng(1)
    total = solid.area.sum()
    if total <= 0:
        return 0.0, np.inf
    k = rng.choice(len(solid.area), samples, p=solid.area / total)
    r = np.sqrt(rng.random((samples, 1)))
    b = rng.random((samples, 1))
    t = solid.tri[k]
    pts = t[:, 0] * (1 - r) + t[:, 1] * r * (1 - b) + t[:, 2] * r * b
    th = thickness(pts, solid.normal[k], solid.tri, solid.normal, limit * 1.05)
    return float(total * (th < limit).mean()), float(th.min())


def thickness_map(solid, reach=8.0, limit=9000):
    """Split the surface into small triangles and measure the wall behind each."""
    tri, nrm = solid.tri, solid.normal
    target = np.sqrt(solid.area.sum() / limit * 2.6)
    while len(tri) < limit:
        sides = np.linalg.norm(tri - np.roll(tri, -1, axis=1), axis=2)
        big = sides.max(1) > target
        if not big.any():
            break
        t, k = tri[big], sides[big].argmax(1)  # bisect the longest side
        i = np.arange(len(t))
        a, b, c = t[i, k], t[i, (k + 1) % 3], t[i, (k + 2) % 3]
        m = (a + b) / 2
        tri = np.concatenate([tri[~big], np.stack([a, m, c], 1), np.stack([m, b, c], 1)])
        nrm = np.concatenate([nrm[~big], nrm[big], nrm[big]])
    return tri, nrm, thickness(tri.mean(1), nrm, solid.tri, solid.normal, reach)


def check(meshes, parts, setup):
    """Orientation, problems and an estimate for each printed part."""
    out, issues = [], []
    lw, abs_ = line_width(setup), setup["material"] == "ABS"
    weight = hours = 0.0

    def issue(level, part, title, detail, show=None):
        issues.append(dict(level=level, part=part, title=title, detail=detail, show=show))

    for mesh, part in zip(meshes, parts):
        solid = Solid(mesh)
        if not len(solid.area):
            continue
        name = part["name"]
        if setup["orient"] == "auto":
            label, down, s = solid.best(setup)
        else:
            label, down, s = "as modelled", (0, 0, -1), solid.stand((0, 0, -1), setup)
        size = [round(float(v), 1) for v in s["size"]]
        if part["solids"] != 1:
            issue("bad", name, f"{part['solids']} separate pieces", "They will come off the bed loose. Join them or show them as separate parts.")
        if not fits(size, setup):
            issue("bad", name, "Doesn't fit the bed", f"It needs {size[0]:g} × {size[1]:g} × {size[2]:g} mm. Split it into parts that join.")
        thin, least = thin_area(solid, lw * 1.9)
        if thin > max(3, 0.004 * part["area"]):
            level = "bad" if least < lw * 0.95 and thin > 10 else "warn"
            issue(level, name, f"Walls down to {least:.1f} mm", f"About {thin:.0f} mm² is thinner than two lines ({2 * lw:.1f} mm), so it may be weak or missing.", "thin")
        if s["support_area"] > 4:
            issue("warn", name, "Needs supports", f"{s['support_area']:.0f} mm² overhangs by more than 45° when printed {label}.", "overhang")
        if s["rounded"] > 20:
            issue("info", name, "Rounded bottom edge", "The first layers of a curve print rough. A 45° chamfer looks cleaner.")
        if s["bridges"]:
            issue("info", name, f"{s['bridges']} short {'bridge' if s['bridges'] == 1 else 'bridges'}", "Flat undersides that should print without support if both ends are held up.")
        if s["contact"] < 30 or (s["contact"] < 400 and size[2] > 4 * np.sqrt(max(s["contact"], 1))):
            issue("warn", name, "Small footprint", f"Only {s['contact']:.0f} mm² touches the bed. Add a brim.")
        holes = [i for i in solid.info if i["kind"] == "cylinder" and i.get("concave") and i["radius"] < 1]
        if holes:
            issue("warn", name, "Very small holes", f"Holes of {2 * min(h['radius'] for h in holes):.1f} mm tend to close up. Drill them after printing.")
        if abs_ and (max(size[:2]) > 100 or s["contact"] > 5000):
            issue("warn", name, "May warp in ABS", "Large flat base. Use an enclosure and a brim, and round the bottom corners.")
        mm3 = plastic(part["volume"], part["area"], setup) + 0.15 * s["support_volume"]
        flow = lw * setup["layer"] * SPEEDS[setup["speed"]]
        layers = size[2] / setup["layer"]
        g, h = mm3 / 1000 * MATERIALS[setup["material"]]["density"], (mm3 / flow + layers * 3) / 3600
        weight, hours = weight + g, hours + h
        out.append(dict(name=name, label=label, down=[float(v) for v in down], size=size, grams=round(g, 1), hours=round(h, 2),
                        overhang=np.nonzero(s["support"])[0].tolist()))
    plates = 1 + max((p for p, _, _ in shelf_pack([p["size"][:2] for p in out], setup["bed"])), default=0)
    return dict(plates=plates, parts=out, issues=issues, grams=round(weight, 1), hours=round(hours + (0.1 if out else 0), 2),
                cost=round(weight / 1000 * setup["price"], 2))


def shelf_pack(sizes, bed, gap=6):
    """(plate, x, y) of the bottom-left corner of each footprint. Starts a new plate when one is full."""
    order = sorted(range(len(sizes)), key=lambda i: -sizes[i][1])
    spots, plate, x, y, row = [None] * len(sizes), 0, 0.0, 0.0, 0.0
    for i in order:
        w, d = sizes[i]
        if x and x + w > bed[0]:
            x, y, row = 0.0, y + row + gap, 0.0
        if (x or y) and y + d > bed[1]:
            plate, x, y, row = plate + 1, 0.0, 0.0, 0.0
        spots[i] = (plate, x, y)
        x, row = x + w + gap, max(row, d)
    return spots
