# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A preview URL names only an address its own server is proven to serve.

- A project preview's URL says ``localhost``, which a browser may resolve
  to 127.0.0.1 or ::1: every loopback address that answers on the port must
  be one of the launched server's own listeners.
- A version preview's URL names 127.0.0.1, so that address is the one that
  has to answer and be the server's; an answer on ::1 does not reach it.
- Listener evidence (lsof) counts by address family: an IPv4 wildcard
  listener proves 127.0.0.1 only and an IPv6 wildcard proves ::1 only.
  lsof cannot tell whether an IPv6 socket also accepts IPv4.
- So a configured Next.js import is started with ``-H 127.0.0.1``: without
  it next dev listens on one dual-stack socket on '::' (every interface),
  whose IPv6 wildcard proves only ::1, and the import never previewed.

The servers are a stub npm (a Python script) in a temp directory that
listens on the loopback addresses a test names and answers ``owned``. The
other program is a socket in this test process that answers ``other``.
Where a test needs that program to be invisible to lsof (another user's
process), or needs a wildcard listener (never bound for real: it would be
reachable from the network), the code's lsof call for that one port still
runs, and its output is filtered and rewritten before the code sees it.
Every process a test starts is stopped at teardown, and nothing binds a
fixed port.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import process_manager
import project_catalog
import project_files
import snapshot_service
import version_preview_service as vps
from errors import ApiError
from process_manager import PreviewStartError
from state import AppState

_LSOF_PATHS = ('/usr/sbin/lsof', '/usr/bin/lsof', '/bin/lsof')
_LSOF = next((p for p in _LSOF_PATHS if os.access(p, os.X_OK)), '')
real_processes = pytest.mark.skipif(sys.platform == 'win32' or not _LSOF,
                                    reason='POSIX process groups, a stub npm and lsof')


@pytest.mark.parametrize('find_port', [process_manager._find_free_port, vps._find_free_port])
def test_ephemeral_port_probe_uses_only_loopback(find_port, monkeypatch):
    bound = []
    class RecordingSocket(socket.socket):
        def bind(self, address):
            bound.append(address)
            assert address == ('127.0.0.1', 0)
            return super().bind(address)

    monkeypatch.setattr(socket, 'socket', RecordingSocket)
    assert find_port() > 0
    assert bound == [('127.0.0.1', 0)]


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(('::1', 0))
        return True
    except OSError:
        return False


needs_ipv6 = pytest.mark.skipif(not _ipv6_loopback(), reason='no IPv6 loopback')

STUB = r'''#!{python}
import json, selectors, socket, sys
args = sys.argv[1:]
if args[:2] != ['run', 'dev']:
    sys.exit(0)  # npm install: nothing to install
port = int(args[args.index('--port' if '--port' in args else '-p') + 1])
with open({control!r}, encoding='utf-8') as f:
    control = json.load(f)
hosts = control['hosts']
if '-H' in args and control.get('honor_host', True):
    hosts = [args[args.index('-H') + 1]]  # next dev's host flag
sel = selectors.DefaultSelector()
for host in hosts:
    family = socket.AF_INET6 if ':' in host else socket.AF_INET
    s = socket.socket(family, socket.SOCK_STREAM)
    if family == socket.AF_INET6:
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    try:
        s.bind((host, port))
    except OSError:
        sys.stderr.write(f"Error: Port {{port}} is already in use\n")
        sys.exit(1)
    s.listen(16)
    sel.register(s, selectors.EVENT_READ)
while True:
    for key, _ in sel.select():
        conn, _ = key.fileobj.accept()
        try:
            conn.sendall(b'owned')
        except OSError:
            pass
        conn.close()
'''


def _family(host: str) -> int:
    return socket.AF_INET6 if ':' in host else socket.AF_INET


