# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Version preview: a read-only dev server on a snapshot copy."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import project_catalog
import project_files
import snapshot_service
import version_preview_service as vps
from errors import APP_LOG_HINT, ApiError
from process_manager import PreviewStartError
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v1')
    (root / 'node_modules' / '.bin').mkdir(parents=True)
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(project_path: Path) -> AppState:
    st = AppState()
    st.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built'})
    return st


class FakeProc:
    def __init__(self):
        self.killed = False
        self.stderr = None
    def poll(self):
        return None if not self.killed else 0


def _tuple_form(fn):
    """A raised ApiError comes back as the ({'error': ...}, status) tuple it replaced."""
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return exc.to_response()
    return call


_start = _tuple_form(vps.start_version_preview)
# What the client gets for an unexpected failure to start a version's preview.
START_FAILED = f'The preview of this version could not be started. {APP_LOG_HINT}'


def test_rejects_bad_timestamp_and_missing_version(project):
    st = _state(project)
    assert _start('proj', '../../etc', st) == ({'error': 'Invalid snapshot timestamp'}, 400)
    assert _start('proj', '20260101_000000_000000', st) == ({'error': 'Version not found'}, 404)
    assert _start('nope', '20260101_000000_000000', st) == ({'error': 'Project not found'}, 404)


def test_start_links_node_modules_and_records_state(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    assert not (snap / 'node_modules').exists()

    fake = FakeProc()
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(fake, 5555)) as launch:
        result = vps.start_version_preview('proj', v0['timestamp'], st)

    assert result == {'port': 5555, 'url': 'http://127.0.0.1:5555', 'version': 0, 'timestamp': v0['timestamp']}
    assert (snap / 'node_modules').is_symlink() or (snap / 'node_modules').is_dir()
    assert launch.call_args[0][0] == snap
    assert st.get_project('proj')[vps.PREVIEW_KEY]['port'] == 5555


def test_stop_kills_and_unlinks(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    fake = FakeProc()
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(fake, 5555)):
        vps.start_version_preview('proj', v0['timestamp'], st)

    killed: list = []
    with patch('process_manager.kill_process_tree', side_effect=lambda p: killed.append(p)):
        assert vps.stop_version_preview('proj', st, timestamp=v0['timestamp']) == {'status': 'stopped'}
    assert killed == [fake]
    assert not (snap / 'node_modules').exists()
    entry = st.get_project('proj')
    assert entry is not None and vps.PREVIEW_KEY not in entry
    # idempotent
    assert vps.stop_version_preview('proj', st) == {'status': 'stopped'}


