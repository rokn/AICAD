"""The CAD kernel process.

Runs model.py source and answers JSON requests, one per line, on stdin/stdout.
It is a separate process so that a hung or crashing model never takes the app
down, and so that kernel.py can wrap it in a macOS sandbox.
"""

import base64
import contextlib
import inspect as pyinspect
import io
import json
import linecache
import os
import sys
import time
import traceback
import types
from collections import Counter, OrderedDict
from pathlib import Path

import build123d as bd
import numpy as np
from nanocct.BRep import BRep_Tool
from nanocct.BRepAdaptor import BRepAdaptor_Curve
from nanocct.BRepMesh import BRepMesh_IncrementalMesh
from nanocct.GCPnts import GCPnts_TangentialDeflection
from nanocct.TopAbs import TopAbs_Orientation
from nanocct.TopLoc import TopLoc_Location

from aicad import hardware, printing, render

PALETTE = ["#c3c8c6", "#8fa9b8", "#c9b58a", "#a9b79a", "#b79a9a", "#9a97b5"]


class ModelError(Exception):
    pass


# ---------------------------------------------------------------- model API


class Api:
    """What `from aicad import param, show, assemble, hardware, load_step` gives a model."""

    def __init__(self, imports):
        self.imports = imports
        self.params, self.shown, self.steps = [], [], []

    def param(self, name, default, min=None, max=None, step=None, unit="", group="", choices=None, help=""):
        if any(p["name"] == name for p in self.params):
            raise ModelError(f"Two parameters are both called {name!r}")
        if choices is not None:
            kind = "choice"
            if default not in choices:
                raise ModelError(f"{name!r} is {default!r}, which is not one of {list(choices)}")
        elif isinstance(default, bool):
            kind = "bool"
        elif isinstance(default, (int, float)):
            kind = "int" if isinstance(default, int) and isinstance(step or 1, int) else "float"
        else:
            kind = "text"
        self.params.append(
            dict(name=name, value=default, kind=kind, min=min, max=max, step=step, unit=unit,
                 group=group, choices=list(choices) if choices is not None else None, help=help)
        )
        return default

    def show(self, obj, name=None, color=None, reference=False):
        """reference: something to design around, such as a screw or a motor, that is not printed."""
        self.shown.append((obj, name, color, reference))
        return obj

    def assemble(self, names, start, note=""):
        """One assembly step, in building order: these parts slide in a straight line from `start`,
        given relative to where they end up."""
        names = [names] if isinstance(names, str) else list(names)
        start = [float(v) for v in start]
        if len(start) != 3 or not np.isfinite(start).all() or not any(start):
            raise ModelError(f"assemble({names}) needs a start such as (0, 0, 40)")
        self.steps.append(dict(parts=names, start=[round(v, 3) for v in start], note=str(note)))

    def load_step(self, name):
        path = Path(self.imports or ".") / Path(name).name
        if not self.imports or not path.exists():
            raise ModelError(f"No imported file called {name!r}")
        return bd.import_step(path)


def hardware_in(obj):
    """Labels of the hardware pieces in what was passed to show()."""
    if isinstance(obj, (list, tuple)):
        return [h for o in obj for h in hardware_in(o)]
    label = getattr(obj, "label", "") or ""
    if label.startswith("hw:"):
        return [label[3:]]
    return [h for c in getattr(obj, "children", ()) for h in hardware_in(c)]


def to_shape(obj):
    for attr in ("part", "sketch", "line"):  # builder contexts
        if isinstance(obj, (bd.BuildPart, bd.BuildSketch, bd.BuildLine)) and hasattr(obj, attr):
            obj = getattr(obj, attr)
            break
    if isinstance(obj, (list, tuple)):
        obj = bd.Compound(children=[to_shape(o) for o in obj])
    if not isinstance(obj, bd.Shape):
        raise ModelError(f"show() needs a build123d shape, got {type(obj).__name__}")
    return obj


def to_hex(color, i):
    if color is None:
        return PALETTE[i % len(PALETTE)]
    if isinstance(color, str) and color.startswith("#") and len(color) == 7:
        return color
    c = color if isinstance(color, bd.Color) else bd.Color(color)
    return "#" + "".join(f"{round(v * 255):02x}" for v in tuple(c)[:3])


