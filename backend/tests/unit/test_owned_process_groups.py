# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dev-server process groups reported to the desktop shell.

Project dev servers run in their own process groups, so the shell's signal
to the backend's group does not reach them. The backend reports each group
it starts and stops on its stdout, after the per-launch readiness line and
prefixed with it, and the shell stops the groups still open when it quits or
the backend exits (desktop/backend-process.js). Nothing is chosen by process
name or command line. The real-process tests use ``sleep`` and an ephemeral
port, never the fixed production port.
"""

import ast
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

import local_server
import process_manager
from state import AppState

BACKEND = Path(__file__).resolve().parents[2]
READY = 'NCFB_BACKEND_READY test-groups-0123456789'
# The leader start time the shell fixture's stand-in for /bin/ps reports.
START = 'Mon Jan  5 09:00:00 2026'
posix_only = pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')


class _Exited:
    def __init__(self, pid=4321, code=0):
        self.pid = pid
        self.code = code

    def poll(self):
        return self.code


@pytest.fixture
def shell(monkeypatch):
    """A backend started by the desktop shell: reports are on. Most leaders
    here are stand-ins, so their start time comes from a stand-in for ps."""
    monkeypatch.setattr(local_server, '_owner_line', READY)
    monkeypatch.setattr(local_server, '_open_groups', {})
    monkeypatch.setattr(local_server, '_leader_start_time', lambda pid: START)


def test_reports_are_silent_without_the_desktop_shell(capsys):
    assert local_server._owner_line == ''
    local_server.report_group_started(SimpleNamespace(pid=4321))
    local_server.report_group_stopped(_Exited())
    assert capsys.readouterr().out == ''


def test_reports_carry_the_readiness_line_and_the_group(shell, capsys):
    local_server.report_group_started(SimpleNamespace(pid=4321))
    local_server.report_group_stopped(_Exited(code=None))  # still running: not stopped
    local_server.report_group_stopped(_Exited(code=-9))
    for pid in (None, 0, 1, '4321'):
        local_server.report_group_started(SimpleNamespace(pid=pid))
    assert capsys.readouterr().out.splitlines() == [
        f'{READY} {local_server.GROUP_STARTED} 4321 {START}',
        f'{READY} {local_server.GROUP_STOPPED} 4321',
    ]


def _ps_start_time(pid: int) -> str:
    """What the desktop shell reads before it signals a group: /bin/ps with LC_ALL=C."""
    return subprocess.run(['/bin/ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True,
                          encoding='utf-8', env={**os.environ, 'LC_ALL': 'C'}, timeout=10).stdout.strip()


@posix_only
@pytest.mark.parametrize('leader', ['running', 'exited, not reaped'])
def test_the_started_report_carries_the_start_time_read_when_the_leader_started(monkeypatch, capsys, leader):
    """The shell signals a reported group only while ps still shows its
    leader with the start time in the report. The backend reads it as it
    reports the leader, while the leader is its unreaped child, so the PID
    is still that leader's; a report the shell reads late cannot tie the
    PID to a process that took it over since."""
    monkeypatch.setattr(local_server, '_owner_line', READY)
    monkeypatch.setattr(local_server, '_open_groups', {})
    argv = ['sleep', '30'] if leader == 'running' else [sys.executable, '-c', 'pass']
    proc = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if leader != 'running':
            _wait_until_exited_unreaped(proc.pid)
        shown = _ps_start_time(proc.pid)
        assert shown, 'ps shows the unreaped leader'
        local_server.report_group_started(proc)
        assert capsys.readouterr().out.splitlines() == [f'{READY} {local_server.GROUP_STARTED} {proc.pid} {shown}']
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)


@pytest.mark.parametrize('ps', ['missing', 'no such process', 'hangs'])
def test_a_start_time_ps_cannot_read_is_left_out_of_the_report(monkeypatch, capsys, ps):
    """Without it the shell never signals the group (POSIX)."""
    monkeypatch.setattr(local_server, '_owner_line', READY)
    monkeypatch.setattr(local_server, '_open_groups', {})

    def run(argv, **kwargs):
        if ps == 'missing':
            raise FileNotFoundError(2, 'No such file or directory', argv[0])
        if ps == 'hangs':
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        return subprocess.CompletedProcess(argv, 1, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', run)
    local_server.report_group_started(SimpleNamespace(pid=4321))
    assert capsys.readouterr().out.splitlines() == [f'{READY} {local_server.GROUP_STARTED} 4321']


def test_a_closed_pipe_never_breaks_a_spawn(shell, monkeypatch):
    class Closed:
        def write(self, _text):
            raise BrokenPipeError('the shell is gone')

        def flush(self):
            raise BrokenPipeError('the shell is gone')

    monkeypatch.setattr(local_server.sys, 'stdout', Closed())
    local_server.report_group_started(SimpleNamespace(pid=4321))
    local_server.report_group_stopped(_Exited())


SERVER = '''
import sys
from types import SimpleNamespace
import local_server
local_server._leader_start_time = lambda pid: 'START'  # 4321 stands in for a leader
local_server.report_group_started(SimpleNamespace(pid=999))  # before readiness: silent
def app(environ, start_response):
    local_server.report_group_started(SimpleNamespace(pid=4321))
    start_response('200 OK', [('Content-Type', 'text/plain')])
    return [b'ok']
local_server.serve(app, '127.0.0.1', int(sys.argv[1]))
'''


def test_serve_turns_reports_on_after_the_readiness_line(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    env = {**os.environ, 'HOME': str(tmp_path), 'PYTHONDONTWRITEBYTECODE': '1',
           'NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR': str(tmp_path / 'projects'),
           local_server.READY_LINE_ENV: READY}
    proc = subprocess.Popen([sys.executable, '-c', SERVER, str(port)], cwd=BACKEND, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            encoding='utf-8', errors='replace')
    try:
        assert proc.stdout is not None
        lines: list[str] = []
        while not lines or lines[-1] != READY:
            line = proc.stdout.readline()
            assert line, lines
            lines.append(line.rstrip('\n'))
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=5) as response:
            assert response.read() == b'ok'
        # The server's own log shares stdout; the report follows the request.
        report = f'{READY} {local_server.GROUP_STARTED} 4321 START'
        for _ in range(50):
            line = proc.stdout.readline()
            assert line, lines
            lines.append(line.rstrip('\n'))
            if lines[-1] == report:
                break
        assert lines[-1] == report
        assert not any(f'{local_server.GROUP_STARTED} 999 ' in line for line in lines), 'nothing is reported before readiness'
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout is not None:
            proc.stdout.close()


@posix_only
def test_kill_process_tree_reports_the_group_once_reaped(shell, capsys):
    proc = subprocess.Popen(['sleep', '30'], start_new_session=True)
    try:
        process_manager.kill_process_tree(proc)
        assert proc.poll() is not None
        assert capsys.readouterr().out.splitlines() == [f'{READY} {local_server.GROUP_STOPPED} {proc.pid}']
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)


def test_kill_process_tree_does_not_report_a_survivor(shell, monkeypatch, capsys):
    class Survivor:
        pid = 4321

        def poll(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired('dev', timeout)

        def terminate(self):
            pass

        def kill(self):
            pass

    monkeypatch.setattr(process_manager.sys, 'platform', 'darwin')
    monkeypatch.setattr(process_manager.os, 'killpg', lambda pid, sig: None)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    process_manager.kill_process_tree(Survivor())
    assert capsys.readouterr().out == '', 'a running group stays the shell\'s to stop'


class _Leader:
    def __init__(self, pid, code=None):
        self.pid = pid
        self.code = code

    def poll(self):
        return self.code


def test_with_the_shell_gone_the_backend_stops_only_the_groups_it_still_holds(shell, capsys):
    """Force-quit or crash: the shell can no longer stop the dev servers, so
    the parent watch does. Only groups reported started and not reported
    stopped are signalled, and only while their leader is unreaped (its ID,
    and so the group ID, still its own)."""
    running, stopped, exited = _Leader(5201), _Leader(5202), _Leader(5203)
    for leader in (running, stopped, exited):
        local_server.report_group_started(leader)
    stopped.code = 0
    local_server.report_group_stopped(stopped)
    exited.code = 0  # exited, never reported: reaped by the check, left alone
    signalled: list = []

    local_server._stop_open_groups(killpg=lambda pid, sig: signalled.append((pid, sig)))

    assert signalled == [(5201, signal.SIGKILL)]
    assert local_server._open_groups == {}
    capsys.readouterr()


# The backend's stand-in: reports a dev server's group as serve() would after
# readiness, then runs the parent watch serve() starts (on the parent it had
# at startup). Its PIDs also go to a file, so cleanup never depends on stdout.
ORPHANED_BACKEND = """
import os, subprocess, sys
parent = os.getppid()
import local_server
local_server._owner_line = sys.argv[1]
dev = subprocess.Popen(['sleep', '60'], start_new_session=True)
with open(sys.argv[2], 'w', encoding='utf-8') as pids:
    pids.write(f'{os.getpid()} {dev.pid}')
