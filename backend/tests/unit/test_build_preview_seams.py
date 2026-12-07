# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A first build's preview from start to stream close, with real dev servers.

The build's ownership checks and cleanup, preview readiness, and the
process-group reports the desktop shell relies on each have their own
tests, mostly with test doubles. These run them together through
``build_project_stream``:

- Every dev server a build starts (each first-server attempt, the final
  restart's) and a retry starts is reported started once, and reported
  stopped once when anything reaps it, including the servers readiness
  refuses because another program answers on their port.
- A final restart that loses the folder runs no readiness check and starts
  nothing; one that readiness refuses yields ``preview_unavailable`` and the
  build completes without a preview.
- Closing the stream signals only this build's servers that are still
  running: never one already reaped, and never the preview a retry started.

The dev servers are a stub npm that binds 127.0.0.1 on its ``--port`` (or
exits on a taken one, as Vite does with ``--strictPort``). The other program
is a socket in this test process, bound on the port right after the spawn,
so after every pre-spawn check. ``os.killpg`` is a spy that passes a signal
on only to a group this test started whose leader is not yet reaped. Kiro
and reflection are test doubles. Nothing binds a fixed port.
"""

import errno
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import config
import kiro_integration
import local_server
import process_manager
import project_catalog
import project_files
import project_service
import settings_service
import snapshot_service
from state import AppState

READY = 'NCFB_BACKEND_READY test-seams-0123456789'
STARTED, STOPPED = local_server.GROUP_STARTED, local_server.GROUP_STOPPED
_LSOF = next((p for p in ('/usr/sbin/lsof', '/usr/bin/lsof', '/bin/lsof') if os.access(p, os.X_OK)), '')
real_processes = [
    pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups and a stub executable'),
    pytest.mark.skipif(not _LSOF, reason='readiness attributes listeners with lsof'),
]
pytestmark = real_processes

STUB = r'''#!{python}
import json, os, socket, sys, time
args = sys.argv[1:]
if args[:1] == ['install']:
    sys.exit(0)
if args[:2] == ['run', 'dev']:
    control = json.load(open({control!r}, encoding='utf-8'))
    port = int(args[args.index('--port') + 1])
    time.sleep(control.get('dev_delay', 0))
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(('127.0.0.1', port))
    except OSError:
        sys.stderr.write(f"Error: Port {{port}} is already in use\n")
        sys.exit(1)
    s.listen(8)
    while True:
        conn, _ = s.accept()
        conn.close()
sys.exit(3)
'''

REPLACEMENT_FILES = ['marker.txt', 'node_modules/.vite/dep.js']


def _wait_until_exited_unreaped(pid: int, timeout: float = 10.0) -> None:
    """Block until ``pid`` is a zombie: exited, and not reaped by anyone."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        stat = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True,
                              encoding='utf-8', timeout=10).stdout.strip()
        if stat.startswith('Z'):
            return
        time.sleep(0.02)
    pytest.fail(f'{pid} did not exit within {timeout:g}s')


