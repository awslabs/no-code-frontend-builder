# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Opening and restarting a project's preview.

The real-process tests run a stub ``npm`` (a Python script standing in for
npm and Vite) from a temp directory, against a disposable projects dir:
nothing here runs real npm, touches the network, or uses real projects.

- A failed or timed-out install becomes a typed API error, not a dead
  preview or an HTML 500.
- A URL is advertised only when this launch's child is alive and a
  listener in its own process group serves the port (by lsof); another
  program's listener, even one that appears after the pre-spawn check, is
  never advertised, a stale port held by someone else is never reused,
  and Vite launches pass ``--strictPort`` so a Vite child cannot be alive
  on the next port while someone else answers on the advertised one.
- A dev server that cannot even be spawned is the same typed error.
- Failed launches, including configured imports, are cleaned up.
- A quiet or slow dev server cannot hold the request or the project lock
  past the readiness deadline (no blocking reads from its pipes).
- The restart after an edit removes only an unlinked Vite cache inside the
  project, warns on an install failure, and reports ``preview_unavailable``
  instead of a ready preview when the server does not come back.
"""

import errno
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import process_manager
from process_manager import PreviewStartError
from state import AppState

posix_only = pytest.mark.skipif(sys.platform == 'win32', reason='POSIX stub executable')

STUB = r'''#!{python}
import json, os, socket, sys, time
control = json.load(open({control!r}, encoding='utf-8'))
with open({pids!r}, 'a', encoding='utf-8') as f:
    f.write(f"{{os.getpid()}}\n")
args = sys.argv[1:]
if args[:1] == ['install']:
    time.sleep(control.get('install_sleep', 0))
    sys.stderr.write(control.get('install_stderr', ''))
    code = control.get('install_exit', 0)
    if code == 0:
        os.makedirs(os.path.join('node_modules', '.bin'), exist_ok=True)
        open(os.path.join('node_modules', '.bin', 'vite'), 'w').close()
    sys.exit(code)
if args[:2] == ['run', 'dev']:
    mode = control.get('dev_mode', 'listen')
    if mode == 'exit':
        sys.exit(1)
    if mode == 'fork':
        # npm -> vite: the listener is a child in the launched process group.
        server = os.fork()
        if server:
            os.waitpid(server, 0)
            sys.exit(0)
        with open({pids!r}, 'a', encoding='utf-8') as f:
            f.write(f"{{os.getpid()}}\n")
    port = int(args[args.index('--port') + 1])
    time.sleep(control.get('dev_delay', 0))
    if mode == 'quiet':
        time.sleep(120)  # alive, silent, never listening
        sys.exit(0)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(('127.0.0.1', port))
    except OSError:
        # What Vite 7 does on a taken port: exit with --strictPort, otherwise
        # say "trying another one" and serve the next port.
        if '--strictPort' in args:
            sys.stderr.write(f"Error: Port {{port}} is already in use\n")
            sys.exit(1)
        s.bind(('127.0.0.1', port + 1))
    s.listen(8)
    while True:
        conn, _ = s.accept()
        conn.close()
sys.exit(3)
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    tools = tmp_path / 'tools'
    tools.mkdir()
    control = tools / 'control.json'
    pids = tools / 'pids.txt'
    npm = tools / 'npm'
    npm.write_text(STUB.format(python=sys.executable, control=str(control), pids=str(pids)),
                   encoding='utf-8')
    npm.chmod(0o755)

    def set_control(**values):
        control.write_text(json.dumps(values), encoding='utf-8')

    set_control()
    monkeypatch.setattr(process_manager, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: str(npm))
    monkeypatch.setattr(process_manager, 'PREVIEW_READY_TIMEOUT_S', 5.0)
    # Keep the start path free of unrelated side effects.
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda p: None)
    monkeypatch.setattr('snapshot_service.ensure_baseline_version', lambda p: None)
    monkeypatch.setattr('settings_service.effective_project_settings', lambda p: {})

    def make_project(name: str, installed: bool = True) -> Path:
        root = projects / name
        (root / 'src').mkdir(parents=True)
        (root / 'package.json').write_text('{"scripts": {"dev": "vite"}}', encoding='utf-8')
        if installed:
            (root / 'node_modules' / '.bin').mkdir(parents=True)
            (root / 'node_modules' / '.bin' / 'vite').write_text('', encoding='utf-8')
        return root

    state = AppState()
    yield SimpleNamespace(projects=projects, control=set_control, make_project=make_project,
                          state=state, pids=pids, npm=npm)

    # Kill every process the stub started, even if a test failed mid-way.
    for project in list(state.list_projects().values()):
        if project.get('dev_process') is not None:
            process_manager.kill_process_tree(project['dev_process'])
    if pids.exists():
        for line in pids.read_text(encoding='utf-8').split():
            for kill in (lambda p: os.killpg(p, signal.SIGKILL), lambda p: os.kill(p, signal.SIGKILL)):
                try:
                    kill(int(line))
                except OSError:
                    pass


def _start(env, project_id='p'):
    return process_manager.start_project_dev_server_v2(project_id, env.state)


def _lock_is_free(state, project_id='p') -> bool:
    lock = state.project_lock(project_id)
    if not lock.acquire(timeout=1):
        return False
    lock.release()
    return True


# ---------------------------------------------------------------------------
# m4: no blocking reads; the request and the lock finish by the deadline
# ---------------------------------------------------------------------------

@posix_only
def test_quiet_startup_releases_request_and_lock_by_the_deadline(env, monkeypatch):
    monkeypatch.setattr(process_manager, 'PREVIEW_READY_TIMEOUT_S', 1.0)
    env.make_project('p')
    env.control(dev_mode='quiet')
    outcome: dict = {}

    def call():
        try:
            outcome['result'] = _start(env)
        except PreviewStartError as exc:
            outcome['error'] = exc

    started = time.monotonic()
    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), 'start request is still blocked on the quiet dev server'
    assert time.monotonic() - started < 10
    assert _lock_is_free(env.state)
    assert outcome['error'].kind == 'PreviewNotReady'
    project = env.state.get_project('p')
    assert project['port'] is None and project['dev_process'] is None


@posix_only
def test_slow_startup_is_waited_for_and_then_advertised(env):
    env.make_project('p')
    env.control(dev_mode='listen', dev_delay=1.5)
    started = time.monotonic()
    result = _start(env)
    assert time.monotonic() - started < process_manager.PREVIEW_READY_TIMEOUT_S + 2
    assert _lock_is_free(env.state)
    project = env.state.get_project('p')
    assert result['url'] == f"http://localhost:{result['port']}"
    assert project['port'] == result['port']
    assert project['dev_process'].poll() is None
    assert process_manager._port_accepts(result['port'])


def test_dev_server_output_is_never_piped(tmp_path, monkeypatch):
    project = tmp_path / 'p'
    (project / 'node_modules' / '.bin').mkdir(parents=True)
    (project / 'node_modules' / '.bin' / 'vite').write_text('', encoding='utf-8')
    spawned = []

    class Alive:
        pid = 1

        def poll(self):
            return None

    def popen(argv, **kwargs):
        spawned.append(kwargs)
        return Alive()

    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')
    process_manager.start_frontend_project('p', project, {'id': 'p', 'dev_process': None}, AppState())
    (kwargs,) = spawned
    assert kwargs['stdout'] is subprocess.DEVNULL and kwargs['stderr'] is subprocess.DEVNULL


# ---------------------------------------------------------------------------
# m5: install failure / timeout, stale port, cleanup, retry
# ---------------------------------------------------------------------------

@posix_only
def test_install_failure_is_a_typed_api_error(env, flask_app, monkeypatch):
    import app as app_module
    monkeypatch.setattr(app_module, 'app_state', env.state)
    env.make_project('p', installed=False)
    env.control(install_exit=1, install_stderr='npm ERR! code ENOTFOUND\nnpm ERR! network unreachable\n')

    with flask_app.test_client() as client:
        response = client.post('/api/projects/p/start')

    assert response.status_code == 500
    assert response.is_json
    body = response.get_json()
    assert body['type'] == 'InstallFailed'
    assert body['error'] == 'npm install failed with exit code 1 (npm error ENOTFOUND).'
    assert 'network' in body['hint']
    project = env.state.get_project('p')
    assert project['port'] is None and project['dev_process'] is None
    assert _lock_is_free(env.state)


@posix_only
def test_install_timeout_is_a_typed_error_and_starts_nothing(env, monkeypatch):
    monkeypatch.setattr(process_manager, 'START_INSTALL_TIMEOUT_S', 0.5)
    env.make_project('p', installed=False)
    env.control(install_sleep=10)

    with pytest.raises(PreviewStartError) as caught:
        _start(env)

    assert caught.value.kind == 'InstallTimeout'
    body, status = caught.value.to_response()
    assert status == 500 and body['type'] == 'InstallTimeout' and body['hint']
    assert len(env.pids.read_text(encoding='utf-8').split()) == 1  # the install only, no dev server
    assert env.state.get_project('p')['port'] is None


def test_install_that_cannot_launch_logs_the_os_error_but_does_not_return_it(tmp_path, monkeypatch, caplog):
    def cannot_launch(*args, **kwargs):
        raise PermissionError(13, 'Permission denied', '/Users/someone/.nvm/bin/npm')

    monkeypatch.setattr(process_manager.subprocess, 'run', cannot_launch)
    failure = process_manager._run_install(['/usr/bin/npm', 'install'], tmp_path, 'START', 5)

    assert failure is not None and failure.kind == 'InstallFailed'
    assert failure.message == 'npm install could not run.'
    assert failure.hint
    assert '/Users/someone/.nvm/bin/npm' in caplog.text


_NPM_DEBUG_LOG = '/Users/someone/.npm/_logs/2026-12-04T10_00_00_000Z-debug-0.log'


@pytest.mark.parametrize('argv, stderr, expected', [
    (['/usr/bin/npm', 'install'],
     'npm error code ECONNREFUSED\nnpm error syscall connect\n'
     f'npm error A complete log of this run can be found in: {_NPM_DEBUG_LOG}\n',
     'npm install failed with exit code 1 (npm error ECONNREFUSED).'),
    (['/usr/bin/npm', 'install'],
     'npm ERR! code E404\nnpm ERR! 404 Not Found - GET https://registry.npmjs.org/nope\n'
     f'npm ERR! A complete log of this run can be found in:\nnpm ERR!     {_NPM_DEBUG_LOG}\n',
     'npm install failed with exit code 1 (npm error E404).'),
    (['/usr/bin/npm', 'install'],
     f'npm error A complete log of this run can be found in: {_NPM_DEBUG_LOG}\n',
     'npm install failed with exit code 1.'),
    (['/usr/local/bin/yarn', 'install'],
     'npm error code ENOTFOUND\nerror Command failed in /Users/someone/proj\n',
     'yarn install failed with exit code 1.'),
], ids=['npm-10', 'npm-6-to-9', 'npm-no-code', 'yarn'])
def test_a_failed_install_names_npms_error_code_not_its_last_line(tmp_path, monkeypatch, argv, stderr, expected):
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda a, **k: subprocess.CompletedProcess(a, 1, stdout='', stderr=stderr))
    failure = process_manager._run_install(argv, tmp_path, 'START', 5)
    assert failure is not None and failure.kind == 'InstallFailed'
    assert failure.message == expected
    assert failure.hint == process_manager._NETWORK_HINT
    assert '/Users/' not in failure.message


def test_a_failed_install_logs_the_head_and_tail_of_its_output(tmp_path, monkeypatch, caplog):
    """npm's error code is on its first line and its debug-log path on its
    last; a long stack trace in between must not push either out of the log."""
    stderr = ('npm error code ETARGET\n' + 'npm error     at frame (/x/y.js:1:1)\n' * 400
              + f'npm error A complete log of this run can be found in: {_NPM_DEBUG_LOG}\n')
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda a, **k: subprocess.CompletedProcess(a, 1, stdout='', stderr=stderr))
    failure = process_manager._run_install(['/usr/bin/npm', 'install'], tmp_path, 'START', 5)
    assert failure is not None and failure.message == 'npm install failed with exit code 1 (npm error ETARGET).'
    assert 'npm error code ETARGET' in caplog.text
    assert _NPM_DEBUG_LOG in caplog.text
    assert len(caplog.text) < len(stderr)


@posix_only
def test_failed_launch_is_cleaned_up_and_never_advertised(env):
    env.make_project('p')
    env.control(dev_mode='exit')

    with pytest.raises(PreviewStartError) as caught:
        _start(env)

    assert caught.value.kind == 'PreviewExited'
    project = env.state.get_project('p')
    assert project['port'] is None and project['dev_process'] is None


@posix_only
def test_successful_retry_after_an_install_failure(env):
    env.make_project('p', installed=False)
    env.control(install_exit=1, install_stderr='npm ERR! offline\n')
    with pytest.raises(PreviewStartError):
        _start(env)

    env.control(install_exit=0)
    result = _start(env)

    project = env.state.get_project('p')
    assert project['port'] == result['port']
    assert project['dev_process'].poll() is None
    assert process_manager._port_accepts(result['port'])


@posix_only
@pytest.mark.parametrize('stale_child', ['none', 'exited'])
def test_stale_port_held_by_an_unrelated_listener_is_never_reused(env, stale_child):
    env.make_project('p')
    unrelated = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    unrelated.bind(('127.0.0.1', 0))
    unrelated.listen(8)
    stale_port = unrelated.getsockname()[1]
    try:
        dead = None
        if stale_child == 'exited':
            dead = subprocess.Popen([sys.executable, '-c', 'pass'])
            dead.wait(timeout=10)
        env.state.set_project('p', {'id': 'p', 'path': str(env.projects / 'p'), 'status': 'built',
                                    'port': stale_port, 'dev_process': dead})

        result = _start(env)

        assert result['port'] != stale_port
        assert env.state.get_project('p')['dev_process'].poll() is None
        # The unrelated listener was neither reused nor disturbed.
        with socket.create_connection(('127.0.0.1', stale_port), timeout=1):
            pass
    finally:
        unrelated.close()


@posix_only
def test_live_own_server_is_reused(env):
    env.make_project('p')
    first = _start(env)
    second = _start(env)
    assert second['port'] == first['port']
    assert len(env.pids.read_text(encoding='utf-8').split()) == 1


def _config(**overrides) -> dict:
    cfg = {
        'type': 'vite', 'framework': 'react', 'language': 'typescript',
        'dev_command': 'npm run dev', 'dev_cwd': '.', 'port_arg': 'cli:--port',
        'default_port': 5173, 'main_files': ['src/App.tsx'],
        'install_commands': [{'cmd': 'npm install', 'cwd': '.'}],
        'description': 'An imported app', 'notes': None,
    }
    cfg.update(overrides)
    return cfg


def _register_import(env, project_id='imp'):
    env.state.set_project(project_id, {'id': project_id, 'path': str(env.projects / project_id),
                                       'status': 'built', 'port': None, 'dev_process': None,
                                       'config': _config()})


@posix_only
def test_configured_import_install_failure_is_typed_and_starts_nothing(env):
    env.make_project('imp', installed=False)
    _register_import(env)
    env.control(install_exit=1, install_stderr='npm ERR! 404\n')

    with pytest.raises(PreviewStartError) as caught:
        _start(env, 'imp')

    assert caught.value.kind == 'InstallFailed'
    assert len(env.pids.read_text(encoding='utf-8').split()) == 1
    assert env.state.get_project('imp')['port'] is None


@posix_only
def test_configured_import_failed_launch_is_cleaned_up(env):
    env.make_project('imp')
    _register_import(env)
    env.control(dev_mode='exit')

    with pytest.raises(PreviewStartError) as caught:
        _start(env, 'imp')

    assert caught.value.kind == 'PreviewExited'
    project = env.state.get_project('imp')
    assert project['port'] is None and project['dev_process'] is None
    assert _lock_is_free(env.state, 'imp')


@posix_only
def test_configured_import_starts_when_ready(env):
    env.make_project('imp')
    _register_import(env)
    result = _start(env, 'imp')
    project = env.state.get_project('imp')
    assert project['port'] == result['port'] and project['dev_process'].poll() is None
    assert result['type'] == 'vite'


# ---------------------------------------------------------------------------
# m5: the requested port is enforced for Vite; a failed spawn is typed
# ---------------------------------------------------------------------------

def _foreign_listener() -> socket.socket:
    """Another program's loopback listener, on a port the OS picked."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(('127.0.0.1', 0))
    listener.listen(8)
    return listener