class _Other:
    """Another program's listener: a socket in this test process that answers ``other``."""

    def __init__(self, host: str, port: int):
        self.sock = socket.socket(_family(host), socket.SOCK_STREAM)
        if ':' in host:
            self.sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        self.sock.bind((host, port))
        self.sock.listen(64)
        self.sock.settimeout(0.1)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                try:
                    conn.sendall(b'other')
                except OSError:
                    pass

    def close(self):
        self._stop.set()
        self._thread.join(timeout=5)
        self.sock.close()


def _who_answers(host: str, port: int) -> str | None:
    """'owned' (the stub server), 'other' (the other program) or None (nothing answers)."""
    try:
        with socket.create_connection((host, port), timeout=2) as conn:
            return conn.recv(16).decode('ascii') or None
    except OSError:
        return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _records(group: int, port: int, *listeners: tuple[str, str]) -> str:
    """lsof -F output: one process leading ``group`` with the given (family, address) listeners."""
    lines = [f'p{group}', f'g{group}']
    for fd, (family, address) in enumerate(listeners, start=20):
        lines += [f'f{fd}', f't{family}', f'n{address}:{port}']
    return '\n'.join(lines) + '\n'


@pytest.fixture
def servers(tmp_path, monkeypatch):
    """The stub npm, every dev server started through it, the other
    program's listeners, and ``on_spawn``: a hook run once, right after the
    next ``npm run dev`` spawn (after every pre-spawn port check)."""
    tools = tmp_path / 'tools'
    tools.mkdir()
    control = tools / 'control.json'
    npm = tools / 'npm'
    npm.write_text(STUB.format(python=sys.executable, control=str(control)), encoding='utf-8')
    npm.chmod(0o755)
    ns = SimpleNamespace(npm=str(npm), spawned=[], others=[], on_spawn=None)

    def listen_on(*hosts, honor_host=True):
        """The hosts a server binds by default. A ``-H`` host replaces them
        (as with next dev) unless ``honor_host`` is False."""
        control.write_text(json.dumps({'hosts': list(hosts), 'honor_host': honor_host}), encoding='utf-8')

    real_popen = subprocess.Popen

    def popen(argv, *args, **kwargs):
        child = real_popen(argv, *args, **kwargs)
        words = [str(a) for a in argv]
        if words[1:3] == ['run', 'dev']:
            ns.spawned.append(child)
            if ns.on_spawn is not None:
                hook, ns.on_spawn = ns.on_spawn, None
                hook(child, int(words[words.index('--port' if '--port' in words else '-p') + 1]))
        return child

    def other(host, port):
        listener = _Other(host, port)
        ns.others.append(listener)
        return listener

    def start(*hosts):
        """A server already running in its own process group, answering on ``hosts``."""
        port = _free_port()
        listen_on(*hosts)
        child = real_popen([str(npm), 'run', 'dev', '--', '--port', str(port)], start_new_session=True)
        ns.spawned.append(child)
        deadline = time.monotonic() + 10
        while not all(_who_answers(h, port) == 'owned' for h in hosts):
            assert child.poll() is None and time.monotonic() < deadline, 'the stub server did not start'
            time.sleep(0.05)
        return child, port

    monkeypatch.setattr(subprocess, 'Popen', popen)
    listen_on('127.0.0.1')
    ns.listen_on, ns.other, ns.start = listen_on, other, start
    yield ns
    for listener in ns.others:
        listener.close()
    for child in ns.spawned:
        if child.poll() is None:  # unreaped, so its group ID is still this test's
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=10)


