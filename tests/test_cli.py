import socket

import pytest

from aicad.server import _claim, main


def test_a_folder_has_one_owner(tmp_path):
    first = _claim(tmp_path)
    assert first and _claim(tmp_path) is None
    first.close()
    again = _claim(tmp_path)
    assert again
    again.close()


def test_refuses_a_busy_port_or_folder(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        with pytest.raises(SystemExit, match="in use"):
            main(["--port", str(s.getsockname()[1]), "--project", str(tmp_path)])
        port = s.getsockname()[1]
    lock = _claim(tmp_path)
    with pytest.raises(SystemExit, match="Another aicad"):
        main(["--port", str(port), "--project", str(tmp_path)])
    lock.close()