class _ViteLike:
    """A Vite child on a port someone else already holds: alive on the next
    port without --strictPort, exited with code 1 with it."""

    pid = 4242

    def __init__(self, argv):
        self.argv = list(argv)
        self.code = 1 if '--strictPort' in self.argv else None

    def poll(self):
        return self.code


@pytest.mark.parametrize('launch', ['generated', 'configured'])
def test_vite_on_a_taken_port_is_never_advertised(tmp_path, monkeypatch, launch):
    """The TCP probe accepts (someone else's listener on the requested port)
    and the child is a live Vite that moved on: no URL may be returned."""
    (tmp_path / 'node_modules' / '.bin').mkdir(parents=True)
    (tmp_path / 'node_modules' / '.bin' / 'vite').write_text('', encoding='utf-8')
    spawned: list = []

    def popen(argv, **kwargs):
        spawned.append(_ViteLike(argv))
        return spawned[-1]

    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: None)
    project = {'id': 'p', 'dev_process': None, 'port': None}

    with pytest.raises(PreviewStartError) as caught:
        if launch == 'generated':
            process_manager.start_frontend_project('p', tmp_path, project, AppState())
        else:
            process_manager.start_with_config('p', tmp_path, _config(install_commands=[]), project,
                                              AppState())

    assert caught.value.kind == 'PreviewExited'
    assert project['port'] is None and project['dev_process'] is None
    (child,) = spawned
    assert '--strictPort' in child.argv