def _as_seen(out: str, group: int, wildcard: bool | str) -> str:
    """Real lsof records as an unprivileged lsof would show them if every
    process outside ``group`` were another user's (invisible), and, with
    ``wildcard``, if the group's sockets were bound to the unspecified
    address of their own family (lsof prints ``*`` for both).

    With ``wildcard='dual-stack'``, a process of the group listening on
    both 127.0.0.1 and ::1 stands for one dual-stack socket on '::' (Node's
    default ``listen(port)``): lsof shows that as a single IPv6 ``*``
    record. Its other records are left as they are."""
    chunks: list[list[str]] = []
    for line in out.splitlines():
        if line.startswith('p') or not chunks:
            chunks.append([])
        chunks[-1].append(line)
    kept = []
    for chunk in chunks:
        if f'g{group}' not in chunk:
            continue
        names = [line[1:] for line in chunk if line.startswith('n')]
        if wildcard == 'dual-stack' and {n.rsplit(':', 1)[0] for n in names} == {'127.0.0.1', '[::1]'}:
            port = names[0].rsplit(':', 1)[1]
            kept += [line for line in chunk if line[:1] in ('p', 'g')] + ['f20', 'tIPv6', f'n*:{port}']
            continue
        for line in chunk:
            if wildcard is True and line.startswith('n'):
                line = 'n*:' + line.rsplit(':', 1)[1]
            kept.append(line)
    return ''.join(f'{line}\n' for line in kept)


@pytest.fixture
def lsof_view(monkeypatch):
    """``views[port] = (group, wildcard)``: the code's lsof call for ``port``
    runs for real and its output is passed through ``_as_seen``. Every other
    call is untouched."""
    views: dict = {}
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        words = [str(a) for a in argv]
        if words and words[0] in _LSOF_PATHS:
            for port, (group, wildcard) in views.items():
                if f'-iTCP:{port}' in words:
                    seen = _as_seen(real_run(argv, *args, **kwargs).stdout, group, wildcard)
                    return subprocess.CompletedProcess(argv, 0 if seen else 1, stdout=seen, stderr='')
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', run)
    return views


def _hide_and_show(servers, lsof_view, other_host, wildcard):
    """On the next spawn: the other program binds ``other_host`` on the
    server's port, invisible to lsof, which shows only the server's own
    listeners (as wildcards with ``wildcard``)."""
    def hook(child, port):
        servers.other(other_host, port)
        lsof_view[port] = (child.pid, wildcard)
    servers.on_spawn = hook


# ---------------------------------------------------------------------------
# Version preview: the URL names 127.0.0.1
# ---------------------------------------------------------------------------

@pytest.fixture
def history(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v1', encoding='utf-8')
    (root / 'node_modules' / '.bin').mkdir(parents=True)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda path: None)
    monkeypatch.setattr(vps, 'READY_TIMEOUT_S', 2.0)
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(root), 'status': 'built'})
    v0 = snapshot_service.create_version(root, 'first', 'build')
    return SimpleNamespace(root=root, state=state, v0=v0)


def _record_preview(history, process, port):
    ts = history.v0['timestamp']
    snapshot = history.root / '.history' / ts / 'project'
    history.state.get_project('proj')[vps.PREVIEW_KEY] = {
        'timestamp': ts, 'version': history.v0['version'], 'port': port, 'process': process,
        'snapshot_project': str(snapshot), 'project_identity': project_catalog.directory_identity(history.root),
        'snapshot_identity': project_catalog.directory_identity(snapshot),
    }


def _version_preview(history):
    """The advertised URL, or the ApiError that refused the preview."""
    try:
        return vps.start_version_preview('proj', history.v0['timestamp'], history.state)['url']
    except ApiError as exc:
        return exc


def _version_site(servers, history, monkeypatch, site, *hosts):
    """Launch through the stub, or reuse a recorded server already answering on ``hosts``.
    A refused reuse ends in 'npm was not found' (no relaunch)."""
    if site == 'reuse':
        child, port = servers.start(*hosts)
        _record_preview(history, child, port)
        monkeypatch.setattr(vps, 'find_npm_executable', lambda: None)
        return child, port
    servers.listen_on(*hosts)
    monkeypatch.setattr(vps, 'find_npm_executable', lambda: servers.npm)
    return None, None


def _assert_refused(history, servers, result):
    assert isinstance(result, ApiError), f'advertised {result}'
    assert vps.PREVIEW_KEY not in history.state.get_project('proj')
    (child,) = servers.spawned
    assert child.wait(timeout=10) is not None, 'the refused server is stopped'


