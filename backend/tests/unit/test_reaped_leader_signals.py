# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A preview server's group is signalled only while its leader is unreaped.

A dev server leads its own process group, and its group ID is its leader's
PID. Once anything reaps that leader (``poll()``, ``wait()``), the PID, and
so the group ID, may pass to another process: signalling it then could stop
an unrelated program. While the exited leader is still unreaped (a zombie),
the ID stays reserved, so that is when its group is stopped. Leader exit
alone proves nothing about the rest of the group: npm can exit while the
Vite it started still runs in that group.

Reopening a project, stopping every project at quit (stop-all) and
restarting after an edit all stop a recorded server. Each is checked with a
signal spy against a leader that has already been reaped (it is never
signalled) and against a live group of this test's own (it is still
stopped). One real-process test lets the leader exit, unreaped, while its
child keeps running in the group: reopening must stop that child, signal
only while the leader holds the ID, and report the group stopped only
after that. Every process here is a throwaway ``python -c`` started by
this test; the spy forwards a signal only to such a group whose leader is
unreaped, never to any other ID.
"""

import errno
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import local_server
import process_manager
from state import AppState

posix_only = pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')

REAL_KILL = os.kill
REAL_RUN = subprocess.run
READY = 'NCFB_BACKEND_READY test-reaped-0123456789'
SLEEPER = 'import time; time.sleep(60)'
# Leads a group, starts a child in it (as npm starts Vite), records the
# child's PID and exits 0 at once, leaving the child running.
LEADER_LEAVING_A_CHILD = (
    'import subprocess, sys\n'
    f'child = subprocess.Popen([sys.executable, "-c", {SLEEPER!r}])\n'
    'open(sys.argv[1], "w", encoding="utf-8").write(str(child.pid))\n'
)


def _stat(pid: int) -> str:
    return REAL_RUN(['/bin/ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True,
                    encoding='utf-8', timeout=10).stdout.strip()


def _wait_until_exited_unreaped(pid: int, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _stat(pid).startswith('Z'):
            return
        time.sleep(0.05)
    pytest.fail(f'{pid} did not exit within {timeout:g}s')


def _running_in_group(pid: int, group: int) -> bool:
    try:
        return os.getpgid(pid) == group and not _stat(pid).startswith('Z')
    except ProcessLookupError:
        return False


def _gone_from_group(pid: int, group: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _running_in_group(pid, group):
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def spy(monkeypatch):
    """Records every signal the backend sends (``events``), each marked
    ``live`` (a group this test started, leader unreaped) or ``stale``.
    Only live ones reach the kernel."""
    real_killpg = os.killpg
    owned: dict[int, subprocess.Popen] = {}
    events: list[tuple] = []

    def verdict(pid: int) -> str:
        proc = owned.get(abs(pid))
        return 'live' if proc is not None and proc.returncode is None else 'stale'

    def killpg(pid, sig):
        events.append(('signal', pid, sig, verdict(pid)))
        if verdict(pid) == 'stale':
            raise ProcessLookupError(errno.ESRCH, 'not forwarded: a reaped leader, or not this test\'s group')
        real_killpg(pid, sig)

    def kill(pid, sig):
        events.append(('signal', pid, sig, verdict(pid)))
        if verdict(pid) == 'stale':
            raise ProcessLookupError(errno.ESRCH, 'not forwarded: a reaped leader, or not this test\'s process')
        REAL_KILL(pid, sig)

    def start(code=SLEEPER, *args):
        proc = subprocess.Popen([sys.executable, '-c', code, *args], start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        owned[proc.pid] = proc
        return proc

    def signalled(pid: int, kind: str) -> list[tuple]:
        return [e for e in events if e[0] == 'signal' and abs(e[1]) == pid and e[3] == kind]

    monkeypatch.setattr(os, 'killpg', killpg)
    monkeypatch.setattr(os, 'kill', kill)
    ns = SimpleNamespace(events=events, start=start, signalled=signalled, owned=owned)
    yield ns
    for proc in owned.values():
        if proc.returncode is None:
            try:
                real_killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.wait(timeout=10)


@pytest.fixture
def projects(tmp_path, monkeypatch):
    root = tmp_path / 'projects'
    (root / 'p' / 'src').mkdir(parents=True)
    (root / 'p' / 'package.json').write_text('{"scripts": {"dev": "vite"}}', encoding='utf-8')
    monkeypatch.setattr(process_manager, 'PROJECTS_DIR', root)
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda p: None)
    monkeypatch.setattr('snapshot_service.ensure_baseline_version', lambda p: None)
    monkeypatch.setattr('settings_service.effective_project_settings', lambda p: {})
    # Nothing answers on a recorded port, so a reopen never reuses it.
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: False)
    relaunched: list = []

    def start_frontend_project(project_id, project_path, project, app_state):
        relaunched.append(project_id)  # stands in for a fresh npm launch
        return {'port': 1, 'url': 'http://localhost:1', 'type': 'frontend'}

    monkeypatch.setattr(process_manager, 'start_frontend_project', start_frontend_project)
    return SimpleNamespace(root=root, relaunched=relaunched)


class _NewServer:
    """The restart's relaunched server: a stand-in that is up at once."""
    pid = 2_000_000_001  # outside every platform's PID range: never a real process

    def poll(self):
        return None

    def wait(self, timeout=None):
        return None


