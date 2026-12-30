"""The aicad web app. Run with `uv run aicad`."""

import argparse
import asyncio
import csv
import html
import importlib.metadata
import io
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
import uuid
import webbrowser
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from aicad import printing
from aicad.agent import MODELS, Agent
from aicad.kernel import Kernel, sandboxed
from aicad.source import SourceError, set_params
from aicad.store import UNNAMED, Library
from aicad.templates import BLANK, STARTER

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

STATIC = Path(__file__).parent / "static"
MERGE_SECONDS = 45  # repeated changes to one parameter within this time stay one history entry
SLICERS = ["BambuStudio", "OrcaSlicer", "PrusaSlicer", "Original Prusa Drivers/PrusaSlicer", "UltiMaker Cura", "Creality Print"]
Value = bool | int | float | str


class Edit(BaseModel):
    base: int
    values: dict[str, Value]
    label: str | None = None


class Code(BaseModel):
    base: int
    source: str


class Chat(BaseModel):
    base: int
    text: str
    refs: list[str] = []
    images: list[str] = []
    camera: list[list[float]] | None = None
    variants: int = Field(0, ge=0, le=4)


class Setup(BaseModel):
    material: Literal["PLA", "ABS"] | None = None
    nozzle: float | None = Field(None, ge=0.1, le=2)
    layer: float | None = Field(None, ge=0.04, le=1.5)
    bed: list[float] | None = Field(None, min_length=3, max_length=3)
    clearance: float | None = Field(None, ge=0, le=2)
    walls: int | None = Field(None, ge=1, le=20)
    infill: float | None = Field(None, ge=0, le=100)
    speed: Literal["quality", "standard", "fast"] | None = None
    price: float | None = Field(None, ge=0)
    orient: Literal["auto", "modelled"] | None = None
    color: str | None = Field(None, pattern="^#[0-9a-f]{6}$")


class Pick(BaseModel):
    part: int = Field(ge=0)
    kind: Literal["face", "edge"]
    index: int = Field(ge=0)


class Measure(BaseModel):
    base: int
    a: Pick
    b: Pick


class Solve(BaseModel):
    base: int
    param: str
    metric: Literal["weight", "volume", "x", "y", "z"]
    target: float


class Slice(BaseModel):
    base: int
    app: str


class Text(BaseModel):
    text: str = Field(max_length=4000)


class Preset(BaseModel):
    base: int
    name: str = Field(min_length=1, max_length=60)


class Locks(BaseModel):
    names: list[str]


def slicers():
    if sys.platform != "darwin":
        return []
    found = [s for s in SLICERS if any((root / f"{s}.app").exists() for root in (Path("/Applications"), Path.home() / "Applications"))]
    return [s.rpartition("/")[2] for s in found]