@real_processes
@needs_ipv6
@pytest.mark.parametrize('site', ['launch', 'reuse'])
def test_a_version_preview_served_only_on_ipv6_never_names_127_0_0_1(servers, history, monkeypatch, site):
    """Its own server answers only on ::1; the URL's 127.0.0.1 reaches
    nothing. Refused at launch and at reuse (the baseline refused both; the
    ownership check returned http://127.0.0.1:<port>)."""
    _version_site(servers, history, monkeypatch, site, '::1')

    result = _version_preview(history)

    if isinstance(result, str):
        port = int(result.rsplit(':', 1)[1])
        pytest.fail(f'advertised {result}; 127.0.0.1 answers {_who_answers("127.0.0.1", port)!r}, '
                    f'::1 answers {_who_answers("::1", port)!r}')
    _assert_refused(history, servers, result)


@real_processes
@needs_ipv6
@pytest.mark.parametrize('evidence', ['exact', 'wildcard'])
@pytest.mark.parametrize('site', ['launch', 'reuse'])
def test_a_version_preview_never_names_127_0_0_1_where_another_program_answers(
        servers, history, lsof_view, monkeypatch, site, evidence):
    """Its own server answers only on ::1, and a program lsof cannot see
    answers on 127.0.0.1 at the same port. lsof shows only the server's IPv6
    listener, exact or wildcard: neither proves 127.0.0.1, so the URL would
    reach the other program. Refused; the other program is untouched."""
    if site == 'reuse':
        child, port = _version_site(servers, history, monkeypatch, site, '::1')
        servers.other('127.0.0.1', port)
        lsof_view[port] = (child.pid, evidence == 'wildcard')
    else:
        _version_site(servers, history, monkeypatch, site, '::1')
        _hide_and_show(servers, lsof_view, '127.0.0.1', evidence == 'wildcard')

    result = _version_preview(history)

    (port,) = lsof_view
    if isinstance(result, str):
        pytest.fail(f'advertised {result}, where {_who_answers("127.0.0.1", port)!r} answers')
    _assert_refused(history, servers, result)
    assert _who_answers('127.0.0.1', port) == 'other', 'the other program is untouched'


@real_processes
@pytest.mark.parametrize('site', ['launch', 'reuse'])
def test_a_version_preview_its_server_serves_on_127_0_0_1_is_advertised(servers, history, monkeypatch, site):
    """Control, the normal case: the server listens on 127.0.0.1 (real lsof)."""
    _child, port = _version_site(servers, history, monkeypatch, site, '127.0.0.1')

    result = _version_preview(history)

    assert isinstance(result, str), f'refused: {result}'
    if port is None:
        port = int(result.rsplit(':', 1)[1])
    assert result == f'http://127.0.0.1:{port}'
    assert _who_answers('127.0.0.1', port) == 'owned'
    (child,) = servers.spawned
    assert child.poll() is None


@real_processes
@needs_ipv6
@pytest.mark.parametrize('site', ['launch', 'reuse'])
def test_a_version_preview_on_an_ipv4_wildcard_ignores_an_answer_its_url_cannot_reach(
        servers, history, lsof_view, monkeypatch, site):
    """Control: lsof shows the server as an IPv4 wildcard, which proves
    127.0.0.1, the address the URL names. Another program answering on ::1
    is not reachable through that URL, so the preview is still advertised."""
    if site == 'reuse':
        child, port = _version_site(servers, history, monkeypatch, site, '127.0.0.1')
        servers.other('::1', port)
        lsof_view[port] = (child.pid, True)
    else:
        _version_site(servers, history, monkeypatch, site, '127.0.0.1')
        _hide_and_show(servers, lsof_view, '::1', True)

    result = _version_preview(history)

    (port,) = lsof_view
    assert result == f'http://127.0.0.1:{port}', f'refused: {result}'
    assert _who_answers('127.0.0.1', port) == 'owned'


# ---------------------------------------------------------------------------
# Project preview: the URL says localhost (open, reopen and the restart
# after an edit or build all use the shared readiness check)
# ---------------------------------------------------------------------------