def test_every_app_vite_launch_requires_its_port(tmp_path, monkeypatch):
    """--strictPort on the build's first server, the generated-project start,
    the restart and configured Vite imports; never on CRA or Next, whose
    CLIs do not take it."""
    import kiro_integration
    (tmp_path / 'node_modules' / '.bin').mkdir(parents=True)
    (tmp_path / 'node_modules' / '.bin' / 'vite').write_text('', encoding='utf-8')
    argvs: list = []

    class Alive:
        pid = 4242

        def poll(self):
            return None

    def popen(argv, **kwargs):
        argvs.append(list(argv))
        return Alive()

    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager.shutil, 'which', lambda name: f'/fake/{name}')
    monkeypatch.setattr(process_manager.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **k: subprocess.CompletedProcess(argv, 0, stdout='', stderr=''))
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None, raising=False)
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: None)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)

    kiro_integration._start_dev_server(kiro_integration._BuildRun(), tmp_path, '/fake/npm')
    process_manager.start_frontend_project('p', tmp_path, {'id': 'p', 'dev_process': None}, AppState())
    list(process_manager.restart_dev_server_after_change(
        {'id': 'p', 'port': 5999, 'dev_process': Alive()}, tmp_path, 'TEST'))
    process_manager.start_with_config('p', tmp_path, _config(install_commands=[]),
                                      {'id': 'p', 'dev_process': None}, AppState())
    vite = argvs[:]
    process_manager.start_with_config(
        'p', tmp_path, _config(type='cra', dev_command='npm start', port_arg='env:PORT', install_commands=[]),
        {'id': 'p', 'dev_process': None}, AppState())
    process_manager.start_with_config(
        'p', tmp_path, _config(type='nextjs', port_arg='cli:-p', install_commands=[]),
        {'id': 'p', 'dev_process': None}, AppState())

    assert len(vite) == 4
    for argv in vite:
        assert '--strictPort' in argv, argv
        assert argv[argv.index('--port') + 1].isdigit() and argv[-2:] == ['--host', '127.0.0.1']
    for argv in argvs[4:]:
        assert '--strictPort' not in argv, argv


@posix_only
def test_restart_onto_a_port_taken_by_another_program_reports_unavailable(env):
    """Real processes: after an edit the old server is gone and another
    program holds its port. The answer on that port is not this preview's,
    so the restart reports the preview unavailable and starts nothing."""
    root = env.make_project('p')
    foreign = _foreign_listener()
    taken = foreign.getsockname()[1]
    project: dict = {}
    try:
        old = subprocess.Popen([sys.executable, '-c', 'pass'])
        old.wait(timeout=10)
        project.update({'id': 'p', 'port': taken, 'dev_process': old})
        chunks = list(process_manager.restart_dev_server_after_change(project, root, 'TEST'))
        events = [json.loads(c[len('data: '):]) for c in chunks]

        assert [e['status'] for e in events] == ['restarting', 'preview_unavailable'], events
        assert f'already using port {taken}' in events[-1]['message']
        assert project['port'] is None and project['dev_process'] is None
        assert len(env.pids.read_text(encoding='utf-8').split()) == 1  # the install only
        with socket.create_connection(('127.0.0.1', taken), timeout=1):
            pass  # the other program's listener is untouched
    finally:
        foreign.close()
        spawned = project.get('dev_process')
        if spawned is not None and spawned is not old:
            process_manager.kill_process_tree(spawned)


@posix_only
def test_start_on_a_port_taken_meanwhile_is_typed_and_a_retry_succeeds(env, monkeypatch):
    """Real processes: the chosen port is taken before the server binds it.
    The start fails with a typed error and no URL; the next start succeeds."""
    env.make_project('p')
    foreign = _foreign_listener()
    taken = foreign.getsockname()[1]
    ports = iter([taken])
    real_free_port = process_manager._find_free_port
    monkeypatch.setattr(process_manager, '_find_free_port', lambda: next(ports, None) or real_free_port())
    try:
        with pytest.raises(PreviewStartError) as caught:
            _start(env)
        assert caught.value.kind == 'PortInUse'
        body, status = caught.value.to_response()
        assert status == 500 and body['type'] == 'PortInUse' and 'free port' in body['hint']
        project = env.state.get_project('p')
        assert project['port'] is None and project['dev_process'] is None
        assert not env.pids.exists() or env.pids.read_text(encoding='utf-8').split() == []

        result = _start(env)
        retried = env.state.get_project('p')
        assert retried is not None and result['port'] != taken
        assert retried['dev_process'].poll() is None and process_manager._port_accepts(result['port'])
    finally:
        foreign.close()


