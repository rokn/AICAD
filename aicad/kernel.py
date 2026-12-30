"""Async client for the kernel process in worker.py."""

import asyncio
import json
import shutil
import sys
from pathlib import Path

TIMEOUT = 60


def sandboxed():
    return sys.platform == "darwin" and shutil.which("sandbox-exec") is not None


class Kernel:
    def __init__(self, export_dir: Path, timeout: float = TIMEOUT):
        self.export_dir = export_dir.resolve()
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.imports = None  # the open project's folder of imported files
        self.proc = None
        self.lock = asyncio.Lock()

    def _command(self):
        cmd = [sys.executable, "-m", "aicad.worker"]
        if sandboxed():
            # model.py is generated code: no network, and no writes outside the export folder.
            profile = (
                "(version 1)(allow default)(deny network*)(deny file-write*)"
                '(allow file-write* (literal "/dev/null") (subpath (param "OUT")))'
            )
            cmd = ["sandbox-exec", "-D", f"OUT={self.export_dir}", "-p", profile, *cmd]
        return cmd

    async def _start(self):
        self.proc = await asyncio.create_subprocess_exec(
            *self._command(), cwd=Path(__file__).parent.parent, limit=1 << 29,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        if not await asyncio.wait_for(self.proc.stdout.readline(), 180):
            raise RuntimeError("The CAD kernel did not start. See the terminal for details.")

    async def stop(self):
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()
        self.proc = None

    async def _call(self, req):
        async with self.lock:
            if self.proc is None or self.proc.returncode is not None:
                await self._start()
            try:
                self.proc.stdin.write(json.dumps(req).encode() + b"\n")
                await self.proc.stdin.drain()
                line = await asyncio.wait_for(self.proc.stdout.readline(), self.timeout)
            except TimeoutError:
                await self.stop()
                return {"ok": False, "error": f"Stopped after {self.timeout:g} seconds without finishing."}
            except (BrokenPipeError, ConnectionResetError):
                line = b""
            if not line:
                await self.stop()
                return {"ok": False, "error": "The geometry kernel crashed on this model."}
            return json.loads(line)

    async def call(self, op, **req):
        # Shielded: a cancelled caller must not leave a reply unread in the pipe.
        return await asyncio.shield(asyncio.ensure_future(self._call({"op": op, "imports": self.imports, **req})))