@pytest.fixture
def projects(tmp_path, monkeypatch, servers):
    root = tmp_path / 'projects'
    (root / 'p' / 'src').mkdir(parents=True)
    (root / 'p' / 'package.json').write_text('{"scripts": {"dev": "vite"}}', encoding='utf-8')
    (root / 'p' / 'node_modules' / '.bin').mkdir(parents=True)
    (root / 'p' / 'node_modules' / '.bin' / 'vite').write_text('', encoding='utf-8')
    monkeypatch.setattr(process_manager, 'PROJECTS_DIR', root)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: servers.npm)
    monkeypatch.setattr(process_manager, 'PREVIEW_READY_TIMEOUT_S', 2.0)
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda p: None)
    monkeypatch.setattr('snapshot_service.ensure_baseline_version', lambda p: None)
    monkeypatch.setattr('settings_service.effective_project_settings', lambda p: {})
    state = AppState()
    yield SimpleNamespace(root=root / 'p', state=state)
    for project in list(state.list_projects().values()):
        if project.get('dev_process') is not None and project['dev_process'].poll() is None:
            process_manager.kill_process_tree(project['dev_process'])


def _open(projects):
    try:
        return process_manager.start_project_dev_server_v2('p', projects.state)
    except PreviewStartError as exc:
        return exc


def _running(projects, child, port):
    projects.state.set_project('p', {'id': 'p', 'path': str(projects.root), 'status': 'built',
                                     'port': port, 'dev_process': child})


@real_processes
@needs_ipv6
@pytest.mark.parametrize('site', ['launch', 'reuse', 'restart'])
def test_a_localhost_preview_on_an_ipv4_wildcard_is_not_advertised_while_another_program_answers_on_ipv6(
        servers, projects, lsof_view, site):
    """The server answers on 127.0.0.1 and lsof shows it as an IPv4
    wildcard; a program lsof cannot see answers on ::1 at the same port. An
    IPv4 wildcard proves nothing about ::1, and ``localhost`` may resolve
    there, so the port is not advertised (it was, as the wildcard's)."""
    if site == 'reuse':
        child, port = servers.start('127.0.0.1')
        servers.other('::1', port)
        lsof_view[port] = (child.pid, True)
        _running(projects, child, port)

        result = _open(projects)

        assert isinstance(result, dict) and result['port'] != port, (
            f'reused {result}, where {_who_answers("::1", port)!r} answers on ::1')
        assert child.wait(timeout=10) is not None, 'the unproven server is stopped'
        assert _who_answers('localhost', result['port']) == 'owned'
    elif site == 'launch':
        servers.listen_on('127.0.0.1')
        _hide_and_show(servers, lsof_view, '::1', True)

        result = _open(projects)

        (port,) = lsof_view
        assert isinstance(result, PreviewStartError), (
            f'advertised {result["url"]}, where {_who_answers("::1", port)!r} answers on ::1')
        assert result.kind == 'PreviewNotReady'
        project = projects.state.get_project('p')
        assert project['port'] is None and project['dev_process'] is None
    else:
        old = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(60)'],
                               start_new_session=True)
        servers.spawned.append(old)
        project = {'id': 'p', 'port': _free_port(), 'dev_process': old}
        servers.listen_on('127.0.0.1')
        _hide_and_show(servers, lsof_view, '::1', True)

        events = [json.loads(c[len('data: '):])
                  for c in process_manager.restart_dev_server_after_change(project, projects.root, 'TEST')]

        assert events[-1]['status'] == 'preview_unavailable', (
            f'restarted onto port {project["port"]}, where '
            f'{_who_answers("::1", project["port"]) if project["port"] else None!r} answers on ::1: {events}')
        assert project['port'] is None and project['dev_process'] is None

    (port,) = lsof_view
    assert _who_answers('::1', port) == 'other', 'the other program is untouched'


