# aicad

Chat with Claude to design parts in [build123d](https://build123d.readthedocs.io), with a live viewer, sliders and automatic history.

![The aicad window: chat on the left, the 3D model in the middle, sliders on the right and the version history below](docs/screenshot.png)

## Getting started

You need [uv](https://docs.astral.sh/uv/) and a [Claude Code](https://claude.com/claude-code) login. Chat uses that login, so run `claude` and sign in once if you haven't. macOS is recommended, because models run in a sandbox there (see [Safety](#safety)).

    git clone https://github.com/rokn/AICAD.git
    cd AICAD
    uv run aicad

This opens http://localhost:8420. Your parts are saved in `project/`, which git ignores, so back that folder up yourself.

## Using it

**Chat**
- Describe a change. Click faces or edges to point at them, or press **Draw** to circle something on the view.
- **Attach** photos and sketches, or a STEP file (a motor, a circuit board) to design around.
- **3 options** asks for three different designs to choose from. Messages sent while Claude works wait in line.
- Mention versions by number: "take the lid from 7 and the base from 12".

**Parameters**
- Every `param()` in the model is a control. Dragging previews live, and releasing records a version.
- Rest on a name to light up what it moves. The lock stops Claude changing it. The triangle sweeps it through its range.
- **Presets** save sets of values, and can be downloaded together as print-ready files. **Hit a target** finds the value that gives a weight or size. **Test all sliders** marks values that break the part.

**Print** (PLA and ABS)
- Checks supports, thin walls, bed fit, footprint, clashes between parts and ABS warping, and picks the best side to print on. Claude sees the same check after every build.
- Estimates filament, time and cost. These are rules of thumb: trust your slicer over them.
- Opens the parts, turned and laid out, in Bambu Studio, OrcaSlicer, PrusaSlicer, Cura or Creality Print.
- **Find your clearance** makes a small test print, and **How did it print?** starts a message about what went wrong.

**Viewer**
- **Section** cuts through, **Compare** shows material added and removed since any version, **Walls** colours by thickness.
- Click two faces or edges to measure between them. Assemblies come apart the way they are built: Claude adds the steps, and the Parameters tab lists and plays them. Clashes along the way show in the print check. Bought hardware is listed.

**History**
- Every successful build is a version. Drag along the rule or use the left and right arrow keys. ⌘Z goes to the version the current one came from. Changing an old version branches from it, and nothing is lost.
- Name the versions that matter, play the history, or save it as a video.

**Parts and export**
- Click the part's name to switch, or rename it. Each part has its own history and conversation.
- STEP, STL and 3MF export as modelled. **Drawing** opens a dimensioned sheet you can save as PDF.
- **Code** edits `model.py` directly (⌘S builds) and shows what changed between versions.

## How it fits together

| File | Job |
| --- | --- |
| `aicad/server.py` | Web API, live updates, and slow jobs such as testing sliders |
| `aicad/agent.py` | The Claude session (Agent SDK), its prompt and its tools |
| `aicad/worker.py`, `kernel.py` | Runs `model.py` in a separate process and meshes the result |
| `aicad/printing.py` | Print side, checks and estimates |
| `aicad/hardware.py` | Screws, inserts, nuts, bearings and magnets for models to use |
| `aicad/render.py` | Software renderer for Claude's views and the thumbnails |
| `aicad/source.py` | Writes slider values back into the code |
| `aicad/store.py` | Parts, versions and chat, saved in `project/` (first part) and `project/parts/` |
| `aicad/static/` | The interface: plain JavaScript and three.js, no build step |

The code is the only place values live: moving a slider rewrites the number in `model.py`, so Claude always sees your settings.

## Safety

Models are Python that Claude writes. On macOS they run in a sandbox with no network, and can write only to `project/exports`. They can still read your files. On other systems there is no sandbox. Builds stop after 60 seconds. Claude has no shell, and can edit files only in the open part's `work` folder. The server listens on this computer only.

## Settings

| Option | Environment variable | Default |
| --- | --- | --- |
| `--port` | `AICAD_PORT` | `8420` |
| `--project` | `AICAD_PROJECT` | `./project` |
| `--no-browser` | `AICAD_NO_BROWSER=1` | opens the page |

One part is open at a time. To work on two at once, run a second copy with its own `--project` and `--port`. Two copies can't share a folder.

## Development

    uv run pytest
    uv run ruff check

Both run on every push. Restart the app after changing Python files; for `aicad/static/`, reloading the page is enough.

three.js (MIT) and the Barlow fonts (OFL) are included in `aicad/static/`, with their licences beside them.
