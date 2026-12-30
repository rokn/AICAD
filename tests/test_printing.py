from test_kernel import HEAD, run

from aicad import printing
from aicad.templates import STARTER

HW = "from build123d import *\nfrom aicad import param, show, hardware, load_step\n"
SETUP = printing.SETUP


def check(tmp_path, source, **setup):
    r, = run(tmp_path, ("check", dict(source=source, setup={**SETUP, **setup})))
    assert r["ok"], r["error"]
    return r


def titles(r):
    return [i["title"] for i in r["issues"]]


def test_finds_print_problems(tmp_path):
    calls = {
        "box": HEAD + "show(Pos(0,0,10)*Box(40,40,20),'Box')",
        "tee": HEAD + "show(Pos(0,0,10)*Box(10,40,20)+Pos(0,0,22)*Box(60,40,4),'Tee')",
        "thin": HEAD + "show(Pos(0,0,10)*Box(40,0.5,20)+Pos(0,0,1)*Box(40,20,2),'Fin')",
        "big": HEAD + "show(Box(400,20,20),'Beam')",
        "clash": HEAD + "show(Box(10,10,10),'A')\nshow(Pos(5,0,0)*Box(10,10,10),'B')\nshow(Pos(0,10.05,0)*Box(10,10,10),'C')",
    }
    rs = dict(zip(calls, run(tmp_path, *[("check", dict(source=s, setup={**SETUP, "orient": "modelled"})) for s in calls.values()],
                             ("check", dict(source=calls["tee"], setup=SETUP)))))
    auto = run(tmp_path, ("check", dict(source=calls["tee"], setup=SETUP)))[0]
    assert titles(rs["box"]) == []
    assert "Needs supports" in titles(rs["tee"]) and "Needs supports" not in titles(auto)
    assert auto["parts"][0]["label"] == "upside down"
    assert any(t.startswith("Walls down to 0.5") for t in titles(rs["thin"]))
    assert "Doesn't fit the bed" in titles(rs["big"])
    assert "Overlaps B" in titles(rs["clash"]) and "Tight fit with C" in titles(rs["clash"])
    box = rs["box"]  # 32 cm3, mostly infill
    assert 8 < box["grams"] < 25 and 0.3 < box["hours"] < 4


def test_plate_coupon_thickness_drawing(tmp_path):
    two = STARTER + "show(Pos(0,60,30)*Box(30,30,3),'Plate')\n"
    out = [str(tmp_path / n) for n in ("a.3mf", "a.stl", "c.3mf")]
    rs = run(tmp_path, ("plate", dict(source=two, setup=SETUP, path=out[0])), ("plate", dict(source=two, setup=SETUP, path=out[1])),
             ("coupon", dict(diameter=8, steps=[0.1, 0.2, 0.3, 0.4, 0.5], path=out[2])), ("thickness", dict(source=two)),
             ("drawing", dict(source=two)))
    for r in rs:
        assert r["ok"], r["error"]
    import build123d as bd
    laid = bd.Mesher().read(out[0])
    assert len(laid) == 2 and all(abs(s.bounding_box().min.Z) < 0.01 for s in laid)
    assert len(rs[3]["parts"]) == 2 and rs[4]["svg"].count("class=\"dim\"") == 3


def test_measure_and_affects(tmp_path):
    src = HEAD + "show(Pos(-10,0,0)*Box(4,4,4),'A')\nshow(Pos(10,0,0)*Cylinder(2,4)+Pos(20,0,0)*Cylinder(2,4),'B')"
    built, = run(tmp_path, ("build", dict(source=src)))
    a, b = built["mesh"]
    side = next(i for i, f in enumerate(a["faces"]) if f.get("normal") == [1, 0, 0])
    cyl = [i for i, f in enumerate(b["faces"]) if f["kind"] == "cylinder"]
    face = lambda part, i: dict(part=part, kind="face", index=i)
    m, c, aff = run(tmp_path, ("measure", dict(source=src, a=face(0, side), b=face(1, cyl[0]))),
                    ("measure", dict(source=src, a=face(1, cyl[0]), b=face(1, cyl[1]))),
                    ("affects", dict(source=src, other=src.replace("Box(4,4,4)", "Box(4,4,5)"))))
    assert m["distance"] in (16, 26) and c["centres"] == 10
    assert len(aff["parts"][0]) == 6 and aff["parts"][1] == []


def test_hardware_and_references(tmp_path):
    holes = "+".join(f"Pos({i * 20},0,5)*hardware.{h}" for i, h in enumerate(
        ['screw_hole("M3",20,"socket")', 'screw_hole("M4",20,"countersunk")', 'insert_hole("M3")', 'tap_hole("M3",8)', 'nut_trap("M3")',
         'bearing_seat("608")', "magnet_pocket(6,3)"]))
    src = HW + f"""show(Pos(60,0,0)*Box(160,30,10) - ({holes}), 'Body')
s = hardware.screw("M3", 12)
show([Pos(0,0,2)*s, Pos(20,0,2)*s], 'Screws', reference=True)
show([hardware.nut("M3"), hardware.insert("M3"), hardware.bearing("608"), hardware.magnet(6,3)], 'Bits')
"""
    r, = run(tmp_path, ("build", dict(source=src)))
    assert r["ok"], r["error"]
    assert {h["name"]: h["count"] for h in r["hardware"]}["M3 x 12 socket screw"] == 2 and len(r["hardware"]) == 5
    assert [p["reference"] for p in r["parts"]] == [False, True, True] and r["bbox"]["size"] == [160, 30, 10]


def test_import_step(tmp_path):
    import asyncio

    from aicad.kernel import Kernel

    async def go():
        k = Kernel(tmp_path)
        await k.call("export", source=HEAD + "show(Box(3,4,5))", format="step", path=str(tmp_path / "m.step"))
        k.imports = str(tmp_path)
        try:
            return [await k.call("build", source=HW + f"show(load_step('{n}'),'Motor',reference=True)") for n in ("m.step", "no.step")]
        finally:
            await k.stop()
    good, bad = asyncio.run(go())
    assert good["ok"] and good["bbox"]["size"] == [3, 4, 5] and "No imported file" in bad["error"]