@real_processes
@pytest.mark.parametrize('hosts', [('127.0.0.1',), pytest.param(('::1',), marks=needs_ipv6)],
                         ids=['ipv4', 'ipv6-only'])
@pytest.mark.parametrize('site', ['launch', 'reuse'])
def test_a_localhost_preview_its_own_server_serves_is_advertised(servers, projects, site, hosts):
    """Controls (real lsof): the normal 127.0.0.1 server, and a server that
    answers only on ::1, which ``localhost`` reaches. Both are advertised as
    localhost, never as 127.0.0.1."""
    if site == 'reuse':
        child, port = servers.start(*hosts)
        _running(projects, child, port)
    else:
        servers.listen_on(*hosts)

    result = _open(projects)

    assert isinstance(result, dict), f'refused: {result}'
    port = result['port']
    assert result['url'] == f'http://localhost:{port}'
    assert _who_answers('localhost', port) == 'owned'
    for host in ('127.0.0.1', '::1'):
        assert _who_answers(host, port) in ('owned', None), host
    (child,) = servers.spawned
    assert projects.state.get_project('p')['dev_process'] is child and child.poll() is None


NEXTJS_IMPORT = {'type': 'nextjs', 'dev_command': 'npm run dev', 'port_arg': 'cli:-p', 'install_commands': []}


def _start_configured(projects, monkeypatch, servers, lsof_view, config):
    """start_with_config on a free loopback port, with the spawned server's
    listeners shown as lsof would show one dual-stack socket where it
    listens on both families."""
    port = _free_port()
    monkeypatch.setattr(process_manager, '_find_free_port', lambda: port)

    def hook(child, spawned_port):
        lsof_view[spawned_port] = (child.pid, 'dual-stack')

    servers.on_spawn = hook
    project = {'id': 'p', 'dev_process': None}
    try:
        return port, project, process_manager.start_with_config('p', projects.root, config, project,
                                                                projects.state)
    except PreviewStartError as exc:
        return port, project, exc


@real_processes
@needs_ipv6
def test_a_configured_nextjs_import_listens_on_loopback_and_is_advertised(servers, projects, lsof_view,
                                                                           monkeypatch):
    """next dev without -H listens like Node's listen(port): one dual-stack
    socket on '::' (simulated here by listening on 127.0.0.1 and ::1, shown
    to the code as lsof shows that socket, one IPv6 '*' record). That
    record proves ::1 only, so the 127.0.0.1 answer was never the preview's
    and the import ended in PreviewNotReady. 15e01c4 advertised it on the
    wildcard, which every interface can reach. Next.js imports now get
    -H 127.0.0.1: the server listens on 127.0.0.1 only, which lsof proves,
    and is advertised as localhost."""
    servers.listen_on('127.0.0.1', '::1')  # next dev's default: both families, all interfaces

    port, project, result = _start_configured(projects, monkeypatch, servers, lsof_view, NEXTJS_IMPORT)

    assert isinstance(result, dict), (
        f'refused: {result!r}; 127.0.0.1 answers {_who_answers("127.0.0.1", port)!r}, '
        f'::1 answers {_who_answers("::1", port)!r}')
    assert result['url'] == f'http://localhost:{port}'
    (child,) = servers.spawned
    assert [str(a) for a in child.args][-2:] == ['-H', '127.0.0.1'], child.args
    assert _who_answers('127.0.0.1', port) == 'owned'
    assert _who_answers('::1', port) is None, 'listens on 127.0.0.1 only'
    assert project['dev_process'] is child and child.poll() is None