def _listening_groups(port: int) -> set[int]:
    """Process groups with a TCP listener on ``port``, by lsof, independent of the code under test."""
    out = subprocess.run([_LSOF, '-nP', '-w', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fpg'],
                         capture_output=True, text=True, encoding='utf-8', timeout=10).stdout
    return {int(line[1:]) for line in out.splitlines() if line.startswith('g')}


@pytest.fixture
def seam(tmp_path, monkeypatch, capsys):
    template = tmp_path / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'src' / 'App.tsx').write_text('export default () => null', encoding='utf-8')
    (template / 'package.json').write_text('{"name": "t", "scripts": {"dev": "vite"}}', encoding='utf-8')
    projects = tmp_path / 'projects'
    projects.mkdir()
    tools = tmp_path / 'tools'
    tools.mkdir()
    control = tools / 'control.json'
    control.write_text('{}', encoding='utf-8')
    npm = tools / 'npm'
    npm.write_text(STUB.format(python=sys.executable, control=str(control)), encoding='utf-8')
    npm.chmod(0o755)

    monkeypatch.setattr(config, 'FRONTEND_TEMPLATE_DIR', template)
    for module in (kiro_integration, project_files, project_service, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: str(npm))
    monkeypatch.setattr(process_manager, 'PREVIEW_READY_TIMEOUT_S', 5.0)
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda path: None)
    # The retry's start endpoint: keep it free of unrelated side effects.
    monkeypatch.setattr('snapshot_service.ensure_baseline_version', lambda path: None)
    monkeypatch.setattr('settings_service.effective_project_settings', lambda project: {})
    real_sleep = time.sleep
    monkeypatch.setattr(process_manager.time, 'sleep', lambda s: real_sleep(min(s, 0.05)))
    # Started by the desktop shell: group reports are on.
    monkeypatch.setattr(local_server, '_owner_line', READY)
    monkeypatch.setattr(local_server, '_open_groups', {})

    ns = SimpleNamespace(root=tmp_path, projects=projects, state=AppState(), children=[],
                         foreign={}, sockets=[], taken=[], signals=[], cleanup_at=None,
                         lines=[], hooks={}, listener_checks=[])

    def set_control(**values):
        control.write_text(json.dumps(values), encoding='utf-8')

    # Dev-server spawns: record each one; bind another program's listener
    # on the port of the ones armed in ``ns.foreign`` (spawn number ->
    # 'starting', or 'exited': wait until that server has exited on the
    # taken port, unreaped, so the readiness wait is what reaps it).
    real_popen = subprocess.Popen

    def popen(argv, *args, **kwargs):
        child = real_popen(argv, *args, **kwargs)
        words = [str(a) for a in argv]
        if words[1:3] == ['run', 'dev']:
            ns.children.append(child)
            how = ns.foreign.get(len(ns.children))
            if how:
                port = int(words[words.index('--port') + 1])
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(('127.0.0.1', port))
                listener.listen(8)
                ns.sockets.append(listener)
                ns.taken.append(port)
                if how == 'exited':
                    _wait_until_exited_unreaped(child.pid)
        return child

    monkeypatch.setattr(subprocess, 'Popen', popen)

    real_killpg = os.killpg

    def killpg(pid, sig):
        proc = next((p for p in ns.children if p.pid == pid), None)
        ns.signals.append((pid, sig, proc is not None and proc.returncode is not None))
        if proc is None or proc.returncode is not None:
            # Never a group this test did not start, or one whose leader
            # has been reaped (its ID may be another process's by now).
            raise ProcessLookupError(errno.ESRCH, 'not a running group this test started')
        real_killpg(pid, sig)

    monkeypatch.setattr(os, 'killpg', killpg)

    real_owner = process_manager._listener_owner

    def listener_owner(process, port, *hosts):
        owner = real_owner(process, port, *hosts)
        ns.listener_checks.append((process, port, owner))
        if owner == 'child' and process is not ns.children[0] and 'readiness' in ns.hooks:
            ns.hooks.pop('readiness')()  # the restarted server has just been proven
        return owner

    monkeypatch.setattr(process_manager, '_listener_owner', listener_owner)

    real_cleanup = kiro_integration._cleanup_partial_build

    def cleanup(*args, **kwargs):
        ns.cleanup_at = len(ns.signals)
        return real_cleanup(*args, **kwargs)

    monkeypatch.setattr(kiro_integration, '_cleanup_partial_build', cleanup)

    def kiro(prompt, cwd, app_state=None, **kw):
        yield '[tool] Creating src/pages/Home.tsx'
        yield 'Built the app.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)
    monkeypatch.setattr(kiro_integration, '_run_build_reflection', lambda *a, **k: iter(()))

    def reports():
        ns.lines.extend(line for line in capsys.readouterr().out.splitlines() if line.startswith(READY))
        # A started report ends with the leader's start time.
        return [(event, int(pid)) for _ready, _nonce, event, pid in (line.split(' ', 4)[:4] for line in ns.lines)]

    ns.control = set_control
    ns.reports = reports
    yield ns

    for listener in ns.sockets:
        listener.close()
    for child in ns.children:
        if child.returncode is None:
            try:
                real_killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
            child.wait(timeout=10)


def _events(chunks):
    return [json.loads(c[len('data: '):]) for c in chunks if c.startswith('data: ')]


def _kind(event):
    return 'error' if 'error' in event else (event.get('status') or event.get('type') or '?')


def _stream(state):
    return kiro_integration.build_project_stream({'name': 'My App', 'requirements': 'an app'}, state)()


def _files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file())


def _replace_outside_the_app(folder, aside):
    shutil.move(str(folder), str(aside))
    (folder / 'node_modules' / '.vite').mkdir(parents=True)
    (folder / 'node_modules' / '.vite' / 'dep.js').write_text('theirs', encoding='utf-8')
    (folder / 'marker.txt').write_text('replacement', encoding='utf-8')


def _assert_every_reaped_group_reported_once(seam):
    reports = seam.reports()
    for child in seam.children:
        mine = [event for event, pid in reports if pid == child.pid]
        expected = [STARTED, STOPPED] if child.returncode is not None else [STARTED]
        assert mine == expected, (child.pid, child.returncode, reports)
    assert set(local_server._open_groups) == {c.pid for c in seam.children if c.returncode is None}