def test_switching_versions_stops_the_previous_preview(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    (project / 'src' / 'App.tsx').write_text('v2')
    v1 = snapshot_service.create_version(project, 'second', 'edit')
    procs = [FakeProc(), FakeProc()]
    killed: list = []
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', side_effect=[(procs[0], 5001), (procs[1], 5002)]), \
         patch('process_manager.kill_process_tree', side_effect=lambda p: killed.append(p)):
        vps.start_version_preview('proj', v0['timestamp'], st)
        result = vps.start_version_preview('proj', v1['timestamp'], st)
    assert result['port'] == 5002 and result['version'] == 1
    assert killed == [procs[0]]
    assert not (project / '.history' / v0['timestamp'] / 'project' / 'node_modules').exists()


@pytest.mark.parametrize('operation', ['stop', 'reuse', 'failed-start'])
@pytest.mark.parametrize('denial', ['root', 'snapshot-path', 'root-identity', 'snapshot-identity'])
def test_marker_cleanup_requires_original_preview_directories(project, monkeypatch, operation, denial):
    state = _state(project)
    timestamp = snapshot_service.create_version(project, 'first', 'build')['timestamp']
    snap = project / '.history' / timestamp / 'project'
    proc = FakeProc()
    killed = Mock()
    monkeypatch.setattr('process_manager.kill_process_tree', killed)
    monkeypatch.setattr(vps, 'find_npm_executable', lambda: '/usr/bin/npm')
    monkeypatch.setattr(vps, '_serves', lambda *_: pytest.fail('unowned preview considered for reuse'))
    for helper in ('unlink_ignore_boundary', 'unlink_node_modules'):
        monkeypatch.setattr(vps, helper, lambda *_: pytest.fail('unowned snapshot cleanup'))

    def deny():
        if denial == 'root':
            monkeypatch.setattr(vps, '_resolve_project_path', lambda *_: None)
        elif denial == 'snapshot-path':
            def refuse(path, root):
                assert path == snap and root == project
                raise OSError('snapshot path refused')
            monkeypatch.setattr(vps, '_require_safe_path', refuse)
        else:
            changed = snap if denial == 'snapshot-identity' else project
            identity = project_catalog.directory_identity
            dev, ino = changed.stat().st_dev, changed.stat().st_ino
            monkeypatch.setattr(project_catalog, 'directory_identity',
                                lambda path: [dev, ino + 1] if path == changed else identity(path))

    def launch(*_):
        if operation == 'failed-start':
            deny()
            raise RuntimeError('preview failed to start')
        return proc, 5555

    launcher = Mock(side_effect=launch)
    monkeypatch.setattr(vps, '_launch', launcher)
    if operation == 'failed-start':
        assert _start('proj', timestamp, state) == ({'error': START_FAILED}, 500)
        killed.assert_not_called()  # the fake launch never returned a running process
    else:
        assert vps.start_version_preview('proj', timestamp, state)['port'] == 5555
        deny()
        if operation == 'reuse':
            assert _start('proj', timestamp, state)[1] == 404
        else:
            assert vps.stop_version_preview('proj', state) == {'status': 'stopped'}
        killed.assert_called_once_with(proc)
    assert launcher.call_count == 1
    entry = state.get_project('proj')
    assert entry is not None and vps.PREVIEW_KEY not in entry
    assert (snap / '.git').is_dir() and (snap / 'node_modules').is_dir()


def test_preview_without_recorded_identity_is_stopped_not_reused(project, monkeypatch):
    state = _state(project)
    timestamp = snapshot_service.create_version(project, 'first', 'build')['timestamp']
    proc = FakeProc()
    killed = Mock()
    launcher = Mock(return_value=(proc, 5555))
    monkeypatch.setattr(vps, 'find_npm_executable', lambda: '/usr/bin/npm')
    monkeypatch.setattr(vps, '_launch', launcher)
    monkeypatch.setattr(vps, '_serves', lambda *_: True)
    monkeypatch.setattr('process_manager.kill_process_tree', killed)
    first = vps.start_version_preview('proj', timestamp, state)
    assert vps.start_version_preview('proj', timestamp, state) == first
    killed.assert_not_called()
    state.get_project('proj')[vps.PREVIEW_KEY].pop('snapshot_identity')
    assert _start('proj', timestamp, state)[1] == 404
    killed.assert_called_once_with(proc)
    assert launcher.call_count == 1
    snap = project / '.history' / timestamp / 'project'
    assert (snap / '.git').is_dir() and (snap / 'node_modules').is_dir()


def test_reuse_rechecks_authorization_after_listener_check(project, monkeypatch):
    state = _state(project)
    timestamp = snapshot_service.create_version(project, 'first', 'build')['timestamp']
    proc = FakeProc()
    launcher = Mock(return_value=(proc, 5555))
    killed = Mock()
    monkeypatch.setattr(vps, 'find_npm_executable', lambda: '/usr/bin/npm')
    monkeypatch.setattr(vps, '_launch', launcher)
    monkeypatch.setattr('process_manager.kill_process_tree', killed)
    assert vps.start_version_preview('proj', timestamp, state)['port'] == 5555

    def serves(*_):
        monkeypatch.setattr(vps, '_resolve_project_path', lambda *_: None)
        return True
    monkeypatch.setattr(vps, '_serves', serves)
    assert _start('proj', timestamp, state)[1] == 404
    assert launcher.call_count == 1
    killed.assert_called_once_with(proc)
    snap = project / '.history' / timestamp / 'project'
    assert (snap / '.git').is_dir() and (snap / 'node_modules').is_dir()


def test_history_size_ignores_linked_node_modules(project):
    v0 = snapshot_service.create_version(project, 'first', 'build')
    (project / 'node_modules' / 'big.js').write_bytes(b'x' * 100_000)
    before = snapshot_service._dir_size(project / '.history')
    snap = project / '.history' / v0['timestamp'] / 'project'
    assert vps.link_node_modules(snap, project)
    assert snapshot_service._dir_size(project / '.history') == before
    vps.unlink_node_modules(snap)


def test_launch_uses_argument_list_without_shell(project, monkeypatch):
    calls = {}
    class P(FakeProc):
        pass
    def fake_popen(args, **kwargs):
        calls['args'] = args
        calls['kwargs'] = kwargs
        return P()
    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    monkeypatch.setattr('process_manager._wait_for_preview', lambda process, port, timeout, hosts=None: None)
    proc, port = vps._launch(project, '/usr/bin/npm')
    assert calls['args'][:4] == ['/usr/bin/npm', 'run', 'dev', '--']
    assert '--strictPort' in calls['args'] and calls['args'][-2:] == ['--host', '127.0.0.1']
    assert calls['kwargs']['shell'] is False and calls['kwargs']['cwd'] == str(project)


@pytest.mark.parametrize('failure', ['spawn', 'probe', 'exited'])
def test_launch_failure_closes_log_and_kills_spawned_process(project, monkeypatch, failure):
    logs = []
    proc = FakeProc()
    killed: list = []

    def popen(*args, **kwargs):
        logs.append(kwargs['stderr'])
        if failure == 'spawn':
            raise OSError('spawn failed')
        if failure == 'exited':
            proc.killed = True
        return proc

    def probe(process, port, timeout, hosts=None):
        raise OSError('probe failed')

    monkeypatch.setattr(vps.subprocess, 'Popen', popen)
    if failure == 'probe':
        monkeypatch.setattr('process_manager._wait_for_preview', probe)
    monkeypatch.setattr('process_manager.kill_process_tree', killed.append)
    with pytest.raises((OSError, RuntimeError)):
        vps._launch(project, '/usr/bin/npm')
    assert logs[0].closed
    assert killed == ([] if failure == 'spawn' else [proc])


def test_vite_output_that_names_a_path_is_logged_but_not_returned(project, monkeypatch, caplog):
    """A server that exits before it is ready is reported with fixed text;
    Vite's stderr, which usually names absolute paths, goes to the app log."""
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    proc = FakeProc()

    def popen(*args, **kwargs):
        kwargs['stderr'].write(b'failed to load config from /Users/someone/proj/vite.config.ts\n')
        kwargs['stderr'].flush()
        proc.killed = True
        return proc

    exited = PreviewStartError('PreviewExited', 'The preview server stopped (exit code 1) before it was ready.',
                               'Retry the preview.')
    monkeypatch.setattr(vps, 'find_npm_executable', lambda: '/usr/bin/npm')
    monkeypatch.setattr(vps.subprocess, 'Popen', popen)
    monkeypatch.setattr('process_manager._port_taken', lambda port: None)
    monkeypatch.setattr('process_manager._wait_for_preview', lambda process, port, timeout, hosts=None: exited)
    monkeypatch.setattr('process_manager.kill_process_tree', lambda p: None)

    body, status = _start('proj', v0['timestamp'], st)
    assert status == 500
    assert body == {'error': 'The preview server did not start. '
                             'The preview server stopped (exit code 1) before it was ready.'}
    assert '/Users/someone/proj/vite.config.ts' in caplog.text


@pytest.mark.parametrize(('exc', 'message'), [
    (FileNotFoundError(2, 'No such file or directory', '/Users/someone/bin/npm'),
     'The preview server could not be started: npm was not found.'),
    # A spawn's EACCES is about npm, not the project files: before, it got
    # the "doesn't have permission to write the project files" advice.
    (PermissionError(13, 'Permission denied', '/Users/someone/bin/npm'),
     'The preview server could not be started: npm could not be run (permission denied).'),
    (OSError(7, 'Argument list too long', '/Users/someone/bin/npm'), START_FAILED),
], ids=['missing', 'not-executable', 'other-oserror'])
def test_a_spawn_error_names_npm_but_never_its_folder(project, monkeypatch, caplog, exc, message):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')

    def popen(*args, **kwargs):
        raise exc

    monkeypatch.setattr(vps, 'find_npm_executable', lambda: '/usr/bin/npm')
    monkeypatch.setattr(vps.subprocess, 'Popen', popen)
    monkeypatch.setattr('process_manager._port_taken', lambda port: None)

    assert _start('proj', v0['timestamp'], st) == ({'error': message}, 500)
    assert '/Users/someone/bin/npm' in caplog.text


# ---------------------------------------------------------------------------
# Readiness: a version preview URL names a port only this launch's own
# process group serves. An alive child plus a port that accepts is not
# proof: another program can bind the port after the free-port pick, while
# the child is still starting (it then exits on the taken port, as Vite does
# with --strictPort).
#
# The dev server is a stub npm (a Python script) in a temp directory; the
# other program is a socket in this test process. Every process a test
# starts is stopped at teardown, and nothing binds a fixed port.
# ---------------------------------------------------------------------------

_LSOF = next((p for p in ('/usr/sbin/lsof', '/usr/bin/lsof', '/bin/lsof') if os.access(p, os.X_OK)), '')
real_processes = pytest.mark.skipif(sys.platform == 'win32' or not _LSOF,
                                    reason='POSIX process groups, a stub npm and lsof')

DEV_STUB = r'''#!{python}
import socket, sys, time
args = sys.argv[1:]
port = int(args[args.index('--port') + 1])
time.sleep({delay})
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
'''


def _listening_groups(port: int) -> set[int]:
    """Process groups with a TCP listener on ``port``, by lsof, independent of the code under test."""
    out = subprocess.run([_LSOF, '-nP', '-w', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fpg'],
                         capture_output=True, text=True, encoding='utf-8', timeout=10).stdout
    return {int(line[1:]) for line in out.splitlines() if line.startswith('g')}


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture
def dev_servers(tmp_path, monkeypatch):
    """The stub npm, every dev server spawned through it, and the other
    program's listeners. ``other_on_spawn`` binds one on the next spawn's
    ``--port`` right after the spawn (after any pre-spawn check)."""
    tools = tmp_path / 'tools'
    tools.mkdir()
    ns = SimpleNamespace(spawned=[], sockets=[], taken=[], other_on_spawn=False)

    def npm(delay: float) -> str:
        path = tools / 'npm'
        path.write_text(DEV_STUB.format(python=sys.executable, delay=delay), encoding='utf-8')
        path.chmod(0o755)
        return str(path)

    real_popen = subprocess.Popen

    def popen(argv, *args, **kwargs):
        child = real_popen(argv, *args, **kwargs)
        words = [str(a) for a in argv]
        if words[1:3] != ['run', 'dev']:
            return child  # lsof, run by the readiness check
        ns.spawned.append(child)
        if ns.other_on_spawn:
            ns.other_on_spawn = False
            port = int(words[words.index('--port') + 1])
            other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            other.bind(('127.0.0.1', port))
            other.listen(8)
            ns.sockets.append(other)
            ns.taken.append(port)
        return child

    monkeypatch.setattr(vps.subprocess, 'Popen', popen)
    ns.npm = npm
    yield ns
    for other in ns.sockets:
        other.close()
    for child in ns.spawned:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=10)


@real_processes
def test_a_listener_that_appears_after_the_spawn_is_never_advertised(project, dev_servers):
    """Another program binds the preview's port while its server is still
    starting: the launch fails typed, its own server is stopped, and the
    other program is left alone. It returned that port before, with the
    child alive and the other program answering there."""
    dev_servers.other_on_spawn = True

    try:
        process, port = vps._launch(project, dev_servers.npm(delay=1.0))
    except RuntimeError as exc:
        error = exc
    else:
        pytest.fail(f'advertised http://127.0.0.1:{port}, where another program answers '
                    f'(child alive={process.poll() is None})')

    (taken,) = dev_servers.taken
    assert f'port {taken}' in str(error), error
    (child,) = dev_servers.spawned
    assert child.poll() is not None, "the launch's own server is stopped"
    assert _answers(taken), 'the other program is untouched'


@real_processes
def test_a_launch_is_advertised_once_its_own_server_serves(project, dev_servers):
    """Counter-test: with nobody else on the port, the launch waits for its
    own server and returns the port that server's group serves."""
    process, port = vps._launch(project, dev_servers.npm(delay=0.3))

    assert process.poll() is None
    assert _listening_groups(port) == {process.pid}


def _running_preview(st, project, version, process, port):
    snapshot = project / '.history' / version['timestamp'] / 'project'
    st.get_project('proj')[vps.PREVIEW_KEY] = {
        'timestamp': version['timestamp'], 'version': version['version'], 'port': port,
        'process': process, 'snapshot_project': str(snapshot),
        'project_identity': project_catalog.directory_identity(project),
        'snapshot_identity': project_catalog.directory_identity(snapshot),
    }


@real_processes
def test_a_running_preview_is_not_reused_when_another_program_answers_on_its_port(project, monkeypatch):
    """The recorded server is alive but does not serve its port; another
    program answers there. That port is not handed out again: the stale
    server is stopped and a relaunch is tried (here it fails typed, since
    there is no npm). It was reused before."""
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    other.bind(('127.0.0.1', 0))
    other.listen(8)
    taken = other.getsockname()[1]
    # The recorded server: alive, in its own process group, never listening.
    child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(60)'],
                             start_new_session=True)
    try:
        _running_preview(st, project, v0, child, taken)
        monkeypatch.setattr(vps, 'find_npm_executable', lambda: None)

        result = _start('proj', v0['timestamp'], st)

        assert not (isinstance(result, dict) and result.get('port') == taken), (
            f'reused http://127.0.0.1:{taken}, where another program answers')
        assert result == ({'error': 'npm was not found. Install Node.js to preview versions.'}, 500)
        assert child.wait(timeout=10) is not None, 'the stale server is stopped'
        entry = st.get_project('proj')
        assert entry is not None and vps.PREVIEW_KEY not in entry
        assert _answers(taken), 'the other program is untouched'
    finally:
        other.close()
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