# ----------------------------------------------------------------- meshing


def b64(a, dtype):
    return base64.b64encode(np.asarray(a, dtype).tobytes()).decode()


def vec(v):
    return [round(float(c), 3) + 0.0 for c in (v.X, v.Y, v.Z)]


def try_(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def face_info(f):
    kind = f.geom_type.name.lower()
    info = dict(kind=kind, area=round(f.area, 3), center=vec(f.center()))
    if kind == "plane":
        info["normal"] = vec(f.normal_at())
    r = try_(lambda: f.radius)
    if r:
        info["radius"] = round(float(r), 3)
        if kind == "cylinder":
            info["concave"] = bool(try_(lambda: f.is_circular_concave, False))
    return info


def edge_info(e):
    kind = e.geom_type.name.lower()
    info = dict(kind=kind, length=round(e.length, 3), center=vec(e @ 0.5))
    if kind == "circle":
        info["radius"] = round(float(e.radius), 3)
        info["center"] = vec(e.arc_center)
    return info


def mesh_part(shape, name, color, diag, details=True, geometry=None):
    linear = max(diag * 0.0008, 0.002)
    BRepMesh_IncrementalMesh(shape.wrapped, linear, False, 0.22, True)
    pos, nrm, idx, face_of, faces = [], [], [], [], []
    geometry = geometry if geometry is not None else ([], [])  # the kernel faces and edges behind each index
    offset = 0
    for f in shape.faces():
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f.wrapped, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        m, t = trsf.VectorialPart(), trsf.TranslationPart()
        rot = np.array([[m.Value(r, c) for c in (1, 2, 3)] for r in (1, 2, 3)])
        flip = f.wrapped.Orientation() == TopAbs_Orientation.TopAbs_REVERSED
        if not tri.HasNormals():
            tri.ComputeNormals()
        p = np.array(tri.InternalNodes(), dtype=float).reshape(-1, 3) @ rot.T + [t.X(), t.Y(), t.Z()]
        n = np.array(tri.InternalNormals(), dtype=float).reshape(-1, 3) @ rot.T
        i = np.array(tri.InternalTriangles(), dtype=np.int64).reshape(-1, 3) - 1
        if flip:
            n, i = -n, i[:, [0, 2, 1]]
        pos.append(p)
        nrm.append(n)
        idx.append(i + offset)
        face_of.append(np.full(len(i), len(faces)))
        faces.append(face_info(f) if details else None)
        geometry[0].append(f)
        offset += len(p)

    seg, edge_of, edges = [], [], []
    for e in shape.edges():
        curve = try_(lambda: BRepAdaptor_Curve(e.wrapped))
        d = try_(lambda: GCPnts_TangentialDeflection(curve, 0.15, linear))
        if d is None or d.NbPoints() < 2:
            continue
        pts = [(q.X(), q.Y(), q.Z()) for q in (d.Value(k) for k in range(1, d.NbPoints() + 1))]
        for a, b in zip(pts, pts[1:]):
            seg.append((a, b))
            edge_of.append(len(edges))
        edges.append(try_(lambda: edge_info(e), {"kind": "edge"}) if details else None)
        geometry[1].append(e)

    cat = lambda xs, shape_: np.concatenate(xs) if xs else np.zeros(shape_)
    return dict(
        name=name, color=color,
        positions=b64(cat(pos, (0, 3)), "<f4"), normals=b64(cat(nrm, (0, 3)), "<f4"),
        indices=b64(cat(idx, (0, 3)), "<u4"), faceOf=b64(cat(face_of, (0,)), "<u4"), faces=faces,
        edges=b64(np.array(seg).reshape(-1, 3), "<f4"), edgeOf=b64(edge_of, "<u4"), edgeInfo=edges,
    )


# ----------------------------------------------------------------- requests

_cache: OrderedDict = OrderedDict()
_imports = None  # folder of the open project's imported files


def model_trace(exc):
    """The error, plus only the model.py lines that led to it."""
    if isinstance(exc, SyntaxError):
        return f"SyntaxError on line {exc.lineno}: {exc.msg}\n    {(exc.text or '').strip()}"
    message = str(exc)
    if len(message) > 400:  # OCCT can list every edge it tried; keep the start and the advice at the end
        message = f"{message[:200]} ... {message[-180:]}"
    lines = [f"{type(exc).__name__}: {message}"]
    for fr in traceback.extract_tb(exc.__traceback__):
        if fr.filename == "model.py":
            lines.append(f"  line {fr.lineno}: {fr.line}")
    return "\n".join(lines)


def run_model(source):
    key = (_imports, source)
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    start = time.time()
    api = Api(_imports)
    mod = types.ModuleType("aicad")
    mod.param, mod.show, mod.assemble, mod.hardware, mod.load_step = api.param, api.show, api.assemble, hardware, api.load_step
    ns = {"__name__": "__main__", "__file__": "model.py"}
    out = io.StringIO()
    refs, bought = [], Counter()
    linecache.cache["model.py"] = (len(source), None, source.splitlines(True), "model.py")
    real = sys.modules["aicad"]
    sys.modules["aicad"] = mod
    try:
        with contextlib.redirect_stdout(out):
            exec(compile(source, "model.py", "exec"), ns)
            shapes = []
            for i, (obj, name, color, reference) in enumerate(api.shown):
                pieces = hardware_in(obj)
                bought.update(pieces)
                refs.append(bool(reference or pieces))
                shapes.append((to_shape(obj), name or f"Part {i + 1}", to_hex(color or ("#8d9396" if refs[-1] else None), i)))
    finally:
        sys.modules["aicad"] = real

    names = [n for _, n, _ in shapes]
    if len(set(names)) != len(names):
        raise ModelError(f"Every shown part needs its own name, got {names}")
    for step in api.steps:
        if missing := [n for n in step["parts"] if n not in names]:
            raise ModelError(f"assemble() names {missing}, but the shown parts are {names}")
    warnings, info, meshes, geometry = [], [], [], []
    box = None
    if shapes:
        boxes = [s.bounding_box() for (s, _, _), r in zip(shapes, refs) if not r or all(refs)]
        lo = [min(getattr(b.min, a) for b in boxes) for a in "XYZ"]
        hi = [max(getattr(b.max, a) for b in boxes) for a in "XYZ"]
        box = dict(min=[round(v, 3) + 0.0 for v in lo], max=[round(v, 3) + 0.0 for v in hi],
                   size=[round(b - a, 3) for a, b in zip(lo, hi)])
        diag = float(np.linalg.norm(box["size"])) or 1
        for (shape, name, color), reference in zip(shapes, refs):
            solids = shape.solids()
            info.append(dict(name=name, volume=round(shape.volume, 2), area=round(shape.area, 2), solids=len(solids), reference=reference))
            if reference:
                pass
            elif not solids:
                warnings.append(f"{name} has no solid body")
            elif len(solids) > 1:
                warnings.append(f"{name} is {len(solids)} disconnected solids")
            if not reference and not shape.is_valid:
                warnings.append(f"{name} is not valid geometry")
            geometry.append(([], []))
            meshes.append(mesh_part(shape, name, color, diag, geometry=geometry[-1]))
    else:
        warnings.append("The model shows nothing yet: call show(part, 'Name')")
    result = dict(
        params=api.params, parts=info, steps=api.steps, bbox=box, volume=round(sum(p["volume"] for p in info if not p["reference"]), 2),
        hardware=[dict(name=n, count=c) for n, c in sorted(bought.items())],
        warnings=warnings, printed=out.getvalue()[-2000:], ms=round((time.time() - start) * 1000), mesh=meshes,
    )
    _cache[key] = (result, shapes, ns, geometry)
    while len(_cache) > 16:
        _cache.popitem(last=False)
    return _cache[key]


def printed(source):
    """(result, [(shape, name, mesh, info)]) for the parts that get printed."""
    result, shapes, _, _ = run_model(source)
    return result, [(s, n, m, i) for (s, n, _), m, i in zip(shapes, result["mesh"], result["parts"]) if not i["reference"]]


def do_build(req):
    return run_model(req["source"])[0]


def do_render(req):
    result = run_model(req["source"])[0]
    size = tuple(req.get("size", (480, 360)))
    return {"png": base64.b64encode(render.sheet(result["mesh"], req["views"], req.get("user"), size)).decode()}


def do_diff(req):
    """Material added and removed between two models. Each part is compared with
    the whole other model, so splitting or renaming a part is not a change."""
    a, b = ([(s, n) for s, n, _, _ in printed(req[k])[1]] for k in "ab")
    out = {"added": [], "removed": [], "addedVolume": 0.0, "removedVolume": 0.0}
    for key, parts, others in (("added", b, a), ("removed", a, b)):
        for shape, name in parts:
            left = shape.cut(*(s for s, _ in others)) if others else shape
            if isinstance(left, (list, tuple)):  # a ShapeList of separate solids
                left = bd.Compound(children=list(left)) if left else None
            volume = try_(lambda: left.volume, 0) if left is not None else 0
            if volume > 1e-3:
                out[key].append(mesh_part(left, name, "#000000", left.bounding_box().diagonal, details=False))
                out[key + "Volume"] = round(out[key + "Volume"] + volume, 2)
    return out


def do_export(req):
    shapes = [(s, n) for s, n, _, _ in printed(req["source"])[1]]
    if not shapes:
        raise ModelError("There is no geometry to export")
    path, fmt = req["path"], req["format"]
    if fmt == "3mf":
        mesher = bd.Mesher()
        for s, _ in shapes:
            mesher.add_shape(s.solids())
        mesher.write(path)
        return {}
    if len(shapes) == 1:
        whole = shapes[0][0]
    else:
        whole = bd.Compound(children=[bd.Compound(s.wrapped, label=n) for s, n in shapes])
    (bd.export_step if fmt == "step" else bd.export_stl)(whole, path)
    return {}


def do_inspect(req):
    ns = dict(run_model(req["source"])[2])
    out = io.StringIO()
    code = req["code"]
    with contextlib.redirect_stdout(out):
        try:
            value = eval(compile(code, "snippet", "eval"), ns)
            if value is not None:
                print(value)
        except SyntaxError:
            exec(compile(code, "snippet", "exec"), ns)
    return {"text": out.getvalue()[:6000] or "(no output)"}


def do_help(req):
    obj = bd
    for bit in req["name"].removeprefix("build123d.").split("."):
        obj = getattr(obj, bit, None)
        if obj is None:
            near = [n for n in dir(bd) if bit.lower() in n.lower()][:30]
            return {"text": f"build123d has no {req['name']}. Similar names: {', '.join(near) or 'none'}"}
    sig = try_(lambda: str(pyinspect.signature(obj)), "")
    text = f"{req['name']}{sig}\n\n{pyinspect.getdoc(obj) or ''}"
    if pyinspect.isclass(obj):
        text += "\n\nMembers: " + ", ".join(n for n in dir(obj) if not n.startswith("_"))
    return {"text": text[:6000]}


# ---------------------------------------------------------------- printing


def blocked(steps, shapes):
    """(step number, part, what it hits, how far from home) for parts that can't slide in along their step."""
    out = []
    # A part waiting for a later step isn't in the way: only parts with the same steps left are together.
    later = lambda name, i: [j for j, s in enumerate(steps) if j > i and name in s["parts"]]
    grown = lambda b, m: ([getattr(b.min, a) + min(0, d) for a, d in zip("XYZ", m)], [getattr(b.max, a) + max(0, d) for a, d in zip("XYZ", m)])
    boxes = {n: s.bounding_box() for n, s in shapes.items()}
    for i, step in enumerate(steps):
        move = np.array(step["start"])
        length = float(np.linalg.norm(move))
        count = int(np.clip(length / 2, 4, 16))
        for name in step["parts"]:
            for other in shapes:
                if name not in shapes or other in step["parts"] or later(name, i) != later(other, i):
                    continue
                (lo, hi), (olo, ohi) = grown(boxes[name], move), grown(boxes[other], (0, 0, 0))
                if any(a >= d or c >= b for a, b, c, d in zip(lo, hi, olo, ohi)):
                    continue
                overlap = lambda k: try_(lambda: (shapes[name].moved(bd.Location(tuple(move * k / count))) & shapes[other]).volume, 0) or 0
                rest = overlap(0)  # reported on its own
                hit = next((k for k in range(1, count + 1) if overlap(k) > rest + 0.5), None)
                if hit:
                    out.append((i + 1, name, other, length * hit / count))
    return out


def do_check(req):
    setup = req["setup"]
    _, parts = printed(req["source"])
    out = printing.check([m for _, _, m, _ in parts], [i for _, _, _, i in parts], setup)
    for i, (a, an, _, _) in enumerate(parts[:12]):
        for b, bn, _, _ in parts[i + 1 : 12]:
            if try_(lambda: a.distance_to(b), 9) > setup["clearance"]:
                continue
            overlap = try_(lambda: (a & b).volume, 0) or 0
            if overlap > 0.5:
                out["issues"].append(dict(level="bad", part=an, title=f"Overlaps {bn}", detail=f"The two parts share {overlap:.0f} mm³, so they can't be assembled as shown.", show=None))
            elif 1e-3 < (gap := a.distance_to(b)) < setup["clearance"] * 0.6:
                out["issues"].append(dict(level="warn", part=an, title=f"Tight fit with {bn}", detail=f"The gap is {gap:.2f} mm. Your printer needs about {setup['clearance']:g} mm to slide.", show=None))
    steps = run_model(req["source"])[0]["steps"]
    for i, name, other, far in blocked(steps, {n: s for s, n, _, _ in parts[:12]}):
        out["issues"].append(dict(level="warn", part=name, title=f"Assembly step {i} runs into {other}", detail=f"It hits about {far:.0f} mm before it is in place. That is fine for a snap or press fit. Otherwise it can't go in that way.", show=None))
    order = {"bad": 0, "warn": 1, "info": 2}
    out["issues"].sort(key=lambda i: order[i["level"]])
    return out


def do_thickness(req):
    out = []
    for _, name, mesh, _ in printed(req["source"])[1]:
        tri, nrm, th = printing.thickness_map(printing.Solid(mesh))
        out.append(dict(name=name, positions=b64(tri.reshape(-1, 3), "<f4"), normals=b64(np.repeat(nrm, 3, axis=0), "<f4"),
                        thickness=b64(np.where(np.isfinite(th), th, 1e6), "<f4")))
    return {"parts": out}


def do_plate(req):
    """Turn every part to its print orientation and lay them out on one or more beds."""
    setup, path = req["setup"], req["path"]
    _, parts = printed(req["source"])
    if not parts:
        raise ModelError("There is nothing to print yet")
    info = printing.check([m for _, _, m, _ in parts], [i for _, _, _, i in parts], setup)["parts"]
    laid = []
    for (shape, name, _, _), p in zip(parts, info):
        rot = printing.rotation(p["down"])
        plane = bd.Plane((0, 0, 0), x_dir=tuple(rot[0]), z_dir=tuple(rot[2]))
        s = shape.moved(plane.location.inverse())
        laid.append((s, name, s.bounding_box()))
    spots = printing.shelf_pack([(b.size.X, b.size.Y) for _, _, b in laid], setup["bed"])
    pitch = setup["bed"][0] * 1.2  # where Bambu Studio and OrcaSlicer put the next plate
    placed = [(s.moved(bd.Location((x + plate * pitch - b.min.X, y - b.min.Y, -b.min.Z))), n)
              for (s, n, b), (plate, x, y) in zip(laid, spots)]
    if path.endswith(".3mf"):
        mesher = bd.Mesher()
        for s, n in placed:
            for solid in s.solids():
                solid.label = n
                mesher.add_shape(solid, linear_deflection=0.02, part_number=n)
        mesher.write(path)
    else:
        bd.export_stl(bd.Compound(children=[bd.Compound(s.wrapped) for s, _ in placed]), path, tolerance=0.02)
    return {}


def do_coupon(req):
    """A block of holes with growing clearance and a pin to try in them."""
    d, steps = req["diameter"], req["steps"]
    pitch = d + 7
    height = 8
    block = bd.Box(pitch * len(steps), d + 14, height, align=(bd.Align.MIN, bd.Align.CENTER, bd.Align.MIN))
    for i, c in enumerate(steps):
        x = pitch * (i + 0.5)
        block -= bd.Pos(x, 2.5, 0) * bd.Cylinder((d + c) / 2, 3 * height)
        text = bd.extrude(bd.Text(f"{c:g}", font_size=min(4.2, pitch / 2.6)), 1.2)
        block -= bd.Pos(x, -d / 2 - 3.2, height - 0.6) * text
    pin = bd.Pos(pitch / 2, d + 16, 0) * bd.Cylinder(d / 2, height * 2, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    pin = bd.chamfer(pin.edges().group_by(bd.Axis.Z)[-1], 0.6)
    pin += bd.Pos(pitch / 2, d + 16, 0) * bd.Cylinder(d / 2 + 3, 3, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    mesher = bd.Mesher()
    for s, n in ((block, "Holes"), (pin, "Pin")):
        for solid in s.solids():
            mesher.add_shape(solid, part_number=n)
    mesher.write(req["path"])
    return {}


# ----------------------------------------------------- measuring and drawing


def do_measure(req):
    geometry = run_model(req["source"])[3]
    a, b = (geometry[p["part"]][0 if p["kind"] == "face" else 1][p["index"]] for p in (req["a"], req["b"]))
    distance, p, q = a.distance_to_with_closest_points(b)
    out = dict(distance=round(distance, 3), points=[vec(p), vec(q)])

    def direction(g):
        if g.geom_type == bd.GeomType.PLANE:
            return g.normal_at(), True
        if g.geom_type == bd.GeomType.LINE and isinstance(g, bd.Edge):
            return g % 0, False
        return None, False

    (u, uf), (v, vf) = direction(a), direction(b)
    if u is not None and v is not None:
        angle = float(np.degrees(np.arccos(np.clip(abs(u.dot(v)), 0, 1))))
        out["angle"] = round(angle if uf == vf else 90 - angle, 2)
    centre = lambda g: try_(lambda: g.arc_center) if isinstance(g, bd.Edge) else try_(lambda: g.axis_of_rotation.position)
    ca, cb = centre(a), centre(b)
    if ca is not None and cb is not None:
        axis = try_(lambda: a.axis_of_rotation.direction) or try_(lambda: a.normal())
        gap = cb - ca
        if axis is not None:  # between the two axes, ignoring any offset along them
            gap = gap - axis * gap.dot(axis)
        out["centres"] = round(gap.length, 3)
    return out


def signature(info):
    return json.dumps(info, sort_keys=True)


def do_affects(req):
    """Which faces of `source` move or change in `other`."""
    a, b = run_model(req["source"])[0], run_model(req["other"])[0]
    other = {m["name"]: Counter(signature(f) for f in m["faces"]) for m in b["mesh"]}
    return {"parts": [[i for i, f in enumerate(m["faces"]) if not other.get(m["name"], {}).get(signature(f))] for m in a["mesh"]]}


def do_drawing(req):
    """Front, top, right and isometric views with overall sizes, on an A4 sheet in SVG."""
    result, parts = printed(req["source"])
    if not parts:
        raise ModelError("There is nothing to draw yet")
    whole = bd.Compound(children=[bd.Compound(s.wrapped) for s, _, _, _ in parts])
    box = whole.bounding_box()
    c, (w, d, h) = box.center(), (box.size.X, box.size.Y, box.size.Z)
    far = box.diagonal * 4

    def view(direction, up):
        eye = c + bd.Vector(*direction).normalized() * far
        seen, hidden = whole.drawing_view(eye, up=up, look_at=c)
        lines = [[polyline(e) for e in group] for group in (seen, hidden)]
        pts = np.array([p for group in lines for line in group for p in line]).reshape(-1, 2)
        mid = (pts.min(0) + pts.max(0)) / 2
        return [[[(x - mid[0], y - mid[1]) for x, y in line] for line in group] for group in lines], np.ptp(pts, axis=0)

    def polyline(e):
        n = 1 if e.geom_type == bd.GeomType.LINE else 24
        return [((p := e @ (i / n)).X, p.Y) for i in range(n + 1)]

    front, top, right = view((0, -1, 0), (0, 0, 1)), view((0, 0, 1), (0, 1, 0)), view((1, 0, 0), (0, 0, 1))
    iso = view((1, -1.2, 0.9), (0, 0, 1))
    room = min(225 / (w + d), 135 / (h + d))
    scale = next((s for s in (10, 5, 2, 1, 0.5, 0.2, 0.1, 0.05) if s <= room), 0.02)
    gap = 26
    left = (297 - 24 - (w + d) * scale - gap) / 2 + 12
    base = 20 + d * scale + gap + h * scale  # sheet y of the bottom of the front view
    fx, fy = left + w * scale / 2, base - h * scale / 2
    ty, rx = base - h * scale - gap - d * scale / 2, left + w * scale + gap + d * scale / 2
    svg = []

    def draw(v, x, y, s, show_hidden=True):
        for group, cls in ((v[0][1], "hidden"), (v[0][0], "seen")):
            if cls == "seen" or show_hidden:
                path = "".join("M" + "L".join(f"{x + px * s:.2f} {y - py * s:.2f}" for px, py in line) for line in group)
                svg.append(f'<path class="{cls}" d="{path}"/>')

    def dim(x1, y1, x2, y2, value):
        across = abs(y1 - y2) < 1e-6
        ticks = f"M{x1} {y1 - 1.5}v3M{x2} {y2 - 1.5}v3" if across else f"M{x1 - 1.5} {y1}h3M{x2 - 1.5} {y2}h3"
        svg.append(f'<path class="dim" d="M{x1} {y1}L{x2} {y2}{ticks}"/>')
        x, y = (x1 + x2) / 2, (y1 + y2) / 2
        turn = "" if across else f' transform="rotate(-90 {x - 1.5:.2f} {y:.2f})"'
        svg.append(f'<text x="{x if across else x - 1.5:.2f}" y="{y - 1.5 if across else y:.2f}"{turn}>{value:.1f}</text>')

    draw(front, fx, fy, scale)
    draw(top, fx, ty, scale)
    draw(right, rx, fy, scale)
    iso_scale = min((285 - (left + w * scale + 14)) / iso[1][0], (base - h * scale - 24) / iso[1][1]) * 0.9
    draw(iso, (left + w * scale + 14 + 285) / 2, (16 + base - h * scale - 8) / 2, min(iso_scale, scale * 1.3), False)
    dim(fx - w * scale / 2, base + 8, fx + w * scale / 2, base + 8, w)
    dim(left - 7, fy - h * scale / 2, left - 7, fy + h * scale / 2, h)
    dim(rx - d * scale / 2, base + 8, rx + d * scale / 2, base + 8, d)
    ratio = f"{scale:g}:1" if scale >= 1 else f"1:{1 / scale:g}"
    return {"svg": "".join(svg), "scale": ratio}


HANDLERS = dict(check=do_check, thickness=do_thickness, plate=do_plate, coupon=do_coupon, measure=do_measure,
                affects=do_affects, drawing=do_drawing, build=do_build, render=do_render, diff=do_diff, export=do_export, inspect=do_inspect, help=do_help)


def main():
    global _imports
    # Keep the protocol channel private: anything else that prints goes to stderr.
    channel = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    channel.write('{"ready": true}\n')
    channel.flush()
    for line in sys.stdin:
        req = json.loads(line)
        _imports = req.get("imports")
        try:
            reply = {"ok": True, **HANDLERS[req["op"]](req)}
        except (Exception, SystemExit) as exc:
            reply = {"ok": False, "error": model_trace(exc)}
        channel.write(json.dumps(reply) + "\n")
        channel.flush()


if __name__ == "__main__":
    main()