class App:
    def __init__(self, root: Path):
        self.library = Library(root)
        slug = self.library.load("current.json", "main")
        self.store = self.library.open(slug if slug in self.library.slugs() else "main")
        self.setup = {**printing.SETUP, **self.library.load("printer.json", {})}
        self.kernel = Kernel(self.library.root / "exports")
        self.bench = Kernel(self.library.root / "exports", timeout=30)  # slow checks run here, so sliders stay quick
        self.agent = Agent(self)
        self.listeners: set[asyncio.Queue] = set()
        self.edit_lock = asyncio.Lock()
        self.point_kernels()

    def point_kernels(self):
        self.kernel.imports = self.bench.imports = str(self.store.imports)

    def broadcast(self, kind, **data):
        for q in self.listeners:
            q.put_nowait(json.dumps({"type": kind, **data}))

    def save_setup(self, changes):
        self.setup.update(changes)
        self.library.save("printer.json", self.setup)
        self.broadcast("setup", setup=self.setup)

    async def record_build(self, source, *, kind, label, parent, amend=False, guard=None, **extra):
        """Build source; if it works, add it to history and tell every open window."""
        result = await self.kernel.call("build", source=source)
        if not result["ok"]:
            return False, None, result
        if guard and (why := guard(result)):
            return False, None, {"ok": False, "error": why}
        if parent and not amend and source == self.store.source(parent):
            return True, self.store.get(parent), result
        thumb = await self.kernel.call("render", source=source, views=["iso"], size=[160, 120])
        if not thumb["ok"]:
            return False, None, thumb
        version = self.store.add(source, result, thumb["png"], kind=kind, label=label, parent=parent, amend=amend, **extra)
        if self.store.about["name"] == UNNAMED and result["parts"]:
            self.rename(result["parts"][0]["name"] if len(result["parts"]) == 1 else label)
        self.broadcast("version", version=version)
        return True, version, result

    def rename(self, name):
        self.store.about["name"] = name
        self.store.save("about")
        self.broadcast("name", name=name)

    async def start(self):
        if not self.store.versions:
            ok, _, result = await self.record_build(STARTER, kind="start", label="Bearing block", parent=None)
            if not ok:
                raise RuntimeError(result["error"])
        if not self.store.model.exists():
            self.store.model.write_text(self.store.source(self.store.latest["id"]), encoding="utf-8")

    def open(self, store):
        self.store = store
        self.library.save("current.json", store.slug)
        self.point_kernels()
        self.agent.queue.put_nowait(None)  # the next message starts or resumes that part's own conversation
        self.broadcast("reload")

    async def test_ranges(self, source, progress=None):
        """Build at several values of each parameter, one parameter at a time."""
        base = await self.bench.call("build", source=source)
        if not base["ok"]:
            raise HTTPException(422, base["error"])
        plan = [(p["name"], v) for p in base["params"] for v in _samples(p)]
        out, deadline = {}, time.time() + 120
        for i, (name, value) in enumerate(plan):
            if time.time() > deadline:
                break
            try:
                r = await self.bench.call("build", source=set_params(source, {name: value}))
                new = [w for w in r.get("warnings", []) if w not in base["warnings"]]
                error = r["error"].split("\n")[0] if not r["ok"] else new[0] if new else None
            except SourceError as exc:
                error = str(exc)
            out.setdefault(name, []).append({"value": value, "error": error})
            if progress:
                progress(i + 1, len(plan))
        return out


def _samples(p):
    if p["kind"] == "bool":
        return [not p["value"]]
    if p["kind"] == "choice":
        return [c for c in p["choices"] if c != p["value"]][:8]
    if p["min"] is None or p["max"] is None or p["max"] <= p["min"]:
        return []
    return _spread(p, 7)


def _spread(p, n):
    lo, hi = p["min"], p["max"]
    step = p["step"] or (1 if p["kind"] == "int" else (hi - lo) / 200)
    values = {round(lo + round((hi - lo) * i / (n - 1) / step) * step, 6) for i in range(n)} | {lo, hi}
    values = sorted(v for v in values if lo <= v <= hi)
    return [int(v) for v in values] if p["kind"] == "int" else [float(v) for v in values]


