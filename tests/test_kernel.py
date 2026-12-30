import asyncio
import base64
import sys
from pathlib import Path

import pytest

from aicad.kernel import Kernel
from aicad.source import SourceError, set_params
from aicad.templates import BLANK, STARTER

HEAD = "from build123d import *\nfrom aicad import param, show\n"


def run(tmp_path, *calls, timeout=60):
    async def go():
        k = Kernel(tmp_path, timeout)
        try:
            return [await k.call(op, **kw) for op, kw in calls]
        finally:
            await k.stop()
    return asyncio.run(go())


def test_set_params_only_touches_the_value():
    src = 'a = param("Ø hole", -2.5, min=-3)  # -2.5\nb = param("On", default=True)\n'
    assert set_params(src, {"Ø hole": 4, "On": False}) == 'a = param("Ø hole", 4, min=-3)  # -2.5\nb = param("On", default=False)\n'
    with pytest.raises(SourceError):
        set_params(src, {"Missing": 1})


def test_starter_across_its_parameters(tmp_path):
    variants = [{}, {"Bearing": "6202", "Shaft height": 40.0}, {"Stiffening ribs": False}, {"Foot length": 14.0, "Housing wall": 3.0}]
    rs = run(tmp_path, *[("build", dict(source=set_params(STARTER, v))) for v in variants], ("build", dict(source=BLANK)),
             ("diff", dict(a=STARTER, b=set_params(STARTER, {"Housing depth": 24.0}))),
             *[("export", dict(source=STARTER, format=f, path=str(tmp_path / f"m.{f}"))) for f in ("step", "stl", "3mf")],
             ("render", dict(source=STARTER, views=["iso", "front", "top", "right"])))
    for r in rs:
        assert r["ok"], r.get("error")
    for r in rs[:4]:
        assert r["warnings"] == [] and r["parts"][0]["solids"] == 1
    assert rs[4]["mesh"] == []
    assert rs[5]["addedVolume"] > 0
    assert all((tmp_path / f"m.{f}").stat().st_size > 1000 for f in ("step", "stl", "3mf"))
    Path(tmp_path / "sheet.png").write_bytes(base64.b64decode(rs[-1]["png"]))


def test_diff_volumes_and_multiple_parts(tmp_path):
    a = HEAD + "show(Box(10,10,10),'A')\nshow(Pos(30,0,0)*Box(5,5,5),'B')"
    b = HEAD + "show(Box(10,10,10)-Cylinder(2,20)+Pos(0,0,10)*Box(4,4,10),'A')"
    d, same = run(tmp_path, ("diff", dict(a=a, b=b)), ("diff", dict(a=a, b=a)))
    assert d["ok"], d
    assert d["removedVolume"] > 125 and d["addedVolume"] > 100
    assert same["added"] == same["removed"] == []


def test_splitting_a_part_is_not_a_change(tmp_path):
    whole = HEAD + "show(Box(10,10,10),'Body')"
    split = HEAD + "h = Box(10,10,5)\nshow(Pos(0,0,-2.5)*h,'Base')\nshow(Pos(0,0,2.5)*h,'Cap')"
    d, = run(tmp_path, ("diff", dict(a=whole, b=split)))
    assert d["ok"] and d["added"] == d["removed"] == []


def test_errors_hangs_and_crashes_recover(tmp_path):
    good = ("build", dict(source=HEAD + "show(Box(1,1,1))"))
    rs = run(tmp_path,
             ("build", dict(source=HEAD + "x = 1\nshow(fillet(Box(1,1,1).edges(), 9))")), good,
             ("build", dict(source="while True: pass")), good,
             ("build", dict(source="import os; os._exit(3)")), good, timeout=8)
    assert not rs[0]["ok"] and "line 4" in rs[0]["error"]
    assert "8 seconds" in rs[2]["error"] and "crashed" in rs[4]["error"]
    assert rs[1]["ok"] and rs[3]["ok"] and rs[5]["ok"]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox")
def test_model_cannot_write_or_connect(tmp_path):
    out = tmp_path / "out"
    w, n = run(out, ("build", dict(source=f"open({str(tmp_path / 'x')!r}, 'w')")),
               ("build", dict(source="import socket; socket.create_connection(('127.0.0.1', 80), 2)")))
    assert "not permitted" in w["error"] and "not permitted" in n["error"]


def test_inspect_and_help(tmp_path):
    i, h, bad = run(tmp_path, ("inspect", dict(source=STARTER, code="len(block.faces())")),
                    ("help", dict(name="CounterBoreHole")), ("help", dict(name="Nope")))
    assert int(i["text"]) > 10 and "radius" in h["text"] and "no Nope" in bad["text"]