def _reopen(proc, projects):
    state = AppState()
    state.set_project('p', {'id': 'p', 'path': str(projects.root / 'p'), 'status': 'built',
                            'port': 5999, 'dev_process': proc})  # a stand-in: nothing connects to it
    process_manager.start_project_dev_server_v2('p', state)
    assert projects.relaunched == ['p'], 'not reused: its leader is not running'


def _stop_all(proc, projects):
    state = AppState()
    state.set_project('p', {'id': 'p', 'path': str(projects.root / 'p'), 'status': 'built',
                            'port': 5999, 'dev_process': proc})
    assert process_manager.stop_all_project_dev_servers(state) == {'status': 'stopped'}
    entry = state.get_project('p')
    assert entry is not None and entry['dev_process'] is None


def _restart(proc, projects, monkeypatch):
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout='', stderr=''))
    monkeypatch.setattr(process_manager.subprocess, 'Popen', lambda argv, **kw: _NewServer())
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, hosts=None: 'child')
    project = {'id': 'p', 'port': 5999, 'dev_process': proc}
    list(process_manager.restart_dev_server_after_change(project, projects.root / 'p', 'TEST'))
    assert isinstance(project['dev_process'], _NewServer), 'the restart went on to its relaunch'


PATHS = {
    'reopen': lambda proc, projects, _mp: _reopen(proc, projects),
    'stop_all': lambda proc, projects, _mp: _stop_all(proc, projects),
    'restart': _restart,
}


@posix_only
@pytest.mark.parametrize('path', sorted(PATHS))
def test_a_reaped_leaders_group_id_is_never_signalled(spy, projects, monkeypatch, path):
    """The recorded server exited and something already reaped it (a status
    check, the readiness wait). Its ID may be another process's by now."""
    leader = spy.start('pass')
    assert leader.wait(timeout=10) == 0  # reaped

    PATHS[path](leader, projects, monkeypatch)

    assert spy.signalled(leader.pid, 'stale') == [], f'{path} signalled the reaped leader\'s ID {leader.pid}'


@posix_only
@pytest.mark.parametrize('path', sorted(PATHS))
def test_a_live_owned_group_is_still_stopped(spy, projects, monkeypatch, path):
    """Positive control: the recorded server is running, so its ID is its
    own; each path still stops it."""
    leader = spy.start()

    PATHS[path](leader, projects, monkeypatch)

    assert [e[2] for e in spy.signalled(leader.pid, 'live')][:1] == [signal.SIGTERM]
    assert spy.signalled(leader.pid, 'stale') == []
    assert leader.returncode is not None, 'stopped and reaped'


@posix_only
def test_reopen_stops_what_an_exited_leader_left_running_before_reporting_its_group(
        spy, projects, monkeypatch, tmp_path):
    """npm exited (code 0) but its child still runs in the group, and the
    leader is not reaped yet. Reopening must not reap it first and then
    signal its ID (which would already be free); it signals the group while
    the unreaped leader holds that ID, so the child stops, and only then
    reaps the leader and reports the group stopped to the desktop shell."""
    monkeypatch.setattr(local_server, '_owner_line', READY)
    monkeypatch.setattr(local_server, '_open_groups', {})
    monkeypatch.setattr(local_server, '_write_report',
                        lambda event, pid, started='': spy.events.append(('report', event, pid)))
    pid_file = tmp_path / 'child-pid'
    leader = spy.start(LEADER_LEAVING_A_CHILD, str(pid_file))
    local_server.report_group_started(leader)
    _wait_until_exited_unreaped(leader.pid)
    child = int(pid_file.read_text(encoding='utf-8'))
    assert _running_in_group(child, leader.pid), 'the child outlives its leader, in the same group'
    try:
        _reopen(leader, projects)

        assert spy.signalled(leader.pid, 'stale') == [], (
            f'reopen signalled group {leader.pid} after reaping its leader: {spy.events}')
        assert _gone_from_group(child, leader.pid), 'the child left running in the group was not stopped'
        assert leader.returncode == 0, 'reaped once its group was stopped'
        stopped = ('report', local_server.GROUP_STOPPED, leader.pid)
        assert spy.events.count(stopped) == 1
        signals = [i for i, e in enumerate(spy.events) if e[0] == 'signal' and abs(e[1]) == leader.pid]
        assert signals and max(signals) < spy.events.index(stopped), (
            f'the group was reported stopped before it was signalled: {spy.events}')
    finally:
        if _running_in_group(child, leader.pid):  # only this test's child, still in its group
            REAL_KILL(child, signal.SIGKILL)