def _cleanup_signals(seam):
    assert seam.cleanup_at is not None, 'the build stream never cleaned up'
    return seam.signals[seam.cleanup_at:]


# --- the build's first server ----------------------------------------------

@pytest.mark.parametrize('refused', ['starting', 'exited'])
def test_a_first_server_attempt_another_program_answers_for_is_reported_and_replaced(seam, refused):
    """Another program takes the first attempt's port after the pre-spawn
    check: readiness refuses that attempt while it is still starting, or
    once it has exited on the taken port (the readiness wait reaps it). The
    attempt is stopped and reported stopped, preview_ready names the next
    attempt's port, and the final restart is proven on it too."""
    seam.foreign[1] = refused
    seam.control(dev_delay=1.0 if refused == 'starting' else 0.2)
    state = seam.state

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'complete' and 'preview_unavailable' not in kinds, events
    first, second, restarted = seam.children
    (taken,) = seam.taken
    ready = next(e for e in events if e.get('status') == 'preview_ready')
    assert ready['url'] != f'http://localhost:{taken}'
    port = int(ready['url'].rsplit(':', 1)[1])
    entry = state.get_project('my-app')
    assert entry['dev_process'] is restarted and entry['port'] == port
    assert _listening_groups(port) == {restarted.pid}
    assert first.returncode is not None and second.returncode is not None and restarted.poll() is None
    _assert_every_reaped_group_reported_once(seam)
    assert all(pid in {c.pid for c in seam.children} for pid, _sig, _reaped in seam.signals)
    # An attempt the readiness wait already reaped is not signalled again:
    # its ID may be another process's by then.
    assert not any(reaped for _pid, _sig, reaped in seam.signals), seam.signals
    assert _cleanup_signals(seam) == [], 'a completed build stops nothing'


# --- the final restart: ownership first, then readiness --------------------

# Where the folder is replaced outside the app during the final restart.
@pytest.mark.parametrize('replaced', ['after_restarting', 'after_cache', 'after_install', 'during_readiness'])
def test_a_final_restart_that_loses_the_folder_never_checks_or_adopts_a_preview(seam, monkeypatch, replaced):
    """Ownership is checked before each restart step; a lost folder stops the
    restart before any readiness check of a server started in it. Lost while
    the restarted server is being proven, the build still never completes on
    it, and closing the stream stops that server, which is reported stopped."""
    state = seam.state
    folder = seam.projects / 'my-app'
    aside = seam.root / 'moved-aside'

    def replace():
        _replace_outside_the_app(folder, aside)

    if replaced == 'after_cache':
        real_remove_cache = process_manager._remove_vite_cache

        def remove_cache(project_path, log_tag, root=None):
            real_remove_cache(project_path, log_tag, root)
            replace()

        monkeypatch.setattr(process_manager, '_remove_vite_cache', remove_cache)
    elif replaced == 'after_install':
        real_install = process_manager._run_install
        installs: list = []

        def install(*args, **kwargs):
            installs.append(args)
            failure = real_install(*args, **kwargs)
            if len(installs) == 2:  # the restart's; the first is the build's own
                replace()
            return failure

        monkeypatch.setattr(process_manager, '_run_install', install)
    elif replaced == 'during_readiness':
        seam.hooks['readiness'] = replace

    events: list = []
    for chunk in _stream(state):
        events.extend(_events([chunk]))
        if replaced == 'after_restarting' and events[-1].get('status') == 'restarting':
            replace()

    kinds = [_kind(e) for e in events]
    assert 'complete' not in kinds and 'preview_unavailable' not in kinds, kinds
    assert 'removed or replaced' in events[-1].get('error', ''), events
    assert _files(folder) == REPLACEMENT_FILES
    assert state.get_project('my-app') is None
    assert [v['version'] for v in snapshot_service._iter_versions(aside)] == [0]
    assert project_catalog.instance_id('my-app') is not None

    first = seam.children[0]
    restart_checks = [check for check in seam.listener_checks if check[0] is not first]
    if replaced == 'during_readiness':
        (_, restarted) = seam.children
        assert restart_checks and restart_checks[-1][2] == 'child'
        # Closing the stream stops the restarted server (running) and not
        # the first one (reaped by the restart).
        assert {pid for pid, _sig, _reaped in _cleanup_signals(seam)} == {restarted.pid}
    else:
        assert seam.children == [first], 'nothing is started in a folder that is not the build\'s'
        assert restart_checks == [], 'no readiness check for a restart that lost its folder'
        assert _cleanup_signals(seam) == []
    assert not any(reaped for _pid, _sig, reaped in _cleanup_signals(seam))
    assert all(child.returncode is not None for child in seam.children)
    _assert_every_reaped_group_reported_once(seam)