@posix_only
@pytest.mark.parametrize('kind', ['generated', 'configured'])
def test_spawn_failure_is_typed_json_and_a_retry_succeeds(env, flask_app, monkeypatch, kind):
    """A dev server that cannot be spawned (here: npm not executable) gets
    the typed JSON error, not an HTML 500, leaves nothing running, and the
    next start works once the launcher is fixed."""
    import app as app_module
    monkeypatch.setattr(app_module, 'app_state', env.state)
    # Render errors the way the packaged app does instead of re-raising.
    monkeypatch.setitem(flask_app.config, 'PROPAGATE_EXCEPTIONS', False)
    project_id = 'imp' if kind == 'configured' else 'p'
    env.make_project(project_id)
    if kind == 'configured':
        _register_import(env, project_id)
    env.npm.chmod(0o644)

    with flask_app.test_client() as client:
        response = client.post(f'/api/projects/{project_id}/start')
        assert response.status_code == 500
        assert response.is_json, response.get_data(as_text=True)[:200]
        body = response.get_json()
        assert body['type'] == 'PreviewLaunchFailed'
        assert 'could not be started' in body['error'] and body['hint'] == 'Retry the preview.'
        # The program is named without its folder.
        assert body['error'] == 'The preview server could not be started: npm could not be run (permission denied).'
        assert str(env.npm.parent) not in json.dumps(body)
        project = env.state.get_project(project_id)
        assert project['port'] is None and project['dev_process'] is None
        assert _lock_is_free(env.state, project_id)

        env.npm.chmod(0o755)
        retry = client.post(f'/api/projects/{project_id}/start')

    assert retry.status_code == 200, retry.get_data(as_text=True)[:200]
    retried = env.state.get_project(project_id)
    assert retried is not None and retried['port'] == retry.get_json()['port']
    assert retried['dev_process'].poll() is None


@pytest.mark.parametrize('exc, expected', [
    (FileNotFoundError(2, 'No such file or directory', '/Users/someone/bin/pnpm'),
     'The preview server could not be started: pnpm was not found.'),
    (PermissionError(13, 'Permission denied', '/Users/someone/bin/yarn'),
     'The preview server could not be started: yarn could not be run (permission denied).'),
    (FileNotFoundError(2, 'No such file or directory'),
     'The preview server could not be started: the start command was not found.'),
    (OSError('/Users/someone/proj: spawn failed'),
     f'The preview server could not be started. {process_manager.APP_LOG_HINT}'),
    (ValueError('embedded null byte in /Users/someone/proj'),
     f'The preview server could not be started. {process_manager.APP_LOG_HINT}'),
], ids=['missing', 'not-executable', 'no-filename', 'other-oserror', 'not-oserror'])
def test_a_launch_failure_names_the_program_but_never_its_folder(monkeypatch, caplog, exc, expected):
    def failing_popen(argv, **kwargs):
        raise exc

    monkeypatch.setattr(process_manager.subprocess, 'Popen', failing_popen)
    with pytest.raises(PreviewStartError) as caught:
        process_manager._spawn_dev_server(['/Users/someone/bin/pnpm', 'run', 'dev'])
    assert caught.value.kind == 'PreviewLaunchFailed'
    assert caught.value.message == expected
    assert caught.value.hint == 'Retry the preview.'
    assert '/Users/someone' not in json.dumps(caught.value.to_response()[0])
    assert str(exc) in caplog.text


# ---------------------------------------------------------------------------
# m5: only this launch's process group may answer for the preview
# ---------------------------------------------------------------------------
#
# Real processes. Another program (this test process) starts listening on a
# dev server's port after every pre-spawn check, while the stub server is
# still asleep; the stub then tries to bind, gets EADDRINUSE and exits, as
# Vite does with --strictPort. An alive child plus a port that accepts is
# not proof: no URL may name that port.

_LSOF_PATHS = ('/usr/sbin/lsof', '/usr/bin/lsof', '/bin/lsof')
_LSOF = next((p for p in _LSOF_PATHS if os.access(p, os.X_OK)), '')
needs_lsof = pytest.mark.skipif(not _LSOF, reason='no lsof to attribute a listener independently')