def create_app(root: Path) -> FastAPI:
    core = App(root)
    kernel, bench, agent = core.kernel, core.bench, core.agent
    apps = slicers()

    @asynccontextmanager
    async def lifespan(_):
        await core.start()
        warm = core.store.source(core.store.latest["id"])
        tasks = [asyncio.create_task(t) for t in (
            agent.run(), kernel.call("build", source=warm), bench.call("build", source=warm))]
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(kernel.stop(), bench.stop())

    api = FastAPI(lifespan=lifespan)
    api.state.core = core

    @api.middleware("http")
    async def local_only(request: Request, call_next):
        # The app runs code, so other websites open in the browser must not reach it.
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if urlparse(f"//{host}").hostname not in ("localhost", "127.0.0.1") or (origin and urlparse(origin).netloc != host):
            return JSONResponse({"detail": "aicad only answers its own page"}, 403)
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-cache")
        return response

    def store_for(slug):
        try:
            return core.library.open(slug) if slug else core.store
        except KeyError:
            raise HTTPException(404, "There is no such part") from None

    def version(vid, store=None):
        try:
            return (store or core.store).get(vid)
        except KeyError:
            raise HTTPException(404, f"There is no version {vid}") from None

    def source_of(vid):
        version(vid)
        return core.store.source(vid)

    def not_busy():
        if agent.busy:
            raise HTTPException(409, "Claude is editing the model. Wait for it to finish, or stop it.")

    def with_values(base, values):
        source = source_of(base)
        try:
            return set_params(source, values)
        except SourceError as exc:
            raise HTTPException(422, str(exc)) from None

    def checked(result):
        if not result["ok"]:
            raise HTTPException(422, result["error"])
        return result

    def filename(vid, suffix):
        name = re.sub(r"[^A-Za-z0-9]+", "-", core.store.about["name"]).strip("-").lower() or "part"
        return f"{name}-v{vid}{suffix}"

    @api.get("/api/state")
    def state():
        s = core.store
        return dict(
            slug=s.slug, name=s.about["name"], versions=s.versions, chat=s.chat, busy=agent.busy, model=s.session["model"], models=MODELS,
            locks=s.session["locks"], brief=s.session["brief"], presets=s.presets, imports=s.imported(), setup=core.setup, slicers=apps)

    # ------------------------------------------------------------ projects

    @api.get("/api/parts")
    def parts():
        return core.library.list()

    @api.post("/api/parts")
    async def new_part():
        async with core.edit_lock:
            not_busy()
            result = checked(await kernel.call("build", source=BLANK))
            thumb = checked(await kernel.call("render", source=BLANK, views=["iso"], size=[160, 120]))
            store = core.library.create()
            store.session["model"] = core.store.session["model"]
            store.add(BLANK, result, thumb["png"], kind="start", label="New part", parent=None)
            store.model.write_text(BLANK, encoding="utf-8")
            store.save("session", "about")
            core.open(store)
            return {}

    @api.post("/api/parts/{slug}/open")
    async def open_part(slug: str):
        async with core.edit_lock:
            not_busy()
            core.open(store_for(slug))
            return {}

    @api.post("/api/name")
    def name(body: Text):
        if not body.text.strip():
            raise HTTPException(422, "Give the part a name")
        core.rename(body.text.strip()[:80])
        return {}

    # ------------------------------------------------------------- versions

    @api.get("/api/versions/{vid}/{what}")
    def version_file(vid: int, what: str, p: str | None = None):
        store = store_for(p)
        version(vid, store)
        names = {"mesh": ("mesh.json", "application/json"), "thumb": ("thumb.png", "image/png"), "source": ("model.py", "text/plain")}
        if what not in names:
            raise HTTPException(404)
        return FileResponse(store.file(vid, names[what][0]), media_type=names[what][1])

    @api.post("/api/versions/{vid}/star")
    def star(vid: int, body: Text):
        v = version(vid)
        v["star"] = body.text.strip()[:60]
        core.store.save("versions")
        core.broadcast("update", version=v)
        return v

    @api.post("/api/preview")
    async def preview(edit: Edit):
        return checked(await kernel.call("build", source=with_values(edit.base, edit.values)))

    async def change(base_id, values, label=None):
        """Record new parameter values as a version. Call with edit_lock held."""
        not_busy()
        source = with_values(base_id, values)
        base = version(base_id)
        if source == core.store.source(base_id):
            return base
        specs = {p["name"]: p for p in base["params"]}
        names = sorted(n for n in values if n in specs and specs[n]["value"] != values[n]) or sorted(values)
        amend = (
            not label and base is core.store.latest and base["kind"] == "param" and base.get("changed") == names
            and not base.get("star") and time.time() - base["time"] < MERGE_SECONDS
        )
        before = base["before"] if amend else {n: specs[n]["value"] for n in names if n in specs}
        text = label or ", ".join(f"{n} {_show(before.get(n))} to {_show(values[n])}" for n in names)
        ok, new, result = await core.record_build(
            source, kind="param", label=text, parent=base["parent"] if amend else base_id, amend=amend,
            changed=None if label else names, before=before)
        checked(result)
        core.store.model.write_text(source, encoding="utf-8")
        return new

    @api.post("/api/params")
    async def params(edit: Edit):
        async with core.edit_lock:
            return await change(edit.base, edit.values, edit.label)

    @api.post("/api/code")
    async def code(body: Code):
        async with core.edit_lock:
            not_busy()
            version(body.base)
            ok, new, result = await core.record_build(body.source, kind="code", label="Edit code", parent=body.base)
            checked(result)
            core.store.model.write_text(body.source, encoding="utf-8")
            return new

    # ------------------------------------------------------ parameter tools

    @api.post("/api/ranges/{vid}")
    async def ranges(vid: int):
        return await core.test_ranges(source_of(vid), lambda i, n: core.broadcast("ranges", version=vid, done=i, total=n))

    @api.post("/api/affects")
    async def affects(edit: Edit):
        return checked(await bench.call("affects", source=source_of(edit.base), other=with_values(edit.base, edit.values)))

    @api.post("/api/solve")
    async def solve(body: Solve):
        """Find the value of one parameter that brings a measurement to a target."""
        spec = next((p for p in version(body.base)["params"] if p["name"] == body.param), None)
        if not spec or spec["kind"] not in ("int", "float") or spec["min"] is None or spec["max"] is None:
            raise HTTPException(422, "Pick a number parameter that has limits")
        tried = {}

        async def measure(value):
            if value not in tried:
                r = await bench.call("build", source=with_values(body.base, {body.param: value}))
                tried[value] = _metric(r, body.metric, core.setup) if r["ok"] else None
            return tried[value]

        for v in _spread(spec, 7):
            await measure(v)
        for _ in range(9):  # narrow in wherever the target is crossed
            good = sorted((v, m) for v, m in tried.items() if m is not None)
            pair = next(((a, b) for a, b in zip(good, good[1:]) if (a[1] - body.target) * (b[1] - body.target) <= 0 and a[1] != b[1]), None)
            if not pair:
                break
            (v0, m0), (v1, m1) = pair
            guess = v0 + (v1 - v0) * min(0.9, max(0.1, (body.target - m0) / (m1 - m0)))
            guess = round(guess) if spec["kind"] == "int" else round(guess, 3)
            if guess in tried:
                break
            await measure(guess)
        good = {v: m for v, m in tried.items() if m is not None}
        if not good:
            raise HTTPException(422, "None of the values in this parameter's range build")
        best = min(good, key=lambda v: abs(good[v] - body.target))
        near = abs(good[best] - body.target) <= max(0.02 * abs(body.target), 0.05)
        return dict(value=best, reached=round(good[best], 2), near=near, low=round(min(good.values()), 2), high=round(max(good.values()), 2))

    @api.post("/api/locks")
    def locks(body: Locks):
        core.store.session["locks"] = body.names
        core.store.save("session")
        core.broadcast("locks", locks=body.names)
        return {}

    @api.post("/api/presets")
    def save_preset(body: Preset):
        core.store.presets[body.name.strip()] = {p["name"]: p["value"] for p in version(body.base)["params"]}
        core.store.save("presets")
        core.broadcast("presets", presets=core.store.presets)
        return {}

    @api.post("/api/presets/delete")
    def delete_preset(body: Text):
        core.store.presets.pop(body.text, None)
        core.store.save("presets")
        core.broadcast("presets", presets=core.store.presets)
        return {}

    @api.get("/api/batch/{vid}.zip")
    async def batch(vid: int):
        """A print-ready 3MF for every preset, with a list of what is in each."""
        specs = {p["name"] for p in version(vid)["params"]}
        if not core.store.presets:
            raise HTTPException(422, "Save a preset first")
        buf, rows = io.BytesIO(), []
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for i, (title, values) in enumerate(core.store.presets.items()):
                values = {k: v for k, v in values.items() if k in specs}
                path = kernel.export_dir / f"batch-{i}.3mf"
                src = with_values(vid, values)
                r = await bench.call("plate", source=src, setup=core.setup, path=str(path))
                built = await bench.call("build", source=src)
                stem = re.sub(r"[^\w -]+", "_", title)
                if r["ok"]:
                    z.write(path, f"{i + 1} {stem}.3mf")
                    path.unlink()
                rows.append({"preset": title, "result": "ok" if r["ok"] else r["error"].split("\n")[0],
                             "weight_g": round(_metric(built, "weight", core.setup), 1) if built["ok"] else "", **values})
            table = io.StringIO()
            w = csv.DictWriter(table, list(dict.fromkeys(k for r in rows for k in r)))
            w.writeheader()
            w.writerows(rows)
            z.writestr("contents.csv", table.getvalue())
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{filename(vid, "-presets.zip")}"'})

    # ------------------------------------------------------------- printing

    @api.post("/api/setup")
    def setup(body: Setup):
        core.save_setup(body.model_dump(exclude_none=True))
        return core.setup

    @api.get("/api/check/{vid}")
    async def check(vid: int):
        return checked(await bench.call("check", source=source_of(vid), setup=core.setup))

    @api.get("/api/thickness/{vid}")
    async def thickness(vid: int):
        return checked(await bench.call("thickness", source=source_of(vid)))

    async def plate_file(vid, fmt):
        path = kernel.export_dir / filename(vid, f"-print.{fmt}")
        checked(await bench.call("plate", source=source_of(vid), setup=core.setup, path=str(path)))
        return path

    @api.get("/api/plate/{vid}.{fmt}")
    async def plate(vid: int, fmt: Literal["3mf", "stl"]):
        path = await plate_file(vid, fmt)
        return FileResponse(path, filename=path.name)

    @api.post("/api/slice")
    async def slice_(body: Slice):
        if body.app not in apps:
            raise HTTPException(422, "That slicer isn't installed")
        path = await plate_file(body.base, "3mf")
        done = await asyncio.to_thread(subprocess.run, ["open", "-a", body.app, str(path)], capture_output=True, text=True)
        if done.returncode:
            raise HTTPException(422, f"{body.app} didn't open. {done.stderr.strip()}")
        return {}

    @api.get("/api/coupon.3mf")
    async def coupon(d: float = 8):
        if not 3 <= d <= 40:
            raise HTTPException(422, "Choose a pin between 3 and 40 mm")
        path = kernel.export_dir / f"fit-test-{d:g}mm.3mf"
        checked(await bench.call("coupon", diameter=d, steps=[0.1, 0.2, 0.3, 0.4, 0.5, 0.6], path=str(path)))
        return FileResponse(path, filename=path.name)

    # ------------------------------------------- measuring, comparing, export

    @api.post("/api/measure")
    async def measure(body: Measure):
        return checked(await kernel.call("measure", source=source_of(body.base), a=body.a.model_dump(), b=body.b.model_dump()))

    @api.get("/api/diff")
    async def diff(a: int, b: int):
        return checked(await bench.call("diff", a=source_of(a), b=source_of(b)))

    @api.get("/api/export/{vid}.{fmt}")
    async def export(vid: int, fmt: Literal["step", "stl", "3mf"]):
        path = kernel.export_dir / filename(vid, f".{fmt}")
        checked(await kernel.call("export", source=source_of(vid), format=fmt, path=str(path)))
        return FileResponse(path, filename=path.name)

    @api.get("/api/drawing/{vid}", response_class=HTMLResponse)
    async def drawing(vid: int):
        r = checked(await bench.call("drawing", source=source_of(vid)))
        v = version(vid)
        cells = [("Part", core.store.about["name"]), ("Version", f"{vid}, {v['label']}"), ("Material", core.setup["material"]),
                 ("Scale", r["scale"]), ("Units", "mm"), ("Date", time.strftime("%d %b %Y", time.localtime(v["time"])))]
        block = "".join(f"<div><small>{k}</small>{html.escape(str(t))}</div>" for k, t in cells)
        return (STATIC / "drawing.html").read_text(encoding="utf-8").replace("{{title}}", html.escape(core.store.about["name"])) \
            .replace("{{svg}}", r["svg"]).replace("{{block}}", block)

    @api.post("/api/import")
    async def import_step(request: Request, name: str):
        stem, suffix = Path(name).stem, Path(name).suffix.lower()
        if suffix not in (".step", ".stp"):
            raise HTTPException(422, "Only STEP files can be imported")
        data = await request.body()
        if len(data) > 60_000_000 or not data.lstrip().startswith(b"ISO-10303-21"):
            raise HTTPException(422, "That doesn't look like a STEP file under 60 MB")
        stem = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-") or "import"
        final, n = f"{stem}.step", 1
        while (core.store.imports / final).exists():
            n += 1
            final = f"{stem}-{n}.step"
        (core.store.imports / final).write_bytes(data)
        core.broadcast("imports", imports=core.store.imported())
        return {"name": final}

    # ----------------------------------------------------------------- chat

    @api.post("/api/chat")
    async def chat(body: Chat):
        async with core.edit_lock:
            store = core.store
            version(body.base)
            if not body.text.strip():
                raise HTTPException(422, "Write a message first")
            if any(not u.startswith(("data:image/png;", "data:image/jpeg;", "data:image/webp;", "data:image/gif;")) for u in body.images):
                raise HTTPException(422, "Attach PNG, JPEG, WebP or GIF images")
            item = dict(id=uuid.uuid4().hex, role="user", text=body.text.strip(), refs=body.refs, images=body.images,
                        base=body.base, time=time.time(), variants=body.variants, state="waiting" if agent.busy else None)
            job = {**body.model_dump(), "item": item}
            store.chat.append(item)
            store.save("chat")
            if agent.busy:
                agent.waiting.append(job)
            else:
                store.model.write_text(store.source(body.base), encoding="utf-8")
                agent.submit(job)
            core.broadcast("chat", item=item)
            core.broadcast("busy", busy=True)
            return {}

    @api.post("/api/unsend")
    def unsend(body: Text):
        agent.cancel_waiting(body.text)
        core.store.save("chat")
        return {}

    @api.post("/api/stop")
    async def stop():
        await agent.stop()
        return {}

    @api.post("/api/brief")
    def brief(body: Text):
        core.store.session["brief"] = body.text
        core.store.save("session")
        return {}

    @api.post("/api/model")
    def model(body: Text):
        if body.text not in MODELS:
            raise HTTPException(422, f"Choose one of {', '.join(MODELS)}")
        core.store.session["model"] = body.text
        core.store.save("session")
        return {}

    @api.get("/api/events")
    async def events():
        queue = asyncio.Queue()
        core.listeners.add(queue)

        async def stream():
            try:
                yield ": hello\n\n"
                while True:
                    try:
                        yield f"data: {await asyncio.wait_for(queue.get(), 15)}\n\n"
                    except TimeoutError:
                        yield ": still here\n\n"
            finally:
                core.listeners.discard(queue)

        return StreamingResponse(stream(), media_type="text/event-stream")

    api.mount("/", StaticFiles(directory=STATIC, html=True))
    return api


