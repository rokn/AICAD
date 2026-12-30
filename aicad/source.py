"""Reading and rewriting param() values in model source.

The source is the only place values live. Moving a slider edits the literal in
model.py, so Claude, the code view and the history all see the same thing.
"""

import ast


class SourceError(Exception):
    pass


def _value_nodes(source):
    nodes = {}
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "param" and node.args):
            continue
        name = node.args[0]
        if not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
            continue
        value = node.args[1] if len(node.args) > 1 else next(
            (k.value for k in node.keywords if k.arg == "default"), None)
        if value is not None:
            nodes[name.value] = value
    return nodes


def set_params(source: str, values: dict) -> str:
    nodes = _value_nodes(source)
    lines = source.encode().splitlines(keepends=True)  # ast columns are utf-8 byte offsets
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    data = b"".join(lines)
    edits = []
    for name, value in values.items():
        if name not in nodes:
            raise SourceError(f"{name!r} is not set by a plain param() call in the code, so it can't be changed here.")
        if not isinstance(value, (bool, int, float, str)):
            raise SourceError(f"{name!r} can't be set to {value!r}")
        n = nodes[name]
        edits.append((starts[n.lineno - 1] + n.col_offset, starts[n.end_lineno - 1] + n.end_col_offset, repr(value)))
    for a, b, text in sorted(edits, reverse=True):
        data = data[:a] + text.encode() + data[b:]
    return data.decode()