@real_processes
def test_a_running_preview_its_own_server_serves_is_reused(project, monkeypatch, tmp_path):
    """Counter-test: the recorded server serves its port itself, so the
    same preview is returned and nothing is launched."""
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    port = vps._find_free_port()
    stub = tmp_path / 'serve'
    stub.write_text(DEV_STUB.format(python=sys.executable, delay=0), encoding='utf-8')
    stub.chmod(0o755)
    server = subprocess.Popen([str(stub), 'run', 'dev', '--', '--port', str(port)], start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while not _answers(port) and time.monotonic() < deadline:
            time.sleep(0.05)
        _running_preview(st, project, v0, server, port)
        monkeypatch.setattr(vps, '_launch', lambda *a: pytest.fail('relaunched a preview that serves'))

        result = vps.start_version_preview('proj', v0['timestamp'], st)

        assert result['port'] == port and server.poll() is None
    finally:
        if server.poll() is None:
            os.killpg(server.pid, signal.SIGKILL)
            server.wait(timeout=10)


# ---------------------------------------------------------------------------
# Ignore boundary
#
# .history/.gitignore is '*' so snapshots stay out of the user's git. Tailwind
# v4's scanner walks UP from its cwd reading ignore files, .git repo or not, so
# a preview server rooted at .history/<ts>/project scans zero source files and
# emits zero utilities — the page serves as raw HTML. The ignore crate stops
# climbing at a .git directory, so an empty one at the snapshot root is the
# boundary. It is in EXCLUDE_PATTERNS, so fingerprints and restores never see it.
# ---------------------------------------------------------------------------

def test_start_places_an_ignore_boundary_at_the_snapshot_root(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    assert (project / '.history' / '.gitignore').read_text().strip() == '*', 'precondition: the ancestor ignore exists'
    assert not (snap / '.git').exists()

    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(FakeProc(), 5555)):
        vps.start_version_preview('proj', v0['timestamp'], st)

    assert (snap / '.git').is_dir()


def test_stop_removes_the_ignore_boundary(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(FakeProc(), 5555)):
        vps.start_version_preview('proj', v0['timestamp'], st)
    with patch('process_manager.kill_process_tree'):
        vps.stop_version_preview('proj', st, timestamp=v0['timestamp'])
    assert not (snap / '.git').exists()


def test_failed_launch_removes_the_ignore_boundary(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', side_effect=RuntimeError('boom')), \
         pytest.raises(ApiError):
        vps.start_version_preview('proj', v0['timestamp'], st)
    assert not (snap / '.git').exists()
    assert not (snap / 'node_modules').exists()


def test_ignore_boundary_does_not_disturb_the_snapshot_fingerprint(project):
    # restore_version compares the snapshot against the fingerprint taken when
    # it was cut; a stray file inside the snapshot would make it look edited.
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    before = project_files.project_fingerprint(snap)
    vps.link_ignore_boundary(snap)
    assert project_files.project_fingerprint(snap) == before
    vps.unlink_ignore_boundary(snap)


def test_unlink_ignore_boundary_never_removes_a_real_repo(tmp_path):
    # Only the empty marker we created may be removed. A snapshot that somehow
    # carries a populated .git is the user's data.
    snap = tmp_path / 'snap'
    (snap / '.git').mkdir(parents=True)
    (snap / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
    vps.unlink_ignore_boundary(snap)
    assert (snap / '.git' / 'HEAD').exists()


def _oxide_scanner_dir() -> Path | None:
    """A node_modules holding @tailwindcss/oxide, if one is reachable.

    The template's node_modules is not installed in CI, and the mechanism under
    test is the real Tailwind scanner, so this test skips rather than fakes it.
    """
    import os
    env = os.environ.get('NCFB_TEST_OXIDE_NODE_MODULES')
    candidates = [Path(env)] if env else []
    tpl = Path(__file__).resolve().parents[3] / 'template' / 'frontend-template' / 'node_modules'
    candidates.append(tpl)
    for c in candidates:
        if (c / '@tailwindcss' / 'oxide' / 'package.json').is_file():
            return c
    return None


@pytest.mark.skipif(_oxide_scanner_dir() is None, reason='@tailwindcss/oxide not installed')
def test_tailwind_scanner_finds_snapshot_sources_only_behind_the_boundary(tmp_path):
    # The real mechanism: with the ancestor '*' ignore and no boundary, oxide
    # scans nothing; with the boundary it finds the source files.
    import json
    import shutil
    node_modules = _oxide_scanner_dir()
    node = shutil.which('node')
    if not node:
        pytest.skip('node not on PATH')
    hist = tmp_path / '.history'
    snap = hist / '20260101_000000_000000' / 'project'
    (snap / 'src').mkdir(parents=True)
    (hist / '.gitignore').write_text('*\n')
    (snap / 'src' / 'App.tsx').write_text('export default () => <div className="grid-cols-3 flex" />\n')
    (snap / 'index.html').write_text('<div id="root"></div>\n')
    script = (
        "const {Scanner}=require(process.argv[1]+'/@tailwindcss/oxide');"
        "const s=new Scanner({sources:[{base:process.argv[2],pattern:'**/*',negated:false}]});"
        "const c=s.scan();console.log(JSON.stringify({files:s.files.length,candidates:c.length}))"
    )

    def scan() -> dict:
        out = subprocess.run([node, '-e', script, str(node_modules), str(snap)],
                             capture_output=True, text=True, timeout=60, check=True, cwd=str(snap))
        return json.loads(out.stdout.strip().splitlines()[-1])

    assert scan() == {'files': 0, 'candidates': 0}, 'precondition: the ancestor ignore hides everything'
    vps.link_ignore_boundary(snap)
    result = scan()
    assert result['files'] >= 2 and result['candidates'] >= 2, result