local_server.report_group_started(dev)
local_server.watch_parent(parent, poll_seconds=0.05)
"""
# The desktop shell's stand-in: starts the backend's stand-in in a session of
# its own (backend-process.js spawns it detached), then waits to be killed.
SHELL = """
import subprocess, sys, time
subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2], sys.argv[3]], start_new_session=True)
time.sleep(60)
"""


def _read_until(stream, pattern, timeout=10.0):
    """The first match of ``pattern`` in ``stream``'s lines (log lines share stdout)."""
    buffer = ''
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        assert remaining > 0, buffer
        ready, _, _ = select.select([stream], [], [], remaining)
        if not ready:
            continue
        chunk = os.read(stream.fileno(), 4096).decode('utf-8', 'replace')
        assert chunk, buffer
        buffer += chunk
        for line in buffer.split('\n')[:-1]:
            match = re.fullmatch(pattern, line.strip())
            if match:
                return match


def _gone(check, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            check()
        # PermissionError: macOS refuses a signal, even signal 0, to a group
        # whose only member has exited but is not yet reaped (EPERM, not
        # ESRCH). Nothing in that group is running any more.
        except (ProcessLookupError, PermissionError):
            return True
        time.sleep(0.05)
    return False


@posix_only
def test_a_force_quit_shell_leaves_no_reported_dev_server_running(tmp_path):
    """The shell dies without quitting (force-quit, crash): its backend's
    parent watch stops the dev-server group it reported before stopping
    itself, instead of leaving that server running and serving its port."""
    env = {**os.environ, 'HOME': str(tmp_path), 'PYTHONDONTWRITEBYTECODE': '1',
           'NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR': str(tmp_path / 'projects')}
    pid_file = tmp_path / 'pids'
    shell_proc = subprocess.Popen([sys.executable, '-c', SHELL, ORPHANED_BACKEND, READY, str(pid_file)],
                                  cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    gone: set[str] = set()
    try:
        assert shell_proc.stdout is not None
        report = _read_until(shell_proc.stdout, rf'{re.escape(READY)} {local_server.GROUP_STARTED} (\d+) .+')
        backend_pid, dev_pid = (int(n) for n in pid_file.read_text(encoding='utf-8').split())
        assert int(report[1]) == dev_pid
        os.killpg(dev_pid, 0)  # running

        shell_proc.kill()
        shell_proc.wait(timeout=5)

        if _gone(lambda: os.killpg(backend_pid, 0)):
            gone.add('backend')
        if _gone(lambda: os.killpg(dev_pid, 0)):
            gone.add('dev')
        assert gone == {'backend', 'dev'}, f'still running after the shell was killed: {gone ^ {"backend", "dev"}}'
    finally:
        if shell_proc.poll() is None:
            shell_proc.kill()
            shell_proc.wait(timeout=5)
        if shell_proc.stdout is not None:
            shell_proc.stdout.close()
        # Both are session leaders started for this test; stop what is left.
        if pid_file.exists():
            pids = dict(zip(('backend', 'dev'), (int(n) for n in pid_file.read_text(encoding='utf-8').split()),
                            strict=False))
            for name, pid in pids.items():
                if name not in gone:
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):  # gone, or an unreaped zombie (macOS)
                        pass


# ---------------------------------------------------------------------------
# Every dev-server spawn reports its group
# ---------------------------------------------------------------------------

class _Alive:
    pid = 4321

    def poll(self):
        return None


@pytest.fixture
def reported(monkeypatch):
    seen: list = []
    monkeypatch.setattr(local_server, 'report_group_started', seen.append)
    return seen


def _spawner(spawned: list):
    def popen(argv, **kwargs):
        spawned.append(_Alive())
        return spawned[-1]
    return popen


def test_starting_a_preview_reports_its_group(tmp_path, monkeypatch, reported):
    project = tmp_path / 'p'
    (project / 'node_modules' / '.bin').mkdir(parents=True)
    (project / 'node_modules' / '.bin' / 'vite').write_text('', encoding='utf-8')
    spawned: list = []
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager.subprocess, 'Popen', _spawner(spawned))
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')  # fake children
    process_manager.start_frontend_project('p', project, {'id': 'p', 'dev_process': None}, AppState())
    assert reported == spawned and len(spawned) == 1