@real_processes
@needs_ipv6
def test_a_configured_import_that_ignores_the_loopback_host_stays_unproven(servers, projects, lsof_view,
                                                                         monkeypatch):
    """Control: the per-family rule is unchanged. A server that ignores -H
    (a custom server script) still listens as one dual-stack socket, whose
    IPv6 wildcard does not prove its 127.0.0.1 answer, so it is not
    advertised and is stopped. It fails closed, as at 93cfebe."""
    servers.listen_on('127.0.0.1', '::1', honor_host=False)

    port, project, result = _start_configured(projects, monkeypatch, servers, lsof_view, NEXTJS_IMPORT)

    assert isinstance(result, PreviewStartError) and result.kind == 'PreviewNotReady', result
    assert project.get('port') is None and project['dev_process'] is None
    (child,) = servers.spawned
    assert child.wait(timeout=10) is not None, 'the unproven server is stopped'
    assert lsof_view == {port: (child.pid, 'dual-stack')}


# ---------------------------------------------------------------------------
# The rule itself, from lsof records alone (no processes)
# ---------------------------------------------------------------------------

class _Leader:
    """A launched dev server leading process group 700."""

    pid = 700

    def poll(self):
        return None


V4 = ('IPv4', '127.0.0.1')
V6 = ('IPv6', '[::1]')
V4_ANY = ('IPv4', '*')
V6_ANY = ('IPv6', '*')
BOTH = {'127.0.0.1', '::1'}


def _decide(monkeypatch, answers, lsof_out):
    """Probe answers are limited to the addresses asked about."""
    monkeypatch.setattr(process_manager, '_loopback_answers',
                        lambda port, hosts=('127.0.0.1', '::1'): set(answers) & set(hosts))
    monkeypatch.setattr(process_manager, '_lsof_executable', lambda: '/usr/sbin/lsof')
    monkeypatch.setattr(process_manager.sys, 'platform', 'darwin')
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=lsof_out, stderr=''))


@pytest.mark.parametrize('answers, lsof_out, expected', [
    ({'127.0.0.1'}, _records(700, 5999, V4_ANY), 'child'),
    ({'::1'}, _records(700, 5999, V6_ANY), 'child'),
    ({'::1'}, _records(700, 5999, V6), 'child'),
    (BOTH, _records(700, 5999, V4_ANY, V6_ANY), 'child'),
    (BOTH, _records(700, 5999, V4, V6), 'child'),
    # A wildcard of one family proves nothing about the other.
    (BOTH, _records(700, 5999, V4_ANY), 'none'),
    ({'::1'}, _records(700, 5999, V4_ANY), 'none'),
    (BOTH, _records(700, 5999, V6_ANY), 'none'),
    ({'127.0.0.1'}, _records(700, 5999, V6_ANY), 'none'),
    (BOTH, _records(700, 5999, ('IPv4', '0.0.0.0')), 'none'),
    (BOTH, _records(700, 5999, ('IPv6', '[::]')), 'none'),
    # A wildcard whose family lsof did not report proves nothing.
    (BOTH, 'p700\ng700\nf20\nn*:5999\n', 'none'),
    ({'127.0.0.1'}, _records(700, 5999, V6), 'none'),
])
def test_localhost_needs_family_matched_evidence_for_every_answer(monkeypatch, answers, lsof_out, expected):
    _decide(monkeypatch, answers, lsof_out)
    assert process_manager._listener_owner(_Leader(), 5999) == expected


@pytest.mark.parametrize('answers, lsof_out, expected', [
    ({'127.0.0.1'}, _records(700, 5999, V4), True),
    (BOTH, _records(700, 5999, V4_ANY), True),       # ::1 is not the URL's address
    (BOTH, _records(700, 5999, V4), True),
    ({'::1'}, _records(700, 5999, V6), False),         # nothing answers at the URL
    ({'::1'}, _records(700, 5999, V4_ANY), False),
    (BOTH, _records(700, 5999, V6_ANY), False),       # an IPv6 wildcard does not prove 127.0.0.1
    (BOTH, _records(700, 5999, V6), False),
    (BOTH, _records(700, 5999, V4) + _records(900, 5999, V6), False),  # another program's listener
])
def test_a_version_preview_needs_its_own_listener_on_127_0_0_1(monkeypatch, answers, lsof_out, expected):
    _decide(monkeypatch, answers, lsof_out)
    assert vps._serves(_Leader(), 5999) is expected