def test_a_restart_readiness_refuses_leaves_the_retrys_preview_running_after_the_stream_closes(seam):
    """The final restart's port is taken by another program after its
    pre-spawn check: readiness refuses it and the build completes without a
    preview. A retry starts a proven preview while the build's stream is
    still open; closing the stream afterwards signals nothing, and the
    retry's server keeps serving and stays reported running."""
    seam.foreign[2] = 'starting'
    seam.control(dev_delay=1.0)  # the restart's server is still starting when it is checked
    state = seam.state
    gen = _stream(state)
    events: list = []
    for chunk in gen:
        events.extend(_events([chunk]))
        if events[-1].get('status') == 'preview_unavailable':
            break
    else:
        pytest.fail(f'the final preview was never refused: {events}')
    first, restarted = seam.children
    (taken,) = seam.taken
    assert str(taken) in events[-1]['message'], events[-1]
    assert first.returncode is not None and restarted.returncode is not None
    _assert_every_reaped_group_reported_once(seam)

    seam.control()
    started = process_manager.start_project_dev_server_v2('my-app', state)
    retried = seam.children[2]
    assert started['port'] != taken and _listening_groups(started['port']) == {retried.pid}

    rest = _events(list(gen))
    gen.close()

    assert [_kind(e) for e in rest] == ['complete'], rest
    entry = state.get_project('my-app')
    assert entry['status'] == 'built'
    assert entry['dev_process'] is retried and entry['port'] == started['port']
    assert retried.poll() is None and _listening_groups(started['port']) == {retried.pid}
    assert _cleanup_signals(seam) == [], 'nothing of the build was still running'
    _assert_every_reaped_group_reported_once(seam)
    assert set(local_server._open_groups) == {retried.pid}


def test_closing_a_saved_build_after_a_refused_restart_and_a_retry_signals_only_running_servers(seam):
    """The same, but the user leaves before the build completes: cleanup of
    the saved build stops only its own servers that still run (none), not
    the retry's, and never signals one already reaped."""
    seam.foreign[2] = 'starting'
    seam.control(dev_delay=1.0)
    state = seam.state
    gen = _stream(state)
    for chunk in gen:
        if 'preview_unavailable' in chunk:
            break
    else:
        pytest.fail('the final preview was never refused')
    seam.control()
    started = process_manager.start_project_dev_server_v2('my-app', state)
    retried = seam.children[2]

    gen.close()

    assert _cleanup_signals(seam) == []
    entry = state.get_project('my-app')
    assert entry['status'] == 'built' and entry['dev_process'] is retried and entry['port'] == started['port']
    assert retried.poll() is None and _listening_groups(started['port']) == {retried.pid}
    _assert_every_reaped_group_reported_once(seam)


# --- the start endpoint's reuse of a running entry -------------------------

def test_a_running_entry_readiness_disowns_is_reported_stopped_and_replaced(seam):
    """A built project's server is alive but another program answers on its
    port: the start endpoint stops it (reported stopped), leaves the other
    program alone, and starts a proven server, reported started."""
    folder = seam.projects / 'my-app'
    (folder / 'src').mkdir(parents=True)
    (folder / 'package.json').write_text('{"scripts": {"dev": "vite"}}', encoding='utf-8')
    (folder / 'node_modules' / '.bin').mkdir(parents=True)
    (folder / 'node_modules' / '.bin' / 'vite').write_text('', encoding='utf-8')
    other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    other.bind(('127.0.0.1', 0))
    other.listen(8)
    seam.sockets.append(other)
    taken = other.getsockname()[1]
    # This project's server: alive in its own group, never listening.
    stale = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], cwd=str(folder),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    seam.children.append(stale)
    local_server.report_group_started(stale)
    seam.state.set_project('my-app', {'id': 'my-app', 'path': str(folder), 'status': 'built',
                                      'port': taken, 'dev_process': stale})

    started = process_manager.start_project_dev_server_v2('my-app', seam.state)

    fresh = seam.children[-1]
    assert seam.children == [stale, fresh]
    assert (stale, taken, 'other') in seam.listener_checks, 'disowned while still running'
    assert started['port'] != taken and _listening_groups(started['port']) == {fresh.pid}
    assert stale.returncode is not None and fresh.poll() is None
    with socket.create_connection(('127.0.0.1', taken), timeout=1):
        pass  # the other program's listener is untouched
    assert {pid for pid, _sig, _reaped in seam.signals} == {stale.pid}
    _assert_every_reaped_group_reported_once(seam)
