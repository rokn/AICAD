"""The Claude session that edits the model."""

import asyncio
import difflib
import hashlib
import logging
import time
import uuid

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    StreamEvent,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)

log = logging.getLogger("aicad")
MODELS = ["opus", "sonnet", "haiku"]

SYSTEM = """You are the CAD engineer inside aicad, a parametric modelling app built on build123d. \
The user sees a 3D viewer, sliders for the model's parameters, a history timeline and this chat. \
You change the part by editing model.py in the working directory, then calling the build tool.

How model.py works
- It starts with `from build123d import *` and `from aicad import param, show`.
- `param(name, default, min=, max=, step=, unit=, group=, choices=, help=)` returns its value and gives the user a \
control: numbers become sliders, bools switches, choices a menu, strings a text box. The first two arguments must be \
literals (`param("Wall", 2.4, ...)`), because the app rewrites that literal when the user moves a slider. Never call \
param() in a loop. Whole-number counts are ints; dimensions are floats.
- `show(shape, "Name", color="#rrggbb")` displays a part. Call it once per physical part, with distinct names, and \
position the parts as assembled. Colour is optional.
- `show(..., reference=True)` displays something to design around that is not printed, such as a screw, motor or board.
- `assemble("Lid", (0, 0, 40), "Press the lid on")` adds one step to the assembly animation and instructions the user sees. \
The part, or a list of parts that move together, slides in a straight line from that offset to where it is shown. Whenever \
there are two or more parts, add steps after the show() calls, in the real building order. Every part except the one you start \
with needs a step. Use the direction it can really go in, start it clear of the other parts, and derive the distance and \
direction from the model's variables so that sliders keep it right. Put a sub-assembly together first, then move all its parts \
as one step. A part that turns a corner gets one step per straight move. Include screws and other shown hardware. The note is a \
short instruction to the person building it. If no order works, the design can't be built: change it, or say so if that goes \
beyond the request. Import it with `from aicad import param, show, assemble`.
- `load_step("file.step")` returns a STEP file the user has attached. Show it as a reference.
- `hardware` has printed-part features and stand-ins, sizes M2 to M6. Holes start at the origin and go down -Z, so \
subtract Pos(x, y, top_z) * hardware.screw_hole("M3", depth, head=None|"socket"|"countersunk"), insert_hole("M3") for brass \
heat-set inserts, tap_hole("M3", depth) for screws that bite into plastic, nut_trap("M3"), bearing_seat("608"), \
magnet_pocket(6, 3). To show the bought part: screw("M3", 12), nut("M3"), insert("M3"), bearing("608"), magnet(6, 3). \
Hardware you show is counted into the user's shopping list, so show each piece that is needed. Import with \
`from aicad import param, show, hardware`. Prefer these over your own hole sizes.
- Units are millimetres, Z is up, and parts normally rest on Z=0.
- Only Python, build123d and numpy are available. There is no network or file access.

Everything is 3D printed on an FDM printer in PLA or ABS. The user's setup comes with each message. Design for it:
- Give each part a flat face to print on, and avoid overhangs beyond 45 degrees: use chamfers instead of fillets on \
downward edges, teardrop or flat-topped shapes for large horizontal holes, and split a part when that removes supports.
- Walls at least 3 line widths (1.2 mm on a 0.4 nozzle), and preferably multiples of it. Load should not pull layers apart.
- Leave the user's clearance on every side between parts that move or slide. Press fits need about half. Holes print \
0.1 to 0.2 mm small. Snap-fit arms should print lying flat, and be longer and thicker in PLA, which is brittle, than in ABS.
- ABS shrinks and warps: round the corners on the bed, avoid big solid masses and keep walls even. PLA softens near 55 C, so \
say so if a part will get hot or sit in a car. Prefer screws or heat-set inserts over printed threads below M8.
build returns a print check. Fix real problems it finds; it is a rule of thumb, so ignore false alarms.

How to work
1. Read model.py if you have not seen its current state. The user can change it between messages; you are told when.
2. Edit it. Keep edits focused, and keep existing parameter names and values unless asked to change them. The user \
chose those values. Expose the dimensions someone would want to adjust, with sensible limits and groups, and derive the rest.
3. Call build with a short imperative label, such as "Add cable slot". A successful build becomes a history entry and \
updates the viewer immediately. It returns measurements and rendered views. Look at them critically: is the feature in \
the right place, the right size, attached, and not breaking something else? Use look for other angles.
4. If the build fails, fix it and build again. Never finish with a model that does not build.
For larger jobs, build in a few meaningful steps so the user can scrub through them.

Good practice
- Geometry must survive the whole range of every slider. Clamp dependent fillets and offsets with min()/max().
- Prefer the algebra mode (Pos * Box, +, -) unless builder mode is clearly simpler. Select edges by geometry \
(filter_by, group_by, sort_by, position), never by list index. Fillet last, and cut through-holes slightly over-long.
- This is a recent build123d release. If you are unsure of a signature, use api_help instead of guessing. Use inspect_model to \
query geometry, such as finding the right edges.
- read_version shows any earlier version's code and picture. Use it when the user mentions a version, or wants to combine some.
- Some parameters may be locked. Keep them, with the same names and values: build refuses otherwise. If the request can't \
be met without changing one, say so.
- If the user reports how a print turned out, find the cause, fix the model, and use save_print_result if it shows their \
printer needs a different clearance.
- When the user has pointed at faces or edges, you get their type, size and position. "This" or "here" means those.

Replies are shown in a narrow panel. After building, say what changed and any choice they should know about in one to \
three short sentences. No code, headings or lists of steps unless asked. If they only ask a question, answer it \
without editing. If a request is ambiguous, pick the sensible reading, build it and say what you assumed."""