def _metric(build, metric, setup):
    parts = [p for p in build["parts"] if not p["reference"]]
    if metric == "weight":
        return sum(printing.grams(p["volume"], p["area"], setup) for p in parts)
    if metric == "volume":
        return build["volume"] / 1000
    return build["bbox"]["size"]["xyz".index(metric)] if build["bbox"] else None


def _show(value):
    if isinstance(value, bool):
        return "on" if value else "off"
    return f"{value:g}" if isinstance(value, (int, float)) else str(value)


def _claim(root: Path):
    """Keep a second copy of the app off the same folder: they would overwrite each other's history."""
    root.mkdir(parents=True, exist_ok=True)
    lock = open(root / ".lock", "w")  # noqa: SIM115 - held open for as long as the app runs
    if fcntl:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            return None
    return lock


def _port_free(port):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


class Server(uvicorn.Server):
    """Opens the browser once the app can answer."""

    page = None

    async def startup(self, sockets=None):
        await super().startup(sockets)
        if self.started and self.page:
            await asyncio.to_thread(webbrowser.open, self.page)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="aicad", description="Design 3D-printable parts by chatting with Claude.")
    parser.add_argument("--project", type=Path, default=os.environ.get("AICAD_PROJECT", "project"), help="folder for your parts and their history (default: ./project)")
    parser.add_argument("--port", type=int, default=os.environ.get("AICAD_PORT", 8420), help="default: 8420")
    parser.add_argument("--no-browser", action="store_true", default=bool(os.environ.get("AICAD_NO_BROWSER")), help="don't open the page")
    parser.add_argument("--version", action="version", version=f"aicad {importlib.metadata.version('aicad')}")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    if not _port_free(args.port):
        sys.exit(f"Port {args.port} is in use. aicad may already be running at http://localhost:{args.port}. Use --port to pick another.")
    lock = _claim(args.project)
    if not lock:
        sys.exit(f"Another aicad is using {args.project.resolve()}. Stop it first, or use --project to pick another folder.")
    if not sandboxed():
        logging.getLogger("aicad").warning("Models run without a sandbox on this system. Only open models you trust.")

    url = f"http://localhost:{args.port}"
    print(f"aicad is starting at {url}  (project folder: {args.project.resolve()})")
    server = Server(uvicorn.Config(create_app(args.project), host="127.0.0.1", port=args.port, log_level="warning", timeout_graceful_shutdown=1))
    server.page = None if args.no_browser else url
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    finally:
        lock.close()


if __name__ == "__main__":
    main()