def _listening_groups(port: int) -> set[int]:
    """Process groups with a TCP listener on ``port``, by lsof, independent of the code under test."""
    out = subprocess.run([_LSOF, '-nP', '-w', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fpg'],
                         capture_output=True, text=True, encoding='utf-8', timeout=10).stdout
    return {int(line[1:]) for line in out.splitlines() if line.startswith('g')}


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(('::1', 0))
        return True
    except OSError:
        return False


@pytest.fixture
def foreign_on_spawn(monkeypatch):
    """Right after the next dev server is spawned, bind another program's
    listener on its ``--port``: after the pre-spawn check, before the stub
    (asleep for ``dev_delay``) tries to bind."""
    real_popen = subprocess.Popen
    hook = SimpleNamespace(armed=1, host='127.0.0.1', sockets=[], ports=[])

    def popen(argv, *args, **kwargs):
        child = real_popen(argv, *args, **kwargs)
        argv = [str(a) for a in argv]
        if hook.armed and argv[1:3] == ['run', 'dev'] and '--port' in argv:
            hook.armed -= 1
            port = int(argv[argv.index('--port') + 1])
            family = socket.AF_INET6 if ':' in hook.host else socket.AF_INET
            listener = socket.socket(family, socket.SOCK_STREAM)
            listener.bind((hook.host, port))
            listener.listen(8)
            hook.sockets.append(listener)
            hook.ports.append(port)
        return child

    monkeypatch.setattr(subprocess, 'Popen', popen)
    yield hook
    for listener in hook.sockets:
        listener.close()


def _foreign_host(host: str) -> str:
    if ':' in host and not _ipv6_loopback():
        pytest.skip('no IPv6 loopback')
    return host


def _stub_pids_alive(env) -> list[int]:
    alive = []
    for line in (env.pids.read_text(encoding='utf-8').split() if env.pids.exists() else []):
        try:
            os.kill(int(line), 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        alive.append(int(line))
    return alive


@posix_only
@needs_lsof
@pytest.mark.parametrize('foreign', ['127.0.0.1', '::1'])
@pytest.mark.parametrize('launch', ['generated', 'configured'])
def test_a_listener_that_appears_after_the_precheck_is_never_advertised(env, foreign_on_spawn, launch, foreign):
    """The start endpoint (a generated project, a configured import): a
    listener of another program on the chosen port, on either loopback
    address that ``localhost`` can name, is a typed error and no URL. The
    other program is left alone, and the next start works."""
    foreign_on_spawn.host = _foreign_host(foreign)
    project_id = 'imp' if launch == 'configured' else 'p'
    env.make_project(project_id)
    if launch == 'configured':
        _register_import(env, project_id)
    env.control(dev_delay=1.0)

    try:
        result = _start(env, project_id)
    except PreviewStartError as exc:
        error = exc
    else:
        pytest.fail(f"advertised {result['url']} while another program listens on "
                    f"{foreign}:{foreign_on_spawn.ports}")

    (taken,) = foreign_on_spawn.ports
    # PortInUse when lsof names the other program; PreviewExited if lsof
    # could not answer before the stub gave up. Either way: typed, no URL.
    assert error.kind in ('PortInUse', 'PreviewExited'), (error.kind, error.message)
    assert error.kind != 'PortInUse' or f'port {taken}' in error.message
    project = env.state.get_project(project_id)
    assert project['port'] is None and project['dev_process'] is None
    assert _lock_is_free(env.state, project_id)
    assert _stub_pids_alive(env) == []  # this launch's server was stopped
    with socket.create_connection((foreign, taken), timeout=1):
        pass  # the other program's listener is untouched

    retry = _start(env, project_id)
    served = env.state.get_project(project_id)['dev_process']
    assert retry['port'] != taken and _listening_groups(retry['port']) == {served.pid}


@posix_only
@needs_lsof
@pytest.mark.parametrize('foreign', ['127.0.0.1', '::1'])
def test_a_restart_never_advertises_a_listener_that_appears_after_the_precheck(env, foreign_on_spawn, foreign):
    """After a saved edit or build: the restart reports the preview
    unavailable, clears the port, and stops only its own servers."""
    foreign_on_spawn.host = _foreign_host(foreign)
    root = env.make_project('p')
    env.control(dev_delay=1.0)
    # The server the restart replaces: this test's own process group.
    old = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
    project: dict = {'id': 'p', 'port': process_manager._find_free_port(), 'dev_process': old}
    try:
        chunks = list(process_manager.restart_dev_server_after_change(project, root, 'TEST'))
        events = [json.loads(c[len('data: '):]) for c in chunks]

        assert [e['status'] for e in events] == ['restarting', 'preview_unavailable'], events
        (taken,) = foreign_on_spawn.ports
        message = events[-1]['message']
        assert f'port {taken}' in message or 'stopped (exit code' in message, message
        assert project['port'] is None and project['dev_process'] is None
        assert old.poll() is not None
        assert _stub_pids_alive(env) == []
        with socket.create_connection((foreign, taken), timeout=1):
            pass
    finally:
        for proc in (old, project.get('dev_process')):
            if proc is not None and proc.poll() is None:
                process_manager.kill_process_tree(proc)


@posix_only
@needs_lsof
@pytest.mark.parametrize('foreign', ['127.0.0.1', '::1'])
def test_the_builds_first_server_never_names_a_port_another_program_answers_on(env, foreign_on_spawn, foreign):
    """The build's first server: the port it returns (the one preview_ready
    names) is never one another program answers on; it is served by this
    build's own process group."""
    import kiro_integration
    foreign_on_spawn.host = _foreign_host(foreign)
    root = env.make_project('p')
    env.control(dev_delay=1.0)
    run = kiro_integration._BuildRun()
    try:
        port = kiro_integration._start_dev_server(run, root, str(env.npm))

        (taken,) = foreign_on_spawn.ports
        assert port != taken, f'preview_ready would name port {taken}, where another program answers'
        assert run.dev_process is not None and run.dev_process.poll() is None
        assert _listening_groups(port) == {run.dev_process.pid}
    finally:
        if run.dev_process is not None:
            process_manager.kill_process_tree(run.dev_process)


@posix_only
@needs_lsof
def test_a_running_entry_is_not_reused_when_another_program_answers_on_its_port(env):
    """Already running: this project's child is alive, but the answer on its
    port comes from someone else. That port is not reused: the child is
    stopped, the other program is left alone, and a fresh server starts."""
    env.make_project('p')
    foreign = _foreign_listener()
    taken = foreign.getsockname()[1]
    # This project's child: alive, in its own group, not listening anywhere.
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
    try:
        env.state.set_project('p', {'id': 'p', 'path': str(env.projects / 'p'), 'status': 'built',
                                    'port': taken, 'dev_process': child})

        result = _start(env)

        assert result['port'] != taken, f"reused {result['url']}, answered by another program"
        served = env.state.get_project('p')['dev_process']
        assert served is not child and _listening_groups(result['port']) == {served.pid}
        assert child.poll() is not None
        with socket.create_connection(('127.0.0.1', taken), timeout=1):
            pass
    finally:
        foreign.close()
        if child.poll() is None:
            process_manager.kill_process_tree(child)


@posix_only
@needs_lsof
def test_a_listener_in_a_child_of_the_launched_server_is_its_own(env):
    """npm -> vite: the listener is a descendant in the launched group, not
    the launched process itself. That is this launch's preview."""
    env.make_project('p')
    env.control(dev_mode='fork')
    result = _start(env)
    launched = env.state.get_project('p')['dev_process']
    assert _listening_groups(result['port']) == {launched.pid}
    listeners = subprocess.run([_LSOF, '-nP', '-w', f"-iTCP:{result['port']}", '-sTCP:LISTEN', '-Fp'],
                               capture_output=True, text=True, encoding='utf-8', timeout=10).stdout
    assert f'p{launched.pid}\n' not in listeners  # served by the forked child, not the launcher


class _Leader:
    """A launched dev server leading process group 700."""

    pid = 700

    def poll(self):
        return None


def _owner_with(monkeypatch, *, answers, lsof_out='', code=0, lsof='/usr/sbin/lsof', platform='darwin',
                raises=None):
    """``_listener_owner`` for a given probe answer and lsof output, no real processes."""
    calls: list = []

    def run(argv, **kwargs):
        calls.append(argv)
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(argv, code, stdout=lsof_out, stderr='')

    monkeypatch.setattr(process_manager, '_loopback_answers',
                        lambda port, hosts=('127.0.0.1', '::1'): set(answers) & set(hosts))
    monkeypatch.setattr(process_manager, '_lsof_executable', lambda: lsof)
    monkeypatch.setattr(process_manager.sys, 'platform', platform)
    monkeypatch.setattr(process_manager.subprocess, 'run', run)
    return process_manager._listener_owner(_Leader(), 5999), calls  # 5999 is a stand-in


@pytest.mark.parametrize('answers, lsof_out, expected', [
    # The launched group serves every address that answers.
    ({'127.0.0.1'}, 'p701\ng700\nf20\nn127.0.0.1:5999\n', 'child'),
    # Wildcards of both families; one family's wildcard proves only its own
    # loopback address (test_preview_address_family.py).
    ({'127.0.0.1', '::1'}, 'p701\ng700\nf20\ntIPv4\nn*:5999\nf21\ntIPv6\nn*:5999\n', 'child'),
    ({'127.0.0.1', '::1'}, 'p701\ng700\nf20\ntIPv6\nn*:5999\n', 'none'),
    ({'127.0.0.1', '::1'}, 'p701\ng700\nf20\nn127.0.0.1:5999\nf21\nn[::1]:5999\n', 'child'),
    # Another process listens on the port, on the same or the other address.
    ({'127.0.0.1'}, 'p701\ng700\nf20\nn127.0.0.1:5999\np900\ng900\nf3\nn[::1]:5999\n', 'other'),
    ({'127.0.0.1'}, 'p900\ng900\nf3\nn127.0.0.1:5999\n', 'other'),
    ({'127.0.0.1'}, 'p900\nf3\nn127.0.0.1:5999\n', 'other'),  # group not reported: not ours
    # An answer with no listener lsof can see (another user's), or none yet.
    ({'127.0.0.1', '::1'}, 'p701\ng700\nf20\nn127.0.0.1:5999\n', 'none'),
    ({'127.0.0.1'}, '', 'none'),
])
def test_listener_owner_decides_from_the_groups_and_addresses_that_answer(monkeypatch, answers, lsof_out,
                                                                          expected):
    owner, calls = _owner_with(monkeypatch, answers=answers, lsof_out=lsof_out, code=0 if lsof_out else 1)
    assert owner == expected
    (argv,) = calls
    assert argv[0] == '/usr/sbin/lsof' and '-iTCP:5999' in argv and '-sTCP:LISTEN' in argv
    assert any(a.startswith('-F') and 't' in a for a in argv), 'the family (file type) is requested'


def test_listener_owner_does_not_run_lsof_when_nothing_answers(monkeypatch):
    owner, calls = _owner_with(monkeypatch, answers=set())
    assert owner == 'none' and calls == []


@pytest.mark.parametrize('failure', [dict(code=2), dict(raises=OSError('gone')),
                                     dict(raises=subprocess.TimeoutExpired('lsof', 3))])
def test_a_failed_lsof_proves_nothing(monkeypatch, failure):
    owner, _ = _owner_with(monkeypatch, answers={'127.0.0.1'}, lsof_out='p701\ng700\nf20\nn127.0.0.1:5999\n',
                           **failure)
    assert owner == 'none'


@pytest.mark.parametrize('platform, expected', [('darwin', 'none'), ('linux', 'unchecked')])
def test_without_lsof_macos_fails_closed_and_other_platforms_fall_back(monkeypatch, platform, expected):
    """macOS ships lsof, so a Mac without it starts no preview. Windows (no
    lsof) and a Linux without it keep the previous rule: the child is alive
    and its port answers."""
    owner, calls = _owner_with(monkeypatch, answers={'127.0.0.1'}, lsof=None, platform=platform)
    assert owner == expected and calls == []


def test_lsof_is_only_run_from_a_fixed_system_path(monkeypatch, tmp_path):
    planted = tmp_path / 'lsof'
    planted.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    planted.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path))
    found = process_manager._lsof_executable()
    assert found is None or found in process_manager._LSOF_PATHS


