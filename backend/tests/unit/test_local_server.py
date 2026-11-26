# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The backend's launch handshake with the desktop shell.

The shell sends its API token only to a backend that printed the per-launch
readiness line, so the line must appear only once the backend's own socket
listens, and a taken port must end in a distinct exit code without any
contact with the program holding it. These tests start real backend
processes on ephemeral ports, never the fixed production port.
"""

import ast
import inspect
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

import local_server

BACKEND = Path(__file__).resolve().parents[2]
READY = 'NCFB_BACKEND_READY test-0123456789abcdef'
# A WSGI app that reports whether the readiness variable leaked into the
# environment the backend's own children inherit.
SERVER = '''
import os, sys
import local_server
def app(environ, start_response):
    start_response('200 OK', [('Content-Type', 'text/plain')])
    return [('leaked' if local_server.READY_LINE_ENV in os.environ else 'ok').encode()]
local_server.serve(app, '127.0.0.1', int(sys.argv[1]))
'''


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def _start(tmp_path, port: int) -> subprocess.Popen:
    env = {
        **os.environ,
        'HOME': str(tmp_path),
        'NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR': str(tmp_path / 'projects'),
        'PYTHONDONTWRITEBYTECODE': '1',
        local_server.READY_LINE_ENV: READY,
    }
    return subprocess.Popen([sys.executable, '-c', SERVER, str(port)], cwd=BACKEND, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding='utf-8', errors='replace')


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    for stream in (proc.stdout, proc.stderr):
        if stream:
            stream.close()


def test_prints_the_readiness_line_once_listening(tmp_path):
    port = _free_port()
    proc = _start(tmp_path, port)
    try:
        assert proc.stdout is not None
        seen = []
        for _ in range(50):
            line = proc.stdout.readline()
            if not line:
                break
            seen.append(line.rstrip('\n'))
            if seen[-1] == READY:
                break
        assert seen and seen[-1] == READY, seen
        # The socket was listening before the line was printed.
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=5) as response:
            assert response.read() == b'ok', 'the readiness variable is not passed on'
    finally:
        _stop(proc)


def test_a_taken_port_exits_with_the_port_in_use_code_and_never_contacts_the_occupant(tmp_path):
    with socket.socket() as occupant:
        occupant.bind(('127.0.0.1', 0))
        occupant.listen(1)
        occupant.settimeout(0.3)
        port = occupant.getsockname()[1]
        proc = _start(tmp_path, port)
        try:
            out, err = proc.communicate(timeout=30)
        finally:
            _stop(proc)
        assert proc.returncode == local_server.PORT_IN_USE_EXIT_CODE
        assert READY not in out
        assert f'Port {port} on 127.0.0.1 is already in use' in err
        with pytest.raises(socket.timeout):
            occupant.accept()



class _RecordingSocket:
    """Stands in for socket.socket: records calls, binds nothing."""

    def __init__(self, family, kind):
        self.calls: list[tuple] = [('socket', family, kind)]

    def setsockopt(self, level, option, value):
        self.calls.append(('setsockopt', level, option, value))

    def bind(self, address):
        self.calls.append(('bind', address))

    def listen(self, backlog):
        self.calls.append(('listen', backlog))

    def close(self):
        self.calls.append(('close',))


@pytest.mark.parametrize('windows', [False, True])
def test_the_listener_sets_address_reuse_only_off_windows(windows):
    """On Windows SO_REUSEADDR lets a socket bind an address and port that
    another socket is already listening on, so a program holding the port
    would go undetected. POSIX keeps it for a quick relaunch."""
    made: list[_RecordingSocket] = []

    def make_socket(family, kind):
        made.append(_RecordingSocket(family, kind))
        return made[-1]

    sock = local_server.bind_listener('127.0.0.1', 4242, windows=windows, make_socket=make_socket)

    assert len(made) == 1 and sock is made[0]
    calls = made[0].calls
    options = [call for call in calls if call[0] == 'setsockopt']
    assert options == ([] if windows else [('setsockopt', socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)])
    assert calls[-2:] == [('bind', ('127.0.0.1', 4242)), ('listen', 128)]


def test_the_listener_detects_the_platform_by_default():
    default = inspect.signature(local_server.bind_listener).parameters['windows'].default
    assert default is (os.name == 'nt')

def test_watch_parent_stops_the_backend_once_the_parent_is_gone():
    parents = iter([4321, 4321, 1])
    stopped: list[bool] = []
    sleeps: list[float] = []
    assert local_server.watch_parent(4321, getppid=lambda: next(parents), stop=lambda: stopped.append(True),
                                     sleep=sleeps.append) is True
    assert stopped == [True]
    assert len(sleeps) == 2


def test_app_main_serves_on_loopback_through_the_handshake():
    tree = ast.parse((BACKEND / 'app.py').read_text(encoding='utf-8'))
    main = [node for node in tree.body if isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'"]
    assert len(main) == 1
    calls = [ast.unparse(node) for node in ast.walk(main[0]) if isinstance(node, ast.Call)]
    assert calls == ["local_server.serve(app, host='127.0.0.1', port=API_PORT)"]
    import config
    assert config.API_PORT == 5050