def test_restarting_a_preview_reports_the_new_group(tmp_path, monkeypatch, reported):
    spawned: list = []
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: None)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout='', stderr=''))
    monkeypatch.setattr(process_manager.subprocess, 'Popen', _spawner(spawned))
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None)  # 5999 is a stand-in
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')  # fake children
    project = {'id': 'p', 'port': 5999, 'dev_process': _Alive()}
    list(process_manager.restart_dev_server_after_change(project, tmp_path, 'TEST'))
    assert reported == spawned and project['dev_process'] is spawned[0]


def _is_spawn(call: ast.Call) -> bool:
    """subprocess.Popen, or process_manager's typed-error wrapper around it."""
    func = call.func
    return ((isinstance(func, ast.Attribute) and func.attr == 'Popen')
            or (isinstance(func, ast.Name) and func.id == '_spawn_dev_server'))


def _new_group_popens(tree: ast.AST):
    """(function, Popen call) pairs whose call starts a new process group."""
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef):
            continue
        for node in ast.walk(func):
            if isinstance(node, ast.Call) and _is_spawn(node):
                text = ast.unparse(node)
                if 'start_new_session' in text or 'CREATE_NEW_PROCESS_GROUP' in text:
                    yield func, node


def test_every_new_process_group_spawn_is_reported():
    """A dev server started in its own group without a report would outlive a
    crashed backend: the shell no longer finds processes by command line."""
    found = {}
    for path in sorted(BACKEND.glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for func, _call in _new_group_popens(tree):
            reports = [node for node in ast.walk(func) if isinstance(node, ast.Call)
                       and ast.unparse(node.func) == 'local_server.report_group_started']
            found[f'{path.name}:{func.name}'] = len(reports)
    assert found == {
        'kiro_integration.py:_start_dev_server': 1,
        'process_manager.py:start_with_config': 1,
        'process_manager.py:restart_dev_server_after_change': 1,
        'process_manager.py:start_frontend_project': 1,
        'version_preview_service.py:_launch': 1,
    }


def test_opening_the_project_in_kiro_is_not_a_reported_group():
    """The IDE launched for the user keeps running after the app quits."""
    assert 'report_group_started' not in (BACKEND / 'export_service.py').read_text(encoding='utf-8')


# ---------------------------------------------------------------------------
# A restart that cannot start its preview leaves no group open
# ---------------------------------------------------------------------------

class _Group:
    """A fake dev server leading its own group; ``killpg`` ends it."""

    def __init__(self, pid, code=None):
        self.pid = pid
        self.code = code

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        return self.code


@pytest.mark.parametrize('failure', ['port_taken', 'strict_port_exit', 'spawn_raises'])
def test_a_restart_without_a_preview_reports_every_group_it_stopped(shell, monkeypatch, capsys, tmp_path,
                                                                     failure):
    """After a saved edit or build the restart may find the port taken
    (pre-spawn check), see Vite exit at once (--strictPort on a port taken
    meanwhile) or fail to spawn at all. Each ends in preview_unavailable,
    and every group reported started is also reported stopped, so the shell
    has nothing of this restart's left to stop or to signal later."""
    old = _Group(5101)
    groups = {old.pid: old}
    argvs: list = []

    def popen(argv, **kwargs):
        if failure == 'spawn_raises':
            raise PermissionError(13, 'Permission denied')
        argvs.append(list(argv))
        new = _Group(5102, code=1)  # Vite with --strictPort on a taken port exits 1
        groups[new.pid] = new
        return new

    def killpg(pid, sig):
        if groups[pid].code is None:
            groups[pid].code = -sig

    def peek_exit(pid):
        # What waitid would say of these doubles: running until a poll()
        # that sees the exit code has reaped it (then no longer our child).
        return None if groups[pid].code is not None else False

    monkeypatch.setattr(process_manager.sys, 'platform', 'darwin')
    monkeypatch.setattr(process_manager.os, 'killpg', killpg, raising=False)
    monkeypatch.setattr(process_manager, '_peek_exit', peek_exit)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout='', stderr=''))
    monkeypatch.setattr(process_manager.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager, '_loopback_listener', lambda port: failure == 'port_taken')
    project = {'id': 'p', 'port': 5999, 'dev_process': old}  # 5999 is a stand-in: nothing connects

    chunks = list(process_manager.restart_dev_server_after_change(project, tmp_path, 'TEST'))

    events = [json.loads(c[len('data: '):]) for c in chunks]
    assert [e['status'] for e in events] == ['restarting', 'preview_unavailable']
    assert project['port'] is None and project['dev_process'] is None
    stopped = f'{READY} {local_server.GROUP_STOPPED}'
    started = f'{READY} {local_server.GROUP_STARTED}'
    expected = {
        'port_taken': [f'{stopped} 5101'],
        'strict_port_exit': [f'{stopped} 5101', f'{started} 5102 {START}', f'{stopped} 5102'],
        'spawn_raises': [f'{stopped} 5101'],
    }[failure]
    assert capsys.readouterr().out.splitlines() == expected
    if failure == 'strict_port_exit':
        assert '--strictPort' in argvs[0]