@pytest.mark.parametrize('owner, expected', [('child', None), ('unchecked', None), ('other', 'PortInUse'),
                                             ('none', 'PreviewNotReady')])
def test_wait_for_preview_advertises_only_this_launchs_listener(monkeypatch, owner, expected):
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: owner)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    failure = process_manager._wait_for_preview(_Leader(), 5999, 0.05)
    assert (failure.kind if failure else None) == expected


# ---------------------------------------------------------------------------
# Restart after an edit: Vite cache (A2) and preview status (M3)
# ---------------------------------------------------------------------------

class _Proc:
    def __init__(self, exit_code=None):
        self.pid = 4242
        self.exit_code = exit_code

    def poll(self):
        return self.exit_code


@pytest.fixture
def restart_env(monkeypatch):
    calls = SimpleNamespace(install_codes=[0], killed=[], spawned=[], ready=True, new_exit=None)

    def run(argv, **kwargs):
        code = calls.install_codes.pop(0) if len(calls.install_codes) > 1 else calls.install_codes[0]
        return subprocess.CompletedProcess(argv, code, stdout='', stderr='npm ERR! offline\n' if code else '')

    def popen(argv, **kwargs):
        proc = _Proc(calls.new_exit)
        calls.spawned.append(proc)
        return proc

    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager, 'kill_process_tree', calls.killed.append)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager.subprocess, 'run', run)
    monkeypatch.setattr(process_manager.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: calls.ready)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')  # fake children
    # 5999 is a stand-in: never probe a fixed port on this machine.
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None, raising=False)
    monkeypatch.setattr(process_manager, 'PREVIEW_READY_TIMEOUT_S', 0.05)
    return calls


def _restart(project_path: Path, project: dict | None = None) -> tuple[dict, list[dict]]:
    project = project or {'id': 'p', 'port': 5999, 'dev_process': _Proc()}
    chunks = list(process_manager.restart_dev_server_after_change(project, project_path, 'TEST'))
    return project, [json.loads(c[len('data: '):]) for c in chunks]


def test_restart_removes_a_plain_vite_cache(tmp_path, restart_env):
    project = tmp_path / 'p'
    cache = project / 'node_modules' / '.vite' / 'deps'
    cache.mkdir(parents=True)
    (cache / 'chunk.js').write_text('x', encoding='utf-8')
    (project / 'node_modules' / 'keep.txt').write_text('kept', encoding='utf-8')

    _restart(project)

    assert not (project / 'node_modules' / '.vite').exists()
    assert (project / 'node_modules' / 'keep.txt').read_text(encoding='utf-8') == 'kept'


def _outside_cache(tmp_path: Path) -> Path:
    outside = tmp_path / 'outside'
    (outside / '.vite' / 'deps').mkdir(parents=True)
    (outside / '.vite' / 'deps' / 'chunk.js').write_text('outside', encoding='utf-8')
    return outside


def test_restart_leaves_a_cache_behind_a_linked_node_modules(tmp_path, restart_env):
    outside = _outside_cache(tmp_path)
    project = tmp_path / 'p'
    project.mkdir()
    (project / 'node_modules').symlink_to(outside, target_is_directory=True)

    _, events = _restart(project)

    assert (outside / '.vite' / 'deps' / 'chunk.js').read_text(encoding='utf-8') == 'outside'
    assert (project / 'node_modules').is_symlink()
    # The edit's restart carried on regardless.
    assert len(restart_env.spawned) == 1
    assert [e['status'] for e in events] == ['restarting']


def test_restart_leaves_a_linked_vite_cache_outside(tmp_path, restart_env):
    outside = _outside_cache(tmp_path)
    project = tmp_path / 'p'
    (project / 'node_modules').mkdir(parents=True)
    (project / 'node_modules' / '.vite').symlink_to(outside / '.vite', target_is_directory=True)

    _, events = _restart(project)

    assert (outside / '.vite' / 'deps' / 'chunk.js').read_text(encoding='utf-8') == 'outside'
    assert (project / 'node_modules' / '.vite').is_symlink()
    assert len(restart_env.spawned) == 1
    assert [e['status'] for e in events] == ['restarting']


def test_restart_cache_check_error_never_fails_the_edit(tmp_path, restart_env, monkeypatch):
    project = tmp_path / 'p'
    (project / 'node_modules' / '.vite').mkdir(parents=True)

    def denied(self):
        raise PermissionError('denied')

    monkeypatch.setattr(Path, 'is_dir', denied)
    _, events = _restart(project)
    assert [e['status'] for e in events] == ['restarting']
    assert len(restart_env.spawned) == 1


def test_restart_without_a_cache_is_fine(tmp_path, restart_env):
    project = tmp_path / 'p'
    project.mkdir()
    _, events = _restart(project)
    assert [e['status'] for e in events] == ['restarting']


def test_restart_install_failure_warns_then_recovers(tmp_path, restart_env):
    restart_env.install_codes = [1]
    project, events = _restart(tmp_path)

    assert [e['status'] for e in events] == ['restarting', 'warning']
    assert 'npm install failed with exit code 1' in events[1]['message']
    assert project['port'] == 5999
    assert project['dev_process'] is restart_env.spawned[0]


