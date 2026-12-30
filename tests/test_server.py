import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from aicad.server import create_app
from aicad.templates import STARTER


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as c:
        c.act = lambda path, **body: c.post(f"/api/{path}", json=body)
        yield c


def test_history_params_and_branching(client):
    post = client.act
    a = post("params", base=1, values={"Shaft height": 36}).json()
    b = post("params", base=2, values={"Shaft height": 40}).json()
    assert (a["id"], b["id"], b["rev"], b["label"]) == (2, 2, 1, "Shaft height 28 to 40")  # merged
    c = post("params", base=1, values={"Stiffening ribs": False}).json()
    assert (c["id"], c["parent"]) == (3, 1)  # branching keeps version 2
    assert 'param("Shaft height", 40' in client.get("/api/versions/2/source").text
    assert post("params", base=3, values={"Stiffening ribs": False}).json()["id"] == 3  # no change, no version
    bad = post("code", base=3, source=STARTER + "\n1/0")
    assert bad.status_code == 422 and "ZeroDivisionError" in bad.json()["detail"]
    assert post("params", base=1, values={"Nope": 1}).status_code == 422
    assert post("params", base=99, values={}).status_code == 404
    assert post("versions/2/star", text="Sent to print").json()["star"] == "Sent to print"


def test_projects_are_separate(client):
    post = client.act
    client.post("/api/import?name=My motor.step", content=client.get("/api/export/1.step").content)
    assert client.get("/api/state").json()["imports"] == ["My-motor.step"]
    assert client.post("/api/import?name=x.step", content=b"nope").status_code == 422
    post("parts")
    s = client.get("/api/state").json()
    assert (s["name"], len(s["versions"]), s["imports"]) == ("Untitled part", 1, [])
    assert client.get("/api/export/1.step").status_code == 422  # nothing in it yet
    post("code", base=1, source="from build123d import *\nfrom aicad import show\nshow(Box(1,2,3), 'Tiny')")
    assert client.get("/api/state").json()["name"] == "Tiny"
    assert [p["name"] for p in client.get("/api/parts").json()] == ["Tiny", "Bearing block"]
    assert client.get("/api/versions/1/thumb?p=main").content != client.get("/api/versions/1/thumb").content
    post("parts/main/open")
    assert client.get("/api/state").json()["name"] == "Bearing block"
    assert post("parts/..%2Fx/open").status_code in (404, 405)
    used = post("code", base=1, source="from aicad import show, load_step\nshow(load_step('My-motor.step'), 'Motor', reference=True)")
    assert used.status_code == 200 and used.json()["parts"][0]["reference"]


def test_parameter_tools(client):
    post = client.act
    r = post("ranges/1").json()
    assert [t["value"] for t in r["Stiffening ribs"]] == [False] and len(r["Shaft height"]) >= 7
    assert not [t for tests in r.values() for t in tests if t["error"]], r
    s = post("solve", base=1, param="Shaft height", metric="z", target=70).json()
    assert s["near"] and abs(s["reached"] - 70) < 0.1 and abs(s["value"] - 53) < 0.1
    far = post("solve", base=1, param="Shaft height", metric="z", target=900).json()
    assert not far["near"] and far["value"] == 70
    post("presets", base=1, name="Small")
    v = post("params", base=1, values={"Bearing": "6202", "Shaft height": 40}, label="Preset Large").json()
    post("presets", base=v["id"], name="Large")
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/api/batch/{v['id']}.zip").content))
    assert z.namelist() == ["1 Small.3mf", "2 Large.3mf", "contents.csv"]
    assert "Large,ok" in z.read("contents.csv").decode()


def test_printing_routes(client):
    before = client.get("/api/check/1").json()
    client.act("setup", material="ABS", infill=60)
    after = client.get("/api/check/1").json()
    assert after["grams"] > before["grams"]
    assert client.act("setup", material="WOOD").status_code == 422
    for url in ("plate/1.3mf", "plate/1.stl", "coupon.3mf?d=6", "thickness/1", "drawing/1", "export/1.stl", "export/1.3mf"):
        r = client.get(f"/api/{url}")
        assert r.status_code == 200 and len(r.content) > 1000, url
    assert client.act("slice", base=1, app="Finder").status_code == 422


def test_other_sites_are_refused(client):
    assert client.post("/api/stop", headers={"origin": "http://evil.example"}).status_code == 403
    assert client.get("/api/state", headers={"host": "evil.example"}).status_code == 403
    assert client.post("/api/stop", headers={"origin": "http://localhost"}).status_code == 200


def test_state_survives_restart(tmp_path):
    for expected in (1, 2):
        with TestClient(create_app(tmp_path), base_url="http://localhost") as c:
            assert len(c.get("/api/state").json()["versions"]) == expected
            c.post("/api/params", json={"base": 1, "values": {"Bearing": "6001"}})
