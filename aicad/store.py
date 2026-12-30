"""Projects on disk: working copy, automatic history and chat log for each part."""

import base64
import json
import re
import time
from pathlib import Path

UNNAMED = "Untitled part"


def _write(path: Path, text: str):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


class Store:
    def __init__(self, root: Path, slug: str):
        self.root = root.resolve()
        self.slug = slug
        self.work = self.root / "work"  # Claude's working directory
        self.history = self.root / "history"
        self.imports = self.root / "imports"  # STEP files to design around
        for d in (self.work, self.history, self.imports):
            d.mkdir(parents=True, exist_ok=True)
        self.model = self.work / "model.py"
        self.versions = self._load("versions.json", [])
        self.chat = self._load("chat.json", [])
        self.session = {"id": None, "seen": None, "model": "opus", "locks": [], "brief": "", **self._load("session.json", {})}
        self.presets = self._load("presets.json", {})  # name -> {parameter: value}
        self.about = self._load("about.json", {})
        if "name" not in self.about:
            parts = self.versions[-1]["parts"] if self.versions else []
            self.about["name"] = parts[0]["name"] if parts else UNNAMED

    def _load(self, name, default):
        path = self.root / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

    def save(self, *names):
        for name in names:
            _write(self.root / f"{name}.json", json.dumps(getattr(self, name), indent=1))

    # Versions are numbered 1..n and only ever appended (see `amend`).
    def get(self, vid: int) -> dict:
        if not 1 <= vid <= len(self.versions):
            raise KeyError(vid)
        return self.versions[vid - 1]

    @property
    def latest(self) -> dict:
        return self.versions[-1]

    def file(self, vid: int, name: str) -> Path:
        return self.history / f"{vid:04d}" / name

    def source(self, vid: int) -> str:
        self.get(vid)
        return self.file(vid, "model.py").read_text(encoding="utf-8")

    def add(self, source, build, thumb, *, kind, label, parent, amend=False, **extra) -> dict:
        """Record a successful build. `amend` replaces the latest version in place."""
        vid = len(self.versions) if amend else len(self.versions) + 1
        rev = self.latest["rev"] + 1 if amend else 0
        meta = dict(
            id=vid, rev=rev, kind=kind, label=label, parent=parent, time=time.time(),
            **{k: build[k] for k in ("params", "parts", "bbox", "volume", "warnings", "ms", "hardware", "steps")}, **extra,
        )
        folder = self.history / f"{vid:04d}"
        folder.mkdir(exist_ok=True)
        _write(folder / "model.py", source)
        _write(folder / "mesh.json", json.dumps(build["mesh"]))
        (folder / "thumb.png").write_bytes(base64.b64decode(thumb))
        if amend:
            self.versions[-1] = meta
        else:
            self.versions.append(meta)
        self.save("versions")
        return meta

    def imported(self) -> list[str]:
        return sorted(p.name for p in self.imports.iterdir() if p.suffix.lower() in (".step", ".stp"))


class Library:
    """All projects under one folder. The first one lives in the folder itself, later ones in parts/."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.stores: dict[str, Store] = {}

    def slugs(self):
        parts = self.root / "parts"
        return ["main", *sorted(p.name for p in parts.iterdir() if (p / "versions.json").exists())] if parts.exists() else ["main"]

    def open(self, slug: str) -> Store:
        if slug not in self.stores:
            if slug not in self.slugs():
                raise KeyError(slug)
            self.stores[slug] = Store(self.root if slug == "main" else self.root / "parts" / slug, slug)
        return self.stores[slug]

    def create(self) -> Store:
        used = [int(m[1]) for s in self.slugs() if (m := re.fullmatch(r"part-(\d+)", s))]
        slug = f"part-{max(used, default=1) + 1}"
        self.stores[slug] = Store(self.root / "parts" / slug, slug)
        return self.stores[slug]

    def list(self) -> list[dict]:
        out = []
        for slug in self.slugs():
            s = self.open(slug)
            if s.versions:
                last = s.latest
                out.append(dict(slug=slug, name=s.about["name"], versions=len(s.versions), last=last["id"], rev=last["rev"], time=last["time"]))
        return sorted(out, key=lambda p: -p["time"])

    # Settings shared by all projects: the open one, and the printer.
    def load(self, name, default):
        path = self.root / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

    def save(self, name, data):
        _write(self.root / name, json.dumps(data, indent=1))