def test_restart_final_failure_reports_preview_unavailable(tmp_path, restart_env):
    restart_env.install_codes = [1]
    restart_env.new_exit = 1
    project, events = _restart(tmp_path)

    assert [e['status'] for e in events] == ['restarting', 'warning', 'preview_unavailable']
    assert 'stopped (exit code 1)' in events[-1]['message']
    assert project['port'] is None and project['dev_process'] is None
    assert restart_env.spawned[0] in restart_env.killed


def test_restart_silent_server_is_stopped_and_reported(tmp_path, restart_env):
    restart_env.ready = False
    project, events = _restart(tmp_path)

    assert [e['status'] for e in events] == ['restarting', 'preview_unavailable']
    assert 'did not accept connections' in events[-1]['message']
    assert project['port'] is None
    assert restart_env.spawned[0] in restart_env.killed


@pytest.mark.parametrize('where', ['spawn', 'kill', 'cache', 'install', 'wait'])
def test_restart_step_error_reports_preview_unavailable(tmp_path, restart_env, monkeypatch, caplog, where):
    """M3: an exception from any restart step (not just a child that starts
    and exits) becomes preview_unavailable with the port and process cleared,
    so a chat edit, rewind or build keeps its saved source and can retry.
    The message is fixed text; the exception's own text goes to the app log."""
    def broken(*a, **k):
        raise (OSError if where == 'spawn' else RuntimeError)(f'{where} failed')

    target = {'spawn': (process_manager.subprocess, 'Popen'),
              'kill': (process_manager, 'kill_process_tree'),
              'cache': (process_manager, '_remove_vite_cache'),
              'install': (process_manager, '_run_install'),
              'wait': (process_manager, '_wait_for_preview')}[where]
    monkeypatch.setattr(*target, broken)
    old = _Proc()
    project, events = _restart(tmp_path, {'id': 'p', 'port': 5999, 'dev_process': old})

    assert [e['status'] for e in events] == ['restarting', 'preview_unavailable']
    assert events[-1]['message'] == (f'The preview server could not be started. {process_manager.APP_LOG_HINT} '
                                     'Retry the preview.')
    assert f'{where} failed' in caplog.text
    assert project['port'] is None and project['dev_process'] is None
    if where == 'wait':
        # The launched child is stopped; the old server was already stopped once.
        assert restart_env.killed == [old, restart_env.spawned[0]]
    elif where not in ('kill',):
        assert restart_env.killed == [old]


@pytest.mark.parametrize(('where', 'exc', 'expected'), [
    ('spawn', PermissionError(errno.EACCES, 'Permission denied', '/Users/someone/node/bin/npm'),
     'The preview server could not be started: npm could not be run (permission denied).'),
    ('spawn', FileNotFoundError(errno.ENOENT, 'No such file or directory', '/Users/someone/node/bin/npm'),
     'The preview server could not be started: npm was not found.'),
    ('kill', PermissionError(errno.EPERM, 'Operation not permitted', '/Users/someone/proj'), None),
    ('cache', FileNotFoundError(errno.ENOENT, 'No such file or directory', '/Users/someone/proj'), None),
    ('install', PermissionError(errno.EACCES, 'Permission denied', '/Users/someone/proj'), None),
], ids=['spawn-eacces', 'spawn-enoent', 'kill-eperm', 'cache-enoent', 'install-eacces'])
def test_restart_names_the_program_only_when_the_launch_itself_fails(tmp_path, restart_env, monkeypatch, caplog,
                                                                     where, exc, expected):
    """Only Popen's ENOENT/EACCES/EPERM is about the program. The same errno
    from the kill (a killpg EPERM) or a missing folder is not, so those steps
    get the fixed text rather than "<name> was not found"."""
    def broken(*a, **k):
        raise exc

    target = {'spawn': (process_manager.subprocess, 'Popen'),
              'kill': (process_manager, 'kill_process_tree'),
              'cache': (process_manager, '_remove_vite_cache'),
              'install': (process_manager, '_run_install')}[where]
    monkeypatch.setattr(*target, broken)
    project, events = _restart(tmp_path)

    assert [e['status'] for e in events] == ['restarting', 'preview_unavailable']
    shown = expected or f'The preview server could not be started. {process_manager.APP_LOG_HINT}'
    assert events[-1]['message'] == f'{shown} Retry the preview.'
    assert '/Users/someone' not in json.dumps(events)
    assert str(exc) in caplog.text
    assert project['port'] is None and project['dev_process'] is None


def test_tcp_self_connect_is_not_a_listener(monkeypatch):
    """Probing an unbound ephemeral port can connect a socket to itself;
    that must not count as the dev server being ready."""

    class SelfConnected:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def getsockname(self):
            return ('127.0.0.1', 50123)

        def getpeername(self):
            return ('127.0.0.1', 50123)

    monkeypatch.setattr(process_manager.socket, 'create_connection', lambda *a, **k: SelfConnected())
    assert process_manager._port_accepts(50123) is False


# ---------------------------------------------------------------------------
# 4.0.8: a preview that never answers on its port logs the port it opened
# ---------------------------------------------------------------------------

def test_a_preview_that_listens_elsewhere_is_logged_with_its_port(monkeypatch, caplog):
    """4.0.7's timeout said only that nothing answered; the port the server
    did open (Vite's default, for a config without the port flag) says why."""
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout='p4321\nf12\nn[::1]:5173\n', stderr='')

    class Child:
        pid = 4321

    monkeypatch.setattr(process_manager, '_lsof_executable', lambda: '/usr/sbin/lsof')
    monkeypatch.setattr(process_manager.subprocess, 'run', run)
    failure = process_manager.PreviewStartError('PreviewNotReady', 'not ready', 'Retry the preview.')

    with caplog.at_level('ERROR'):
        process_manager._log_not_ready('p', Child(), 54321, failure)

    (argv,) = calls
    assert argv[argv.index('-g') + 1] == '4321'
    assert 'listens on 5173, not on the assigned port 54321' in caplog.text


def test_only_a_not_ready_preview_is_looked_up(monkeypatch):
    monkeypatch.setattr(process_manager, '_lsof_executable', lambda: '/usr/sbin/lsof')
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda *a, **k: pytest.fail('lsof must not run for other failures'))

    class Child:
        pid = 4321

    failure = process_manager.PreviewStartError('PreviewExited', 'stopped', 'Retry the preview.')
    process_manager._log_not_ready('p', Child(), 54321, failure)


