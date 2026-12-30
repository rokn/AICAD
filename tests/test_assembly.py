from types import SimpleNamespace

from test_kernel import run

from aicad.agent import GUIDE, SYSTEM, Agent
from aicad.printing import SETUP
from aicad.store import Store

HEAD = "from build123d import *\nfrom aicad import show, assemble\n"
BOX = HEAD + """show(Pos(0,0,10)*Box(30,30,20) - Pos(0,0,12)*Box(26,26,20), "Box")
show(Pos(0,0,10)*Box(10,10,10), "Core")
show(Pos(0,0,21)*Box(30,30,2), "Lid")
"""


def test_steps_and_what_blocks_them(tmp_path):
    good = BOX + "assemble('Core', (0,0,40), 'Drop it in')\nassemble('Lid', Vector(0,0,40))"
    side = BOX + "assemble('Core', (40,0,0))\nassemble('Lid', (0,0,40))"
    late = BOX + "assemble('Lid', (0,0,40))\nassemble('Core', (0,0,40))"
    sub = BOX + "assemble('Lid', (0,0,40))\nassemble(['Core', 'Lid'], (0,0,60))"
    check = lambda s: ("check", dict(source=s, setup=SETUP))
    built, *rs = run(tmp_path, ("build", dict(source=good)), *map(check, (good, side, late, sub)))
    assert built["steps"][0] == dict(parts=["Core"], start=[0, 0, 40], note="Drop it in")
    assert all(r["ok"] for r in rs), rs
    hits = [[i["title"] for i in r["issues"] if "Assembly" in i["title"]] for r in rs]
    assert hits == [[], ["Assembly step 1 runs into Box"], ["Assembly step 2 runs into Lid"], []]


def test_bad_steps_are_refused(tmp_path):
    a, b = run(tmp_path, ("build", dict(source=BOX + "assemble('Cap', (0,0,9))")), ("build", dict(source=BOX + "assemble('Lid', (0,0,0))")))
    assert "Cap" in a["error"] and "needs a start" in b["error"]


def test_older_conversations_get_new_instructions_once(tmp_path):
    store = Store(tmp_path, "main")
    store.model.write_text("")
    store.versions = [dict(id=1, label="Start")]
    agent = Agent(SimpleNamespace(store=store, setup=SETUP))
    job = dict(base=1, variants=0, refs=[], images=[], text="Hi")
    told = lambda: SYSTEM in agent._prompt(job)[0]["text"]
    assert not told()  # a new conversation has them already
    store.session["id"] = "old"
    assert told()
    store.session["guide"] = GUIDE
    assert not told()