GUIDE = hashlib.sha256(SYSTEM.encode()).hexdigest()[:12]


class Agent:
    """Runs one turn at a time. `app` provides the store, kernel, broadcast and record_build."""

    def __init__(self, app):
        self.app = app
        self.client = None
        self.queue = asyncio.Queue()
        self.busy = False
        self.stopping = False
        self.item = None
        self.camera = None
        self.head = None
        self.variants = 0
        self.waiting = []  # messages sent while a turn is running

    # ------------------------------------------------------------- tools

    def _tools(self):
        text = lambda s, error=False: {"content": [{"type": "text", "text": s}], "is_error": error}

        def image(png):
            return {"type": "image", "data": png, "mimeType": "image/png"}

        def source():
            return self.app.store.model.read_text(encoding="utf-8")

        @tool("build", "Build model.py, show it to the user and record it in history. Returns measurements and four views.",
              {"type": "object", "properties": {"label": {"type": "string", "description":
               "What this step did, 2 to 5 words, imperative, sentence case. Shown on the timeline."}}, "required": ["label"]})
        async def build(args):
            code = source()
            ok, version, result = await self.app.record_build(
                code, kind="claude", label=args["label"], parent=self.head, guard=self._locked)
            if not ok:
                return text(f"Build failed, so nothing changed for the user.\n{result['error']}", True)
            self._made(version)
            if self.variants:
                self.app.store.model.write_text(self.app.store.source(self.head), encoding="utf-8")
            else:
                self.head = version["id"]
            lines = [f"Built as version {version['id']}. Overall size {result['bbox']['size'] if result['bbox'] else 'none'} mm."]
            lines += [f"- {p['name']}: volume {p['volume']} mm3, {p['solids']} solid(s)" for p in result["parts"]]
            lines += [f"Warning: {w}" for w in result["warnings"]]
            if result["printed"]:
                lines.append("Printed:\n" + result["printed"])
            if result["bbox"]:
                r = await self.app.bench.call("check", source=code, setup=self.app.setup)
                if r["ok"]:
                    lines += [f"{p['name']} prints {p['label']}, about {p['grams']:g} g." for p in r["parts"]]
                    lines += [f"Print check, {i['level']}: {i['part']}: {i['title']}. {i['detail']}" for i in r["issues"]]
            still = [p["name"] for p in result["parts"] if not any(p["name"] in s["parts"] for s in result["steps"])]
            if len(result["parts"]) > 1 and len(still) > 1:
                lines.append(f"No assembly step yet for: {', '.join(still)}. Only the part you start with can go without.")
            if self.variants:
                lines.append("model.py is back to the starting version. Read it again before editing it for the next alternative.")
            content = text("\n".join(lines))
            if result["parts"]:
                r = await self.app.kernel.call("render", source=code, views=["iso", "back", "front", "top"])
                if r["ok"]:
                    content["content"].append(image(r["png"]))
            return content

        @tool("look", "Render the current model.py from chosen angles, larger than build does. Does not record anything. "
              "'user' is the angle the user is looking from.",
              {"type": "object", "properties": {"views": {"type": "array", "minItems": 1, "maxItems": 4, "items": {
                  "enum": ["user", "iso", "back", "front", "rear", "left", "right", "top", "bottom"]}}}, "required": ["views"]})
        async def look(args):
            r = await self.app.kernel.call("render", source=source(), views=args["views"], user=self.camera, size=[720, 540])
            return {"content": [image(r["png"])]} if r["ok"] else text(r["error"], True)

        @tool("inspect_model", "Run a Python expression or snippet with every variable of the built model.py in scope, and "
              "return its value or what it prints. For measuring and for finding faces and edges. Cannot change the model.",
              {"code": str})
        async def inspect_model(args):
            r = await self.app.kernel.call("inspect", source=source(), code=args["code"])
            return text(r["text"] if r["ok"] else r["error"], not r["ok"])

        @tool("api_help", "Signature and documentation for a build123d name, such as 'Hole' or 'ShapeList.group_by'.", {"name": str})
        async def api_help(args):
            r = await self.app.kernel.call("help", name=args["name"])
            return text(r["text"] if r["ok"] else r["error"], not r["ok"])

        @tool("read_version", "The code and a picture of an earlier version from the timeline.", {"version": int})
        async def read_version(args):
            try:
                code = self.app.store.source(args["version"])
            except KeyError:
                return text(f"There is no version {args['version']}", True)
            content = text(code)
            r = await self.app.kernel.call("render", source=code, views=["iso", "back"])
            if r["ok"]:
                content["content"].append(image(r["png"]))
            return content

        @tool("test_ranges", "Build the current model.py across the range of every parameter (one at a time) and list the values "
              "that fail or break it apart. Takes a while. Use it when asked to make a model robust.", {"type": "object", "properties": {}})
        async def test_ranges(args):
            r = await self.app.test_ranges(source())
            bad = [f"{name} = {t['value']}: {t['error']}" for name, tests in r.items() for t in tests if t["error"]]
            return text("\n".join(bad) or f"All {sum(len(t) for t in r.values())} tested values build.")

        @tool("save_print_result", "Update the user's printer settings after they report a print: the clearance per side in mm "
              "that sliding parts need on their printer. Tell them you changed it.", {"clearance": float})
        async def save_print_result(args):
            if not 0.03 <= args["clearance"] <= 1:
                return text("Clearance must be between 0.03 and 1 mm", True)
            self.app.save_setup({"clearance": round(args["clearance"], 3)})
            return text("Saved")

        return [build, look, inspect_model, api_help, read_version, test_ranges, save_print_result]

    def _made(self, version):
        if self.item:
            block = {"type": "version", "id": version["id"], "label": version["label"]}
            if self.variants:
                block["variant"] = True
            self.item["blocks"].append(block)
            self._push()

    def _locked(self, result):
        """Why a build breaks the user's locked parameters, if it does."""
        locks = self.app.store.session["locks"]
        if not locks or not self.head:
            return None
        before = {p["name"]: p["value"] for p in self.app.store.get(self.head)["params"]}
        now = {p["name"]: p["value"] for p in result["params"]}
        for name in locks:
            if name in before and now.get(name) != before[name]:
                return f"{name!r} is locked at {before[name]!r} by the user. Restore it with exactly that name and value."
        return None

    async def _connect(self):
        session = self.app.store.session
        tools = self._tools()
        self.client = ClaudeSDKClient(ClaudeAgentOptions(
            system_prompt=SYSTEM,
            cwd=self.app.store.work,
            tools=["Read", "Edit", "Write"],
            allowed_tools=[f"mcp__cad__{t.name}" for t in tools],
            permission_mode="acceptEdits",  # edits inside the working folder only
            mcp_servers={"cad": create_sdk_mcp_server("cad", tools=tools)},
            strict_mcp_config=True,
            setting_sources=[],  # none of the user's own hooks, plugins or CLAUDE.md
            include_partial_messages=True,
            model=session["model"],
            effort="medium",
            resume=session["id"],
            max_buffer_size=1 << 26,
        ))
        self.model = session["model"]
        await self.client.connect()

    async def _drop(self):
        client, self.client = self.client, None
        if client:
            try:
                await client.disconnect()
            except Exception:
                log.exception("Closing the Claude session")

    # ------------------------------------------------------------- turns

    async def run(self):
        """The one task that owns the client."""
        try:
            while True:
                job = await self.queue.get()
                if job is None:  # new part: forget the conversation
                    await self._drop()
                    continue
                try:
                    await self._turn(job)
                except Exception as exc:
                    log.exception("Claude turn")
                    self._fail(f"The Claude session stopped: {exc}")
                    await self._drop()
                finally:
                    await self._finish()
        finally:
            await self._drop()

    def submit(self, job):
        self.busy, self.stopping = True, False
        self.queue.put_nowait(job)

    def cancel_waiting(self, item_id=None):
        for job in [j for j in self.waiting if item_id in (None, j["item"]["id"])]:
            self.waiting.remove(job)
            job["item"]["state"] = "cancelled"
            self.app.broadcast("chat", item=job["item"])

    async def stop(self):
        self.stopping = True
        self.cancel_waiting()
        if self.client and self.busy:
            await self.client.interrupt()

    def _push(self):
        self.app.broadcast("chat", item=self.item)

    def _fail(self, text):
        if self.item:
            self.item["blocks"].append({"type": "error", "text": text})

    def _prompt(self, job):
        store, notes = self.app.store, []
        now, seen = store.model.read_text(encoding="utf-8"), store.session["seen"]
        if seen is not None and seen != now:
            diff = "\n".join(list(difflib.unified_diff(seen.splitlines(), now.splitlines(), "before", "now", lineterm="", n=0))[2:])
            notes.append(f"The user changed model.py since your last turn (sliders, code edits or going back in history):\n{diff[:3000]}")
        notes.append(f"The user is looking at version {job['base']} ({store.get(job['base'])['label']}).")
        if store.session["id"] and store.session.get("guide") != GUIDE:  # a resumed conversation keeps its old instructions
            notes.append("aicad was updated since this conversation began. These instructions replace the earlier ones:\n" + SYSTEM)
        s = self.app.setup
        notes.append(f"Print setup: {s['material']}, {s['nozzle']} mm nozzle, {s['layer']} mm layers, bed {s['bed'][0]} x {s['bed'][1]} x "
                     f"{s['bed'][2]} mm, clearance {s['clearance']} mm per side.")
        if store.session["brief"].strip():
            notes.append("The user's standing notes for this part:\n" + store.session["brief"].strip())
        if store.session["locks"]:
            notes.append("Locked parameters: " + ", ".join(store.session["locks"]))
        if store.imported():
            notes.append("STEP files you can load: " + ", ".join(store.imported()))
        if job["variants"]:
            notes.append(f"The user wants {job['variants']} alternatives to choose from. Make {job['variants']} clearly different designs that "
                         "each meet the request, not one design with different sizes. Finish and build one at a time, exactly one "
                         "successful build each, with a label naming its idea. After each build model.py goes back to the "
                         "starting version. At the end, compare them in one or two sentences and say which you'd print.")
        if job["refs"]:
            notes.append("The user has selected:\n" + "\n".join(f"- {r}" for r in job["refs"]))
        content = [{"type": "text", "text": "<app-context>\n" + "\n\n".join(notes) + "\n</app-context>\n\n" + job["text"]}]
        for url in job["images"]:
            media, data = url.removeprefix("data:").split(";base64,", 1)
            content.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
        return content

    async def _turn(self, job):
        store = self.app.store
        self.head, self.camera, self.variants = job["base"], job["camera"], job["variants"]
        self.item = {"id": uuid.uuid4().hex, "role": "claude", "blocks": [], "time": time.time(), "done": False}
        store.chat.append(self.item)
        self._push()
        if self.client is None:
            await self._connect()
        if self.model != store.session["model"]:
            await self.client.set_model(store.session["model"])
            self.model = store.session["model"]
        if self.stopping:
            return
        content = self._prompt(job)

        async def messages():
            yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}

        await self.client.query(messages())
        blocks = self.item["blocks"]
        async for msg in self.client.receive_response():
            if isinstance(msg, StreamEvent):
                e = msg.event
                if e["type"] == "content_block_start":
                    kind = e["content_block"]["type"]
                    if kind == "text":
                        blocks.append({"type": "text", "text": ""})
                        self._push()
                    else:
                        name = e["content_block"].get("name", "").removeprefix("mcp__cad__")
                        self._status(name or "thinking")
                elif e["type"] == "content_block_delta" and e["delta"]["type"] == "text_delta":
                    i = max((i for i, b in enumerate(blocks) if b["type"] == "text"), default=None)
                    if i is not None:
                        blocks[i]["text"] += e["delta"]["text"]
                        self.app.broadcast("delta", id=self.item["id"], block=i, text=e["delta"]["text"])
            elif isinstance(msg, AssistantMessage):
                for b in msg.content:
                    if isinstance(b, ToolUseBlock):
                        name = b.name.removeprefix("mcp__cad__")
                        if name != "build":  # builds are reported as versions
                            blocks.append({"type": "tool", "name": name, "input": _brief(name, b.input)})
                            self._push()
            elif isinstance(msg, ResultMessage):
                store.session["id"] = msg.session_id
                if not msg.is_error:
                    store.session["guide"] = GUIDE
                if msg.is_error and not self.stopping:
                    self._fail(msg.result or "; ".join(msg.errors or []) or "Claude could not finish this turn.")

    def _status(self, name):
        self.app.broadcast("status", text={
            "thinking": "Thinking", "Read": "Reading the model", "Edit": "Editing the model", "Write": "Writing the model",
            "build": "Building", "look": "Looking at the part", "inspect_model": "Measuring", "api_help": "Checking build123d",
            "read_version": "Looking at an earlier version", "test_ranges": "Testing the sliders", "save_print_result": "Saving printer settings",
        }.get(name, "Working"))

    async def _finish(self):
        """Leave model.py matching a version the user can see."""
        store = self.app.store
        try:
            current = store.model.read_text(encoding="utf-8")
            if self.head and current != store.source(self.head):
                if not self.stopping:  # edited after the last build
                    ok, version, result = await self.app.record_build(current, kind="claude", label="Finish edit", parent=self.head, guard=self._locked)
                    if ok:
                        self._made(version)
                        if not self.variants:
                            self.head = version["id"]
                    else:
                        self._fail("The last edit did not build, so it was dropped.\n" + result["error"])
                store.model.write_text(store.source(self.head), encoding="utf-8")
            if self.stopping:
                self.item and self.item["blocks"].append({"type": "note", "text": "Stopped"})
        except Exception:
            log.exception("Finishing a turn")
        store.session["seen"] = store.model.read_text(encoding="utf-8")
        self.busy = False
        if self.item:
            self.item["done"] = True
            self._push()
        self.item = None
        if self.waiting:
            job = self.waiting.pop(0)
            job["base"] = job["item"]["base"] = self.head
            job["item"]["state"] = None
            store.chat.remove(job["item"])  # move it below the answer it waited for
            store.chat.append(job["item"])
            self.app.broadcast("chat", item=job["item"], move=True)
            self.submit(job)
        store.save("chat", "session")
        self.app.broadcast("busy", busy=self.busy)


def _brief(name, args):
    if name == "look":
        return ", ".join(args.get("views", []))
    return str(args.get("name") or args.get("code") or args.get("version") or args.get("clearance") or "")[:300]