# ---------------------------------------------------------------------------
# Whatever reaps a reported dev server reports its group stopped
# ---------------------------------------------------------------------------

def _wait_until_exited_unreaped(pid: int, timeout: float = 10.0) -> None:
    """Block until ``pid`` is a zombie: exited, and not reaped by anyone."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        stat = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True,
                              encoding='utf-8', timeout=10).stdout.strip()
        if stat.startswith('Z'):
            return
        time.sleep(0.05)
    pytest.fail(f'{pid} did not exit within {timeout:g}s')


def _reap_by_wait_for_preview(proc, monkeypatch):
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: False)
    failure = process_manager._wait_for_preview(proc, 1, 5)
    assert failure is not None and failure.kind == 'PreviewExited'


_REAPERS = {
    # A status check: is the server still running?
    'poll': lambda proc, _mp: proc.poll(),
    'wait': lambda proc, _mp: proc.wait(timeout=5),
    # The readiness wait every preview start and restart runs.
    'wait_for_preview': _reap_by_wait_for_preview,
    # Popen.send_signal polls first and reaps an exited child instead of
    # signalling it.
    'terminate': lambda proc, _mp: proc.terminate(),
    'communicate': lambda proc, _mp: proc.communicate(timeout=5),
}


@posix_only
@pytest.mark.parametrize('reaper', sorted(_REAPERS))
def test_any_reap_of_a_reported_dev_server_reports_its_group_stopped(shell, monkeypatch, capsys, reaper):
    """A dev server that exits on its own is reaped by whichever check sees
    it first. Its ID is free from then on, so the report must go out then,
    not only from kill_process_tree: otherwise the shell would still signal
    the group after the backend exits."""
    proc = subprocess.Popen([sys.executable, '-c', 'pass'], start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        local_server.report_group_started(proc)
        _wait_until_exited_unreaped(proc.pid)
        _REAPERS[reaper](proc, monkeypatch)
        assert proc.returncode == 0, 'reaped'
        assert capsys.readouterr().out.splitlines() == [
            f'{READY} {local_server.GROUP_STARTED} {proc.pid} {START}',
            f'{READY} {local_server.GROUP_STOPPED} {proc.pid}',
        ]
        assert local_server._open_groups == {}
    finally:
        if proc.returncode is None:
            proc.kill()
            proc.wait(timeout=5)


def test_the_stopped_report_goes_out_once_whichever_check_reaps_first(shell, monkeypatch, capsys):
    """Several threads and kill_process_tree may all see the same exit; the
    shell is told once, and nothing about a group still running."""
    leader = _Leader(5301)
    local_server.report_group_started(leader)
    local_server.report_group_stopped(leader)  # running: nothing to report
    leader.code = 0
    barrier = threading.Barrier(8)

    def check():
        barrier.wait(timeout=5)
        leader.poll()
        local_server.report_group_stopped(leader)

    threads = [threading.Thread(target=check) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    monkeypatch.setattr(process_manager.sys, 'platform', 'darwin')
    monkeypatch.setattr(process_manager.os, 'killpg', lambda pid, sig: None, raising=False)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    leader.wait = lambda timeout=None: leader.code  # type: ignore[attr-defined]
    process_manager.kill_process_tree(leader)
    assert capsys.readouterr().out.splitlines() == [
        f'{READY} {local_server.GROUP_STARTED} 5301 {START}',
        f'{READY} {local_server.GROUP_STOPPED} 5301',
    ]


_WAIT_CALLS = {'wait', 'waitpid', 'wait3', 'wait4', 'waitid'}


def _reaping_waits(tree: ast.AST):
    """Calls to the wait family that may reap: every one except a look with
    WNOWAIT. Popen's own wait() (any other ``.wait``) reaps through Popen,
    which reports."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            name = func.attr
            if name == 'wait' and not (isinstance(func.value, ast.Name) and func.value.id == 'os'):
                continue
        elif isinstance(func, ast.Name):
            name = func.id
        else:
            continue
        if name in _WAIT_CALLS and 'WNOWAIT' not in ast.unparse(node):
            yield node