def _writer(code: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def test_the_output_tail_keeps_only_the_last_lines_each_cut_short():
    child = _writer("import sys\n"
                    "for i in range(100): print(f'line {i}')\n"
                    "print('x' * 1000, flush=True)\n"
                    "sys.stderr.write('stderr last\\n')")
    tail = process_manager._OutputTail(child.stdout)
    child.wait(timeout=10)

    lines = tail.lines()

    assert len(lines) == process_manager._OUTPUT_TAIL_LINES
    assert lines[-1] == 'stderr last'
    assert lines[-2] == 'x' * process_manager._OUTPUT_LINE_CHARS
    assert lines[0] == f'line {102 - process_manager._OUTPUT_TAIL_LINES}'  # 100 + 2 lines written


def test_the_output_tail_keeps_a_chatty_server_from_blocking_on_a_full_pipe():
    """Nobody reads the pipe but the tail's thread: without it, a server that
    writes more than the pipe holds stops at its next write."""
    child = _writer("import sys\nfor _ in range(64): sys.stdout.write('y' * 16383 + '\\n')\nsys.stdout.flush()")
    tail = process_manager._OutputTail(child.stdout)

    assert child.wait(timeout=20) == 0
    assert tail.lines()[-1] == 'y' * process_manager._OUTPUT_LINE_CHARS


def test_a_configured_start_that_fails_logs_the_servers_output_not_the_client(tmp_path, monkeypatch, caplog):
    """4.0.7 discarded the output of an imported project's dev server, so a
    start that failed left no account of why in the app log."""
    spawned = []
    real_popen = subprocess.Popen

    def popen(argv, **kwargs):
        spawned.append(kwargs)
        return real_popen([sys.executable, '-c', "print('Error: Cannot find module vite')\nraise SystemExit(1)"],
                          **kwargs)

    monkeypatch.setattr(process_manager.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager.shutil, 'which', lambda name: f'/fake/{name}')
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None)
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: proc.wait(timeout=10))
    project = {'id': 'p', 'dev_process': None, 'port': None}

    with caplog.at_level('ERROR'), pytest.raises(PreviewStartError) as caught:
        process_manager.start_with_config('p', tmp_path, _config(install_commands=[]), project, AppState())

    (kwargs,) = spawned
    assert kwargs['stdout'] is subprocess.PIPE and kwargs['stderr'] is subprocess.STDOUT
    assert caught.value.kind == 'PreviewExited'
    assert "the preview server's last output:\nError: Cannot find module vite" in caplog.text
    assert 'Cannot find module' not in f'{caught.value.message} {caught.value.hint}'
    assert project['dev_process'] is None


# ---------------------------------------------------------------------------
# 4.0.8: an imported project restarts with its own run config after an edit
# ---------------------------------------------------------------------------

@pytest.fixture
def imported_restart(restart_env, monkeypatch):
    seen = SimpleNamespace(launches=[], installs=[])

    def popen(argv, **kwargs):
        seen.launches.append((argv, kwargs))
        return _Proc(restart_env.new_exit)

    def run(argv, **kwargs):
        seen.installs.append((argv, kwargs.get('cwd')))
        return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

    monkeypatch.setattr(process_manager.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager.subprocess, 'run', run)
    monkeypatch.setattr(process_manager.shutil, 'which', lambda name: f'/fake/{name}')
    return seen


def test_an_imported_nextjs_project_restarts_with_its_own_command_folder_and_port(tmp_path, imported_restart):
    """4.0.7 restarted every project after a chat edit as `npm install` and
    `npm run dev -- --port P --strictPort --host 127.0.0.1` in the project
    root, which a Next.js (or pnpm, or subfolder) import does not run."""
    root = tmp_path / 'p'
    (root / 'web').mkdir(parents=True)
    config = {'type': 'nextjs', 'dev_command': 'pnpm dev', 'dev_cwd': 'web', 'port_arg': None,
              'install_commands': [{'cmd': 'pnpm install', 'cwd': 'web'}]}

    _project, events = _restart(root, {'id': 'p', 'port': 5999, 'dev_process': _Proc(), 'config': config})

    assert imported_restart.installs == [(['/fake/pnpm', 'install'], str(root / 'web'))]
    (argv, kwargs), = imported_restart.launches
    assert argv == ['/fake/pnpm', 'dev', '-p', '5999', '-H', '127.0.0.1']
    assert kwargs['cwd'] == str(root / 'web')
    assert not any(e.get('status') == 'preview_unavailable' for e in events), events


def test_an_imported_cra_project_restarts_with_the_port_in_its_environment(tmp_path, imported_restart):
    root = tmp_path / 'p'
    root.mkdir()
    config = {'type': 'cra', 'dev_command': 'npm start', 'port_arg': 'env:PORT',
              'install_commands': [{'cmd': 'npm install', 'cwd': '.'}]}

    _restart(root, {'id': 'p', 'port': 5999, 'dev_process': _Proc(), 'config': config})

    (argv, kwargs), = imported_restart.launches
    assert argv == ['/fake/npm', 'start']
    assert kwargs['env']['PORT'] == '5999'
    assert kwargs['env']['HOST'] == '127.0.0.1'


@pytest.mark.parametrize('cmd', ['npm ci', 'npm clean-install', 'npm --no-audit ci', 'bun ci'])
def test_a_restart_skips_a_clean_install_that_would_delete_working_dependencies(tmp_path, imported_restart, cmd):
    """npm ci deletes node_modules before it installs: re-run after every edit,
    a failed one (offline, a lockfile out of date) left no dependencies for
    the preview that the warning said would start with them."""
    root = tmp_path / 'p'
    (root / 'node_modules').mkdir(parents=True)
    config = {'type': 'vite', 'dev_command': 'npm run dev', 'port_arg': 'cli:--port',
              'install_commands': [{'cmd': cmd, 'cwd': '.'}]}

    _restart(root, {'id': 'p', 'port': 5999, 'dev_process': _Proc(), 'config': config})

    assert imported_restart.installs == []
    assert len(imported_restart.launches) == 1


def test_a_restart_runs_a_clean_install_where_nothing_is_installed(tmp_path, imported_restart):
    root = tmp_path / 'p'
    (root / 'web').mkdir(parents=True)
    (root / 'node_modules').mkdir()
    config = {'type': 'vite', 'dev_command': 'npm run dev', 'dev_cwd': 'web', 'port_arg': 'cli:--port',
              'install_commands': [{'cmd': 'npm ci', 'cwd': 'web'}, {'cmd': 'pnpm install', 'cwd': '.'}]}

    _restart(root, {'id': 'p', 'port': 5999, 'dev_process': _Proc(), 'config': config})

    # web/ has no node_modules, so npm ci runs there; an incremental install
    # always runs, since an edit may have added a package.
    assert imported_restart.installs == [(['/fake/npm', 'ci'], str(root / 'web')),
                                         (['/fake/pnpm', 'install'], str(root))]


@posix_only
def test_a_restart_in_a_linked_subfolder_leaves_its_vite_cache_alone(tmp_path, imported_restart, caplog):
    """The cache cleanup skips links below the project root, a linked
    dev_cwd included, as `_remove_vite_cache` documents."""
    root = tmp_path / 'p'
    cache = root / 'web' / 'node_modules' / '.vite'
    cache.mkdir(parents=True)
    (root / 'app').symlink_to(root / 'web', target_is_directory=True)
    config = {'type': 'vite', 'dev_command': 'npm run dev', 'dev_cwd': 'app', 'port_arg': 'cli:--port',
              'install_commands': []}

    with caplog.at_level('WARNING'):
        _restart(root, {'id': 'p', 'port': 5999, 'dev_process': _Proc(), 'config': config})

    assert cache.is_dir()
    assert 'Skipping Vite cache cleanup' in caplog.text


def test_a_project_without_a_run_config_still_restarts_as_vite(tmp_path, imported_restart):
    root = tmp_path / 'p'
    root.mkdir()

    _restart(root)

    assert imported_restart.installs == [(['/fake/npm', 'install'], str(root))]
    (argv, kwargs), = imported_restart.launches
    assert argv == ['/fake/npm', 'run', 'dev', '--', '--port', '5999', '--strictPort', '--host', '127.0.0.1']
    assert kwargs['env'] is None