def test_no_backend_module_reaps_children_behind_their_popen():
    """Reports follow Popen.poll() and wait(). A bare waitpid, or SIGCHLD set
    to be ignored (the kernel then reaps), would free a dev server's ID with
    no report. Looking with WNOWAIT (process_manager._peek_exit) reaps
    nothing and is allowed."""
    for reaps in ('os.waitpid(pid, 0)', 'os.wait()', 'os.waitid(os.P_PID, pid, os.WEXITED)',
                  'libc.waitid(1, pid, info, 4)', 'waitpid(-1, os.WNOHANG)'):
        assert list(_reaping_waits(ast.parse(reaps))), f'the check misses {reaps}'
    for looks in ('proc.wait(timeout=3)', 'os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)'):
        assert not list(_reaping_waits(ast.parse(looks))), looks
    offenders = []
    for path in sorted(BACKEND.rglob('*.py')):
        if {'tests', 'node_modules', '.venv', 'venv'}.intersection(path.relative_to(BACKEND).parts):
            continue
        text = path.read_text(encoding='utf-8')
        offenders += [f'{path.relative_to(BACKEND)}:{node.lineno}: {ast.unparse(node)}'
                      for node in _reaping_waits(ast.parse(text))]
        if re.search(r'SIGCHLD', text):
            offenders.append(f'{path.relative_to(BACKEND)}: SIGCHLD')
    assert offenders == []
