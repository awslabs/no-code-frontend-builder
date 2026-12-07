# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A first build's saved work, its previews and its folder on the failure
and recovery paths of the final phase.

Regressions:

- A failure writing the chat log or the build metadata after v0 existed
  deleted the project, its catalog record and v0: the build counted as
  saved only once all three were written.
- Closing a build's stream after its preview failed stopped the preview a
  retry had started meanwhile and cleared it from the project: cleanup
  stopped whatever process the project entry carried, not only the ones
  the build itself had started.
- A folder replaced outside the app during the final preview restart had
  its Vite cache removed, its dependencies installed and a dev server
  started in it, and the build was then marked complete on it.
- A folder whose identity could not be read counted as the build's own:
  the build wrote into it, and cleanup could delete it.
- A failure inside create_version after it had published v0 (such as an
  ncfb/project.json that is not UTF-8, which every settings reader also
  failed on, the project list included) deleted the saved build.
- A final restart abandoned at an ownership check that passed again by the
  check before 'complete' ended in a plain 'complete', so the client showed
  the stopped first server's URL as a ready app.
- Trying a fresh port for the build's first server signalled the group of
  an attempt the readiness wait had already reaped.
- A create_version failure after v0 was published, together with a failed
  read of the history afterwards, deleted the saved build: the build read
  the history back to learn whether v0 existed, and took the failed read
  for "no v0".
- A rename that published v0 and still reported an error (as a network
  file system can) left the build unsaved, so cleanup deleted v0 with the
  project; so did a failed publish whose effect could not be checked.
- A build the client held at the preview_unavailable that follows a
  restart check that failed once was still marked built, with 'complete',
  on resume, though its folder's identity had become unreadable meanwhile.
- A reservation whose folder identity could not be read removed the folder
  at the path with rmdir, though nothing showed it was the one created.
- Opening the project while its first build ran published an 'Imported'
  v0; when the build's own snapshot then failed, cleanup deleted the
  folder with that v0 and its catalog record.
- The same sequence with one failed read (EIO) of that v0's metadata.json
  while cleanup checked for a version still deleted them: the check
  listed the displayable versions, and a snapshot whose metadata could
  not be read was left out of that list.
- A saved build whose catalog record was removed while the client held
  the stream at preview_unavailable still left its entry 'built'.
- Home's discovery listed the empty folder a refused reservation left as a
  'built' project and wrote ncfb/ settings into it.

The Kiro run, npm and every dev server are test doubles; the final
restart is the real one. Nothing here binds a fixed port or starts a
process.
"""

import errno
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import chat_log
import config
import kiro_integration
import process_manager
import project_catalog
import project_files
import project_service
import settings_service
import snapshot_service
from state import AppState

# The files a folder put at the project's path outside the app starts with.
REPLACEMENT_FILES = ['marker.txt', 'node_modules/.vite/dep.js']
# The real one, captured before the env fixture replaces it with a spy.
REAL_KILL_PROCESS_TREE = process_manager.kill_process_tree


class FakeProc:
    """A dev server double. With ``exit_code`` it exits before it is ready."""

    _last_pid = 70000

    def __init__(self, cwd=None, exit_code=None):
        FakeProc._last_pid += 1
        self.pid = FakeProc._last_pid
        self.cwd = cwd
        self.exit_code = exit_code
        self.killed = False

    def poll(self):
        return -9 if self.killed else self.exit_code

    def wait(self, timeout=None):
        return self.poll()


class ReapableProc(FakeProc):
    """Like Popen: once it has exited and been waited for or polled it is
    reaped (``returncode`` set), and its ID may pass to another process."""

    returncode = None

    def poll(self):
        if self.returncode is None and (self.killed or self.exit_code is not None):
            self.returncode = -9 if self.killed else self.exit_code
        return self.returncode

    def wait(self, timeout=None):
        return self.poll()


@pytest.fixture
def env(tmp_path, monkeypatch):
    template = tmp_path / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'src' / 'App.tsx').write_text('export default () => null', encoding='utf-8')
    (template / 'package.json').write_text('{"name": "t"}', encoding='utf-8')
    projects = tmp_path / 'projects'
    projects.mkdir()

    monkeypatch.setattr(config, 'FRONTEND_TEMPLATE_DIR', template)
    for module in (kiro_integration, project_files, project_service, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(process_manager.time, 'sleep', lambda s: None)
    # Fake dev servers listen nowhere: an answer on the port (_port_accepts)
    # counts as theirs, and the build's first server is not waited for.
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, hosts=None: 'child')
    monkeypatch.setattr(kiro_integration, 'FIRST_PREVIEW_WAIT_S', 0.0)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/test/npm')
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda path: None)

    ops: list = []          # every install, cache removal, spawn and kill, in order
    hooks: dict = {}        # name -> callable, run once at that point
    spawned: list = []
    exit_codes: dict = {}   # spawn number (1-based) -> exit code before ready
    proc_class = {'cls': FakeProc}

    def fire(name):
        hook = hooks.pop(name, None)
        if hook is not None:
            ops.append(('replaced', name))
            hook()

    def kill(proc):
        ops.append(('kill', proc))
        proc.killed = True
        fire('during_kill')

    def run(argv, *args, **kwargs):
        if list(argv[1:]) == ['install']:
            ops.append(('install', kwargs.get('cwd')))
            if sum(1 for op in ops if op[0] == 'install') == 2:
                fire('during_restart_install')  # the first install is the build's own
        return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

    def popen(argv, cwd=None, **kwargs):
        proc = proc_class['cls'](cwd, exit_codes.get(len(spawned) + 1))
        spawned.append(proc)
        ops.append(('spawn', proc))
        return proc

    real_remove_cache = process_manager._remove_vite_cache

    def remove_cache(project_path, log_tag, root=None):
        ops.append(('cache', project_path))
        real_remove_cache(project_path, log_tag, root)
        fire('during_cache')

    def accepts(port):
        # The build's first server waits through the same helper; the
        # hook marks the final restart's wait, after its spawn.
        if len(spawned) > 1:
            fire('during_wait')
        return True

    def peek_exit(pid):
        # What waitid would say of these doubles (the tests that use the
        # real kill read it): a child until reaped, exited once it was
        # killed or has an exit code.
        proc = next((p for p in spawned if p.pid == pid), None)
        if proc is None or getattr(proc, 'returncode', None) is not None:
            return None
        return proc.killed or proc.exit_code is not None

    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)
    monkeypatch.setattr(process_manager, '_peek_exit', peek_exit)
    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager, '_remove_vite_cache', remove_cache)
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None)
    monkeypatch.setattr(process_manager, '_port_accepts', accepts)

    kiro_runs: list = []

    def kiro(prompt, cwd, app_state=None, **kw):
        kiro_runs.append(cwd)
        yield '[tool] Creating src/pages/Home.tsx'
        fire('during_kiro')
        yield 'Built the app.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)
    monkeypatch.setattr(kiro_integration, '_run_build_reflection', lambda *a, **k: iter(()))
    return SimpleNamespace(root=tmp_path, projects=projects, ops=ops, hooks=hooks, spawned=spawned,
                           exit_codes=exit_codes, proc_class=proc_class, kiro_runs=kiro_runs)


def _events(chunks):
    return [json.loads(c[len('data: '):]) for c in chunks if c.startswith('data: ')]


def _kind(event):
    return 'error' if 'error' in event else (event.get('status') or event.get('type') or '?')


def _stream(state):
    return kiro_integration.build_project_stream({'name': 'My App', 'requirements': 'an app'}, state)()


def _files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file())


def _versions(folder):
    return [v['version'] for v in snapshot_service._iter_versions(folder)]


def _replace_outside_the_app(folder, aside):
    """Move ``folder`` away and put another one, with its own Vite cache, at its path."""
    shutil.move(str(folder), str(aside))
    (folder / 'node_modules' / '.vite').mkdir(parents=True)
    (folder / 'node_modules' / '.vite' / 'dep.js').write_text('theirs', encoding='utf-8')
    (folder / 'marker.txt').write_text('replacement', encoding='utf-8')


def _after_replacement(ops):
    marks = [i for i, op in enumerate(ops) if op[0] == 'replaced']
    assert marks, 'the folder was never replaced'
    return [op[0] for op in ops[marks[0] + 1:]]


class _OsWithStat:
    """``os`` for project_catalog only, with ``stat`` replaced."""

    def __init__(self, stat):
        self.stat = stat

    def __getattr__(self, name):
        import os
        return getattr(os, name)


def _unknown_identity(monkeypatch, folder, how):
    """Make the directory identity of ``folder`` unreadable: no inode number
    (``st_ino`` 0, as some file systems report) or a failing stat."""
    import os
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        st = real_stat(path, *args, **kwargs)
        if os.fspath(path) != str(folder):
            return st
        if how == 'stat_fails':
            raise PermissionError(13, 'Permission denied', str(path))
        return os.stat_result((st.st_mode, 0, st.st_dev, st.st_nlink, st.st_uid, st.st_gid,
                               st.st_size, st.st_atime, st.st_mtime, st.st_ctime))

    monkeypatch.setattr(project_catalog, 'os', _OsWithStat(stat))


# --- once v0 exists, nothing after it deletes the project ------------------

def _link_project_json(folder, root):
    """What a Kiro run with shell access can leave behind: ncfb/project.json
    as a link, which the metadata writer refuses to write through."""
    target = root / 'elsewhere.json'
    target.write_text('{}', encoding='utf-8')
    project_json = folder / 'ncfb' / 'project.json'
    project_json.unlink()
    project_json.symlink_to(target)
    return target


@pytest.mark.parametrize('failure', ['metadata', 'chat_log'])
def test_a_write_failure_after_v0_keeps_the_saved_build(env, monkeypatch, failure):
    state = AppState()
    folder = env.projects / 'my-app'
    linked: dict = {}
    if failure == 'metadata':
        env.hooks['during_kiro'] = lambda: linked.update(target=_link_project_json(folder, env.root))
    else:
        def broken_log(*args, **kwargs):
            raise ValueError('the chat log entry could not be encoded')

        monkeypatch.setattr(chat_log, 'append_entry', broken_log)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert 'error' not in kinds, events
    assert kinds[-1] == 'complete' and 'version' in kinds, kinds
    warnings = [e['message'] for e in events if e.get('status') == 'warning']
    assert len(warnings) == 1 and 'saved' in warnings[0], warnings
    # The project, v0 and its catalog record are kept as a saved build.
    assert (folder / 'src' / 'App.tsx').is_file()
    assert _versions(folder) == [0]
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    if failure == 'metadata':
        assert linked['target'].read_text(encoding='utf-8') == '{}', 'never written through the link'


def test_a_project_json_that_is_not_utf8_after_kiro_keeps_the_saved_build(env):
    """Kiro (with shell access) can leave ncfb/project.json holding bytes that
    are not UTF-8. create_version publishes v0 and then records its number
    in that file: the read raised UnicodeDecodeError, which escaped as a
    failed build after v0 existed, and cleanup deleted the folder, v0 and
    the catalog record. The file now reads as unreadable, as invalid JSON
    already did, and the build completes."""
    state = AppState()
    folder = env.projects / 'my-app'
    env.hooks['during_kiro'] = lambda: (folder / 'ncfb' / 'project.json').write_bytes(
        b'{"metadata": {"note": "\xff\xfe"}}')

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert 'error' not in kinds, events[-1]
    assert kinds[-1] == 'complete' and 'version' in kinds, kinds
    assert (folder / 'src' / 'App.tsx').is_file(), 'saved project deleted'
    assert _versions(folder) == [0]
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'


def test_a_project_json_that_is_not_utf8_reads_as_unreadable(tmp_path):
    """Every settings reader shares this: unreadable means None (and no
    metadata), never an exception, as for a file that is not JSON."""
    (tmp_path / 'ncfb').mkdir()
    project_json = tmp_path / 'ncfb' / 'project.json'
    project_json.write_bytes(b'{"metadata": {"project_version": 0, "note": "\xff"}}')

    assert settings_service._read_json(project_json) is None
    assert settings_service.load_project_metadata(tmp_path) == {}


def test_a_project_whose_project_json_is_not_utf8_is_still_listed(env):
    """The project list read the same file: one such project made listing
    every project fail with UnicodeDecodeError."""
    folder = env.projects / 'p'
    (folder / 'ncfb').mkdir(parents=True)
    (folder / 'package.json').write_text('{"name": "p"}', encoding='utf-8')
    (folder / 'ncfb' / 'project.json').write_bytes(b'{"metadata": {"note": "\xff"}}')

    listed = project_service.list_projects(AppState())

    assert [project['id'] for project in listed] == ['p']


def _fail_after_publishing(monkeypatch):
    """Any failure inside create_version once v0 is published (its
    project.json bookkeeping runs after the publish)."""
    def record(project_path, version):
        raise RuntimeError('bookkeeping failed after the publish')

    monkeypatch.setattr(snapshot_service, '_record_project_version', record)


def _fail_before_publishing(monkeypatch):
    def publish(stage_dir, snapshot_dir):
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(snapshot_service, '_publish_snapshot', publish)


@pytest.mark.parametrize('when', ['after_publish', 'before_publish'])
def test_a_create_version_failure_keeps_the_build_only_once_v0_is_published(env, monkeypatch, when):
    """Whatever raises inside create_version after v0 is published, v0
    exists: the build is saved and cleanup keeps it. A failure before the
    publish (counter-test) still removes the partial build."""
    state = AppState()
    folder = env.projects / 'my-app'
    (_fail_after_publishing if when == 'after_publish' else _fail_before_publishing)(monkeypatch)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'error' and 'complete' not in kinds, kinds
    if when == 'after_publish':
        assert (folder / 'src' / 'App.tsx').is_file(), 'saved project deleted'
        assert _versions(folder) == [0]
        assert project_catalog.instance_id('my-app') is not None
        entry = state.get_project('my-app')
        assert entry is not None and entry['status'] == 'built'
        assert entry['dev_process'] is None and entry['port'] is None
        assert all(proc.killed for proc in env.spawned), "the build's servers are stopped"
    else:
        assert not folder.exists()
        assert project_catalog.instance_id('my-app') is None
        assert state.get_project('my-app') is None


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


GENERATED = 'export default function Home() { return "home" }\n'


@pytest.mark.parametrize('when', ['after_publish', 'before_publish'])
def test_a_create_version_failure_and_an_unreadable_history_keep_a_published_v0(env, monkeypatch, when):
    """Two faults together: create_version raises after the rename that
    publishes v0, and reading the history back afterwards fails too. The
    build used that read to find out whether v0 existed and took the
    failed read for 'no v0', so cleanup deleted the project, v0, the
    catalog record and the state entry. The publication itself is now what
    marks the build saved: the actual snapshot and the generated source
    survive. Counter-test: when the publish itself fails, there is no v0
    of the build's own. With the history readable the partial build is
    removed (test_a_create_version_failure_keeps_the_build_only_once_v0_is_published);
    with it unreadable, cleanup cannot rule out a version another request
    published (test_a_version_an_open_published_during_the_build_survives_its_failed_snapshot),
    so it keeps the folder rather than delete one."""
    state = AppState()
    folder = env.projects / 'my-app'
    env.hooks['during_kiro'] = lambda: _write(folder / 'src' / 'pages' / 'Home.tsx', GENERATED)
    (_fail_after_publishing if when == 'after_publish' else _fail_before_publishing)(monkeypatch)
    inner_publish, real_iter_versions = snapshot_service._publish_snapshot, snapshot_service._iter_versions
    attempted: list = []
    published: list = []

    def publish(stage_dir, snapshot_dir):
        attempted.append(snapshot_dir)
        inner_publish(stage_dir, snapshot_dir)
        published.append(snapshot_dir)

    real_iterdir = snapshot_service.Path.iterdir
    unreadable = {'on': True}

    def iterdir(self):
        # create_version's own reads, before the publish, work; every listing
        # of .history after the publish was tried fails, as an unreadable
        # .history would. Reading the versions and checking for a published
        # one both list it.
        if attempted and unreadable['on'] and self == folder / '.history':
            raise PermissionError(13, 'Permission denied', str(self))
        return real_iterdir(self)

    monkeypatch.setattr(snapshot_service, '_publish_snapshot', publish)
    monkeypatch.setattr(snapshot_service.Path, 'iterdir', iterdir)

    events = _events(_stream(state))
    unreadable['on'] = False

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'error' and 'complete' not in kinds, kinds
    if when == 'before_publish':
        assert len(attempted) == 1 and published == []
        assert real_iter_versions(folder) == []
        assert (folder / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
        assert project_catalog.instance_id('my-app') is not None
        entry = state.get_project('my-app')
        assert entry is not None and entry['status'] == 'built'
        assert entry['dev_process'] is None and entry['port'] is None
        return
    assert len(published) == 1
    snapshot = published[0]
    # The generated source and the actual v0 snapshot on disk.
    assert (folder / 'src' / 'pages' / 'Home.tsx').is_file(), 'saved project deleted'
    assert (folder / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert snapshot.is_dir(), 'v0 deleted'
    assert json.loads((snapshot / 'metadata.json').read_text(encoding='utf-8'))['version'] == 0
    assert (snapshot / 'project' / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert [v['version'] for v in real_iter_versions(folder)] == [0]
    # Its record and its entry, as a saved build Retry can start.
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['dev_process'] is None and entry['port'] is None
    assert all(proc.killed for proc in env.spawned), "the build's servers are stopped"


def _assert_v0_kept(env, state, folder, snapshot):
    """The generated source, the actual v0 snapshot on disk, its record, and
    a 'built' entry with no port (Retry can start it); the build's servers
    are stopped."""
    assert (folder / 'src' / 'pages' / 'Home.tsx').is_file(), 'saved project deleted'
    assert (folder / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert snapshot.is_dir(), 'v0 deleted'
    assert json.loads((snapshot / 'metadata.json').read_text(encoding='utf-8'))['version'] == 0
    assert (snapshot / 'project' / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['dev_process'] is None and entry['port'] is None
    assert all(proc.killed for proc in env.spawned), "the build's servers are stopped"


@pytest.mark.parametrize('history', ['readable', 'unreadable'])
def test_a_publishing_rename_that_reports_an_error_after_it_took_effect_keeps_v0(env, monkeypatch, history):
    """The rename that publishes v0 takes effect and still raises, as a
    network file system can when the reply to it is lost and the retry
    finds no source. create_version raised before its publication callback,
    so the build did not count as saved and cleanup deleted the folder, v0
    and the catalog record. At 15e01c4 a history read-back found v0 when
    the history was readable. The snapshot directory, whose name is this
    cut's own, now shows that the rename happened, readable history or
    not."""
    state = AppState()
    folder = env.projects / 'my-app'
    env.hooks['during_kiro'] = lambda: _write(folder / 'src' / 'pages' / 'Home.tsx', GENERATED)
    inner_publish, real_iter_versions = snapshot_service._publish_snapshot, snapshot_service._iter_versions
    published: list = []

    def publish(stage_dir, snapshot_dir):
        inner_publish(stage_dir, snapshot_dir)
        published.append(snapshot_dir)
        raise FileNotFoundError(2, 'No such file or directory', str(stage_dir))

    def iter_versions(project_path):
        # create_version's own read, before the publish, works.
        if published and history == 'unreadable':
            raise PermissionError(13, 'Permission denied', str(project_path / '.history'))
        return real_iter_versions(project_path)

    monkeypatch.setattr(snapshot_service, '_publish_snapshot', publish)
    monkeypatch.setattr(snapshot_service, '_iter_versions', iter_versions)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'error' and 'complete' not in kinds, kinds
    (snapshot,) = published
    _assert_v0_kept(env, state, folder, snapshot)
    assert [v['version'] for v in real_iter_versions(folder)] == [0]


def test_a_failed_publish_whose_effect_cannot_be_checked_keeps_the_build(env, monkeypatch):
    """The rename raised and did not take effect, but checking for the
    snapshot directory fails too: whether v0 exists cannot be determined,
    so the build is kept rather than removed (the review's rule: preserve
    the project when publication cannot be determined). The stage
    directory is still removed. A failed publish that can be checked is
    the before_publish counter-test above: removed."""
    state = AppState()
    folder = env.projects / 'my-app'
    env.hooks['during_kiro'] = lambda: _write(folder / 'src' / 'pages' / 'Home.tsx', GENERATED)
    attempted: list = []

    def publish(stage_dir, snapshot_dir):
        attempted.append(snapshot_dir)
        raise OSError(5, 'Input/output error')

    real_lstat = snapshot_service.Path.lstat

    def lstat(self, *args, **kwargs):
        if self in attempted:
            raise PermissionError(13, 'Permission denied', str(self))
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(snapshot_service, '_publish_snapshot', publish)
    monkeypatch.setattr(snapshot_service.Path, 'lstat', lstat)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'error' and 'complete' not in kinds, kinds
    (snapshot,) = attempted
    assert (folder / 'src' / 'pages' / 'Home.tsx').is_file(), 'a build whose v0 may exist was deleted'
    assert (folder / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert not snapshot.exists()
    assert not [p for p in (folder / '.history').iterdir() if p.name.startswith('.stage-')]
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'


@pytest.mark.parametrize('case', ['opened_then_snapshot_failed', 'opened_new_preview_then_snapshot_failed',
                                  'snapshot_failed', 'cancelled_before_v0'])
def test_a_version_an_open_published_during_the_build_survives_its_failed_snapshot(env, monkeypatch, case):
    """The project is opened while its first build runs Kiro: the start
    endpoint publishes an 'Imported' v0 and reuses the build's preview
    (or, once that has exited, starts its own). The build's own snapshot
    then fails to publish, so the build never counted as saved, and
    cleanup deleted the folder with that v0 and its catalog record. A
    version on disk is now kept, whoever published it: the entry becomes a
    'built' project, with no stopped server left on it, that Retry starts.
    Counter-tests: with no open there is no version, and a failed snapshot
    or a cancel before v0 still removes the partial build."""
    state = AppState()
    folder = env.projects / 'my-app'
    opened: dict = {}

    def generate_then_open():
        _write(folder / 'src' / 'pages' / 'Home.tsx', GENERATED)
        if case.startswith('opened'):
            if case == 'opened_new_preview_then_snapshot_failed':
                env.spawned[0].killed = True  # the build's preview has exited
            opened['start'] = process_manager.start_project_dev_server_v2('my-app', state)
            opened['versions'] = [(v['version'], v['message']) for v in snapshot_service._iter_versions(folder)]
        if case != 'cancelled_before_v0':
            _fail_before_publishing(monkeypatch)  # the build's own snapshot

    env.hooks['during_kiro'] = generate_then_open
    gen = _stream(state)
    events: list = []
    for chunk in gen:
        events.extend(_events([chunk]))
        if case == 'cancelled_before_v0' and 'during_kiro' not in env.hooks:
            gen.close()  # the client cancels after the source is generated
            break

    if not case.startswith('opened'):
        assert not opened
        assert not folder.exists(), 'the partial build is removed'
        assert project_catalog.instance_id('my-app') is None
        assert state.get_project('my-app') is None
        assert all(proc.killed for proc in env.spawned)
        return
    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'error' and 'complete' not in kinds, kinds
    assert opened['versions'] == [(0, 'Imported')], 'the open published v0'
    assert opened['start']['port']
    if case == 'opened_then_snapshot_failed':
        assert len(env.spawned) == 1, "the open reused the build's preview"
    else:
        assert len(env.spawned) == 2, 'the open started a preview of its own'
    # The folder, the v0 the open published and the record survive.
    assert (folder / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED, 'folder deleted'
    assert [(v['version'], v['message']) for v in snapshot_service._iter_versions(folder)] == [(0, 'Imported')]
    (snapshot,) = [p for p in (folder / '.history').iterdir() if not p.name.startswith('.')]
    assert (snapshot / 'project' / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['dev_process'] is None and entry['port'] is None
    assert all(proc.killed for proc in env.spawned), 'no server is left running'
    # Retry starts a fresh preview of the kept project.
    started = process_manager.start_project_dev_server_v2('my-app', state)
    retried = env.spawned[-1]
    assert not retried.killed and entry['dev_process'] is retried and entry['port'] == started['port']


def test_a_failed_read_of_the_v0_an_open_published_does_not_count_as_no_version(env, monkeypatch):
    """As in the readable case above, an open publishes an 'Imported' v0
    during the first build and the build's own snapshot then fails. While
    cleanup decided whether a version existed, one read of that v0's
    metadata.json failed (EIO); the file itself is intact. Cleanup listed
    the displayable versions, the failed read left v0 out, and the folder
    was deleted with v0 and its catalog record. The snapshot directory on
    disk is now what counts: the generated source, the actual v0 and the
    record survive, and the entry is a 'built' project Retry starts."""
    state = AppState()
    folder = env.projects / 'my-app'
    opened: dict = {}

    def generate_then_open():
        _write(folder / 'src' / 'pages' / 'Home.tsx', GENERATED)
        opened['start'] = process_manager.start_project_dev_server_v2('my-app', state)
        opened['versions'] = [(v['version'], v['message']) for v in snapshot_service._iter_versions(folder)]
        (opened['snapshot'],) = [p for p in (folder / '.history').iterdir() if not p.name.startswith('.')]
        _fail_before_publishing(monkeypatch)  # the build's own snapshot

    env.hooks['during_kiro'] = generate_then_open
    real_cleanup, real_open = kiro_integration._cleanup_partial_build, snapshot_service.Path.open
    fault = {'armed': False, 'raised': 0}

    def cleanup(*args, **kwargs):
        fault['armed'] = True  # one failed read, during cleanup only
        try:
            return real_cleanup(*args, **kwargs)
        finally:
            fault['armed'] = False

    def open_(self, mode='r', *args, **kwargs):
        if (fault['armed'] and 'r' in mode and 'snapshot' in opened
                and self == opened['snapshot'] / 'metadata.json'):
            fault['armed'] = False
            fault['raised'] += 1
            raise OSError(errno.EIO, 'Input/output error', str(self))
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(kiro_integration, '_cleanup_partial_build', cleanup)
    monkeypatch.setattr(snapshot_service.Path, 'open', open_)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'error' and 'complete' not in kinds, kinds
    assert opened['versions'] == [(0, 'Imported')], 'the open published v0'
    assert fault['raised'] <= 1
    snapshot = opened['snapshot']
    lost = f"(EIO injected {fault['raised']}x during cleanup)"
    assert (folder / 'src' / 'pages' / 'Home.tsx').is_file(), f'generated source deleted {lost}'
    assert (folder / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert snapshot.is_dir(), f'v0 deleted {lost}'
    meta = json.loads((snapshot / 'metadata.json').read_text(encoding='utf-8'))
    assert (meta['version'], meta['message']) == (0, 'Imported')
    assert (snapshot / 'project' / 'src' / 'pages' / 'Home.tsx').read_text(encoding='utf-8') == GENERATED
    assert [(v['version'], v['message']) for v in snapshot_service._iter_versions(folder)] == [(0, 'Imported')]
    assert project_catalog.instance_id('my-app') is not None, f'catalog record removed {lost}'
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['dev_process'] is None and entry['port'] is None
    assert all(proc.killed for proc in env.spawned), 'no server is left running'
    started = process_manager.start_project_dev_server_v2('my-app', state)
    retried = env.spawned[-1]
    assert not retried.killed and entry['dev_process'] is retried and entry['port'] == started['port']


def test_a_failed_snapshot_that_left_only_its_stage_directory_removes_the_partial_build(env, monkeypatch):
    """Counter-test: the build's own snapshot fails and its stage directory
    stays in .history (removing it failed too). Nothing was published: a
    stage directory is not a version, so cleanup still removes the partial
    build, its record and its entry."""
    state = AppState()
    folder = env.projects / 'my-app'
    _fail_before_publishing(monkeypatch)
    real_rmtree, real_cleanup = shutil.rmtree, kiro_integration._cleanup_partial_build
    history_at_cleanup: list = []

    def rmtree(path, *args, **kwargs):
        if Path(path).name.startswith('.stage-'):
            return None  # the stage directory's removal fails silently
        return real_rmtree(path, *args, **kwargs)

    def cleanup(*args, **kwargs):
        history_at_cleanup.extend(sorted(p.name for p in (folder / '.history').iterdir()))
        return real_cleanup(*args, **kwargs)

    monkeypatch.setattr(shutil, 'rmtree', rmtree)
    monkeypatch.setattr(kiro_integration, '_cleanup_partial_build', cleanup)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'error' and 'complete' not in kinds, kinds
    assert len(history_at_cleanup) == 2 and history_at_cleanup[0] == '.gitignore', history_at_cleanup
    assert history_at_cleanup[1].startswith('.stage-'), history_at_cleanup
    assert not folder.exists(), 'the partial build is removed'
    assert project_catalog.instance_id('my-app') is None
    assert state.get_project('my-app') is None
    assert all(proc.killed for proc in env.spawned)


def test_a_chat_log_error_the_writer_logs_shows_no_stream_warning(env, monkeypatch):
    """The chat log writer logs a filesystem error and drops the entry; it
    does not raise, so the build has nothing to warn about and completes.
    This pins what the documentation says: such an error is in the log, not
    on screen. (The stream warning is for anything else the writer raises;
    see test_a_write_failure_after_v0_keeps_the_saved_build.)"""
    state = AppState()
    folder = env.projects / 'my-app'
    # A directory where the log file goes: opening it to append fails.
    env.hooks['during_kiro'] = lambda: (folder / 'ncfb' / chat_log.LOG_NAME).mkdir(parents=True)
    logged: list = []
    real_warning = chat_log.logger.warning

    def warning(msg, *args, **kwargs):
        logged.append(msg % args if args else msg)
        return real_warning(msg, *args, **kwargs)

    monkeypatch.setattr(chat_log.logger, 'warning', warning)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    assert kinds[-1] == 'complete' and 'error' not in kinds, events
    assert [e for e in events if e.get('status') == 'warning'] == []
    assert any(m.startswith('[CHATLOG] could not record the message') for m in logged), logged
    assert _versions(folder) == [0]
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'


def test_a_folder_replaced_right_after_v0_keeps_the_saved_builds_record(env, monkeypatch):
    """v0 left with the folder that was moved away. The replacement is not
    written into, deleted or adopted, and the saved project keeps its record."""
    state = AppState()
    folder = env.projects / 'my-app'
    aside = env.root / 'moved-aside'
    real_create_version = snapshot_service.create_version

    def cut_then_replace(project_path, *args, **kwargs):
        version = real_create_version(project_path, *args, **kwargs)
        _replace_outside_the_app(folder, aside)
        return version

    monkeypatch.setattr(snapshot_service, 'create_version', cut_then_replace)

    events = _events(_stream(state))

    assert 'removed or replaced' in events[-1].get('error', ''), events
    assert _files(folder) == REPLACEMENT_FILES
    assert _versions(aside) == [0]
    assert project_catalog.instance_id('my-app') is not None
    assert state.get_project('my-app') is None


# --- closing an old stream stops only what that stream started -------------

def test_closing_the_build_stream_after_a_retry_keeps_the_retrys_preview(env):
    env.exit_codes[2] = 1  # the final restart's server exits before it is ready
    state = AppState()
    gen = _stream(state)
    events: list = []
    for chunk in gen:
        events.extend(_events([chunk]))
        if events[-1].get('status') == 'preview_unavailable':
            break
    else:
        pytest.fail(f'the final preview never failed: {events}')
    first, restarted = env.spawned

    # The user retries the preview while the build's stream is still open.
    started = process_manager.start_project_dev_server_v2('my-app', state)
    assert len(env.spawned) == 3
    retried = env.spawned[2]
    gen.close()  # then the old stream goes away

    assert not retried.killed, 'the retry started this preview, not the closed stream'
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['dev_process'] is retried and entry['port'] == started['port']
    # What the build itself started is stopped.
    assert first.killed and restarted.killed
    assert _versions(env.projects / 'my-app') == [0]


def test_closing_the_stream_does_not_signal_a_server_the_restart_already_stopped(env, monkeypatch):
    """The real kill, with a signal spy. The final restart stops and reaps
    the build's first server, and the readiness wait reaps the restarted one
    that exited, so that one is never signalled. Closing the stream
    afterwards must not signal either ID: by then either may belong to
    another process, such as the preview a retry started."""
    env.proc_class['cls'] = ReapableProc
    env.exit_codes[2] = 1
    signals: list = []

    def killpg(pid, sig):
        signals.append(pid)
        proc = next((p for p in env.spawned if p.pid == pid), None)
        if proc is None or proc.returncode is not None:
            raise ProcessLookupError(pid)  # never one this test did not create
        proc.killed = True

    monkeypatch.setattr(process_manager, 'kill_process_tree', REAL_KILL_PROCESS_TREE)
    monkeypatch.setattr(process_manager.os, 'killpg', killpg)
    gen = _stream(AppState())
    for chunk in gen:
        if 'preview_unavailable' in chunk:
            break
    else:
        pytest.fail('the final preview never failed')
    first, restarted = env.spawned
    assert first.returncode is not None and restarted.returncode is not None
    before_close = list(signals)
    assert set(before_close) == {first.pid}, 'only the running first server; the reaped restart is not signalled'

    gen.close()

    assert signals == before_close, 'a reaped server was signalled again'


def test_a_first_server_attempt_the_readiness_wait_reaped_is_not_signalled(env, monkeypatch):
    """The build's first server exits while something answers on its port,
    and the readiness wait reaps it. Trying a fresh port must not signal
    that server's group again: once reaped, its ID may be another
    process's. The real kill, with a signal spy."""
    env.proc_class['cls'] = ReapableProc
    env.exit_codes[1] = 1
    signals: list = []

    def killpg(pid, sig):
        proc = next((p for p in env.spawned if p.pid == pid), None)
        if proc is None or proc.returncode is not None:
            signals.append((pid, True))
            raise ProcessLookupError(pid)  # never one this test did not create
        signals.append((pid, False))
        proc.killed = True

    monkeypatch.setattr(process_manager, 'kill_process_tree', REAL_KILL_PROCESS_TREE)
    monkeypatch.setattr(process_manager.os, 'killpg', killpg)

    events = _events(_stream(AppState()))

    assert _kind(events[-1]) == 'complete', events
    first = env.spawned[0]
    assert first.returncode == 1, 'the readiness wait reaped the first attempt'
    assert [pid for pid, reaped in signals if reaped] == [], signals


# --- ownership is checked inside the final restart and before complete -----

# The step that must not run, and where the folder is replaced just before it.
REPLACED_BEFORE = {
    'cache': 'during_kill',              # the restart has stopped the build's server
    'install': 'during_cache',           # the build's own cache is removed
    'spawn': 'during_restart_install',   # the restart's install has run
    'complete': 'during_wait',           # the restarted server is up
}


@pytest.mark.parametrize('step', list(REPLACED_BEFORE))
def test_a_folder_replaced_during_the_final_restart_is_neither_used_nor_adopted(env, step):
    state = AppState()
    folder = env.projects / 'my-app'
    aside = env.root / 'moved-aside'
    env.hooks[REPLACED_BEFORE[step]] = lambda: _replace_outside_the_app(folder, aside)

    events = _events(_stream(state))

    after = _after_replacement(env.ops)
    assert not {'cache', 'install', 'spawn'} & set(after), after
    kinds = [_kind(e) for e in events]
    assert 'complete' not in kinds and 'preview_unavailable' not in kinds, kinds
    assert 'removed or replaced' in events[-1].get('error', ''), events
    # Nothing written into or removed from the replacement, and it is not adopted.
    assert _files(folder) == REPLACEMENT_FILES
    assert state.get_project('my-app') is None
    # The saved build went with the folder moved away; its record is kept.
    assert _versions(aside) == [0]
    assert project_catalog.instance_id('my-app') is not None
    # Every server this build started is stopped.
    assert env.spawned and all(proc.killed for proc in env.spawned)


@pytest.mark.parametrize('how', ['stat_fails_once', 'moved_away_and_back'])
def test_a_restart_abandoned_on_a_check_that_passes_again_reports_no_preview(env, monkeypatch, how):
    """The restart stops at an ownership check that fails (a stat that fails
    once, or the folder moved away and back), and the check before
    'complete' passes again: the folder is the build's, so the build
    completes, but the first server is stopped and none was started. It
    said 'complete' with no 'preview_unavailable', so the client showed the
    stopped server's URL as a ready app instead of offering Retry."""
    import os
    state = AppState()
    folder = env.projects / 'my-app'
    aside = env.root / 'moved-aside'
    if how == 'stat_fails_once':
        real_stat = os.stat
        budget = {'fail': 0}

        def stat(path, *args, **kwargs):
            if os.fspath(path) == str(folder) and budget['fail'] > 0:
                budget['fail'] -= 1
                raise PermissionError(13, 'Permission denied', str(path))
            return real_stat(path, *args, **kwargs)

        monkeypatch.setattr(project_catalog, 'os', _OsWithStat(stat))
        env.hooks['during_kill'] = lambda: budget.update(fail=1)
    else:
        def away_and_back():
            shutil.move(str(folder), str(aside))
            env.hooks['during_cache_check'] = lambda: shutil.move(str(aside), str(folder))

        env.hooks['during_kill'] = away_and_back
        real_owns = kiro_integration._build_owns_project

        def owns(*args, **kwargs):
            owned = real_owns(*args, **kwargs)
            env.ops.append(('check', owned))
            fire = env.hooks.pop('during_cache_check', None)
            if fire is not None:
                fire()
            return owned

        monkeypatch.setattr(kiro_integration, '_build_owns_project', owns)

    events = _events(_stream(state))

    kinds = [_kind(e) for e in events]
    after = _after_replacement(env.ops)
    assert not {'cache', 'install', 'spawn'} & set(after), after
    assert kinds[-1] == 'complete', events
    assert 'preview_unavailable' in kinds, f'complete with no preview and no preview_unavailable: {kinds}'
    assert kinds.index('preview_unavailable') < kinds.index('complete')
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['port'] is None and entry['dev_process'] is None
    assert env.spawned[0].killed and len(env.spawned) == 1
    assert _versions(folder) == [0]


def _preview_unavailable_at(env, monkeypatch, folder, where):
    """Make the final phase yield preview_unavailable: the restart's own
    (its server exits before it is ready), or the one the build yields
    after a restart check that failed once and passes again."""
    import os
    if where == 'restart_failed':
        env.exit_codes[2] = 1
        return
    real_stat = os.stat
    budget = {'fail': 0}

    def stat(path, *args, **kwargs):
        if os.fspath(path) == str(folder) and budget['fail'] > 0:
            budget['fail'] -= 1
            raise PermissionError(13, 'Permission denied', str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(project_catalog, 'os', _OsWithStat(stat))
    env.hooks['during_kill'] = lambda: budget.update(fail=1)


@pytest.mark.parametrize('ownership', ['stable', 'lost', 'record_removed', 'record_replaced'])
@pytest.mark.parametrize('where', ['restart_failed', 'check_failed_once'])
def test_ownership_is_checked_again_after_preview_unavailable_before_complete(env, monkeypatch, where, ownership):
    """The client holds the stream at preview_unavailable, and meanwhile
    the folder's identity becomes unreadable. Resuming must not mark the
    entry built or say 'complete': the check before both ran before that
    event, so a build paused at the event the build itself yields (after a
    restart check that failed once) finished on a folder it could no
    longer verify. With ownership stable the saved build completes without
    a preview and Retry starts one. The restart's own preview_unavailable
    (a server that exits before it is ready) is the counter-test: the
    check after the restart already followed it.

    The record variants keep the folder unchanged and remove (or replace)
    the project's catalog record instead: the build stopped, but cleanup
    checked only the folder and the entry before marking it built. The
    files stay; the entry, whose record is no longer the build's, goes."""
    state = AppState()
    folder = env.projects / 'my-app'
    _preview_unavailable_at(env, monkeypatch, folder, where)
    gen = _stream(state)
    events: list = []
    for chunk in gen:
        events.extend(_events([chunk]))
        if events and events[-1].get('status') == 'preview_unavailable':
            break
    else:
        pytest.fail(f'the build never reported preview_unavailable: {events}')
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'building'
    replacement = None
    if ownership == 'lost':
        _unknown_identity(monkeypatch, folder, 'stat_fails')
    elif ownership == 'record_removed':
        assert project_catalog.remove('my-app')
    elif ownership == 'record_replaced':
        replacement = project_catalog.create('my-app', tool_trust='files_and_shell', agent='',
                                             dir_identity=project_catalog.directory_identity(folder))

    events.extend(_events(list(gen)))

    kinds = [_kind(e) for e in events]
    # Either way the saved source and v0 stay where they are.
    assert (folder / 'src' / 'App.tsx').is_file() and _versions(folder) == [0]
    if ownership != 'stable':
        assert 'complete' not in kinds, f'finished on a folder it could not verify: {kinds}'
        assert entry['status'] != 'built', 'the stale entry was finalized'
        assert 'removed or replaced' in events[-1].get('error', ''), events
        assert state.get_project('my-app') is None, 'not adopted as this build'
        if ownership == 'record_replaced':
            assert replacement is not None
            assert project_catalog.instance_id('my-app') == replacement['instance_id'], 'not the build\'s to remove'
        return
    assert kinds[-1] == 'complete' and kinds.index('preview_unavailable') < kinds.index('complete'), kinds
    assert state.get_project('my-app') is entry and entry['status'] == 'built'
    assert entry['port'] is None and entry['dev_process'] is None
    assert all(proc.killed for proc in env.spawned), "no server of the build's is left running"
    # Retry: the start endpoint launches a fresh preview for the saved build.
    started = process_manager.start_project_dev_server_v2('my-app', state)
    retried = env.spawned[-1]
    assert not retried.killed and entry['dev_process'] is retried and entry['port'] == started['port']


# --- an unknown directory identity is never ownership ----------------------

@pytest.mark.parametrize('how', ['no_inode', 'stat_fails'])
def test_an_unknown_identity_at_reservation_stops_the_build_before_any_write(env, monkeypatch, how):
    """The build stops before writing anything and removes nothing either.
    Without an identity, the folder at the path cannot be shown to be the
    one the reservation just created, so even an empty-directory removal
    there could remove a folder put at that path outside the app. Removal
    spies record every request; nothing is signalled or started."""
    import os
    state = AppState()
    folder = env.projects / 'my-app'
    _unknown_identity(monkeypatch, folder, how)
    removals: list = []
    created: list = []
    real_rmdir, real_rmtree, real_create = os.rmdir, shutil.rmtree, project_catalog.create

    def rmdir(path, *args, **kwargs):
        removals.append(('rmdir', os.fspath(path)))
        return real_rmdir(path, *args, **kwargs)

    def rmtree(path, *args, **kwargs):
        removals.append(('rmtree', os.fspath(path)))
        return real_rmtree(path, *args, **kwargs)

    def create(*args, **kwargs):
        created.append(args)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(os, 'rmdir', rmdir)  # Path.rmdir calls it too
    monkeypatch.setattr(shutil, 'rmtree', rmtree)
    monkeypatch.setattr(project_catalog, 'create', create)

    events = _events(_stream(state))

    assert _kind(events[-1]) == 'error', events
    assert 'complete' not in [_kind(e) for e in events]
    assert removals == [], 'no empty-directory or recursive removal of an unverified path'
    assert folder.is_dir() and list(folder.iterdir()) == [], 'left in place, with nothing written into it'
    assert env.ops == [] and env.kiro_runs == [], 'no install, dev server or Kiro run'
    assert created == [] and project_catalog.get('my-app') is None, 'no catalog record'
    assert state.get_project('my-app') is None


def _reserved_run(state, folder, *, saved):
    """A build's state as reserved, with an identity that was never known."""
    folder.mkdir()
    (folder / 'src').mkdir()
    (folder / 'src' / 'App.tsx').write_text('export default () => null', encoding='utf-8')
    record = project_catalog.create('my-app', tool_trust='all_tools', agent='', dir_identity=None)
    run = kiro_integration._BuildRun()
    run.created_here = True
    run.saved = saved
    run.instance_id = record['instance_id']
    run.project_path = folder
    run.dir_identity = None
    run.dev_process = FakeProc()
    run.owned_project = {'id': 'my-app', 'safe_name': 'my-app', 'path': str(folder),
                         'status': 'building', 'port': 4321, 'dev_process': run.dev_process}
    state.set_project('my-app', run.owned_project)
    return run


@pytest.mark.parametrize('saved', [False, True], ids=['partial', 'saved'])
def test_cleanup_never_deletes_or_adopts_a_folder_of_unknown_identity(env, saved):
    state = AppState()
    folder = env.projects / 'my-app'
    run = _reserved_run(state, folder, saved=saved)

    kiro_integration._cleanup_partial_build(run, state, 'my-app', folder)

    assert _files(folder) == ['src/App.tsx'], 'the folder is neither removed nor written'
    assert run.dev_process.killed, "the build's own server is still stopped"
    # Unverifiable, so not described as this build's project either.
    assert state.get_project('my-app') is None


def test_an_identity_that_becomes_unreadable_mid_build_already_fails_closed(env, monkeypatch):
    """Counter-test (passes before the fix): a stat that starts failing after
    reservation never matches the recorded identity (project_catalog.
    same_directory), so the build stops and cleanup keeps the folder."""
    state = AppState()
    folder = env.projects / 'my-app'
    env.hooks['during_kiro'] = lambda: _unknown_identity(monkeypatch, folder, 'stat_fails')

    events = _events(_stream(state))

    assert 'removed or replaced' in events[-1].get('error', ''), events
    assert (folder / 'src' / 'App.tsx').is_file(), 'not deleted'
    assert _versions(folder) == []
    assert state.get_project('my-app') is None


def test_home_neither_lists_nor_writes_into_the_folder_a_refused_reservation_left(env, monkeypatch):
    """A reservation refused for an unknown directory identity leaves its
    empty folder in place, with no catalog record. Home's discovery with
    fresh app state (the next launch) listed it as a 'built' project and
    wrote ncfb/project.json and ncfb/.gitignore into it. An empty folder
    without a record is not a project, so discovery skips it. Counter-test:
    an older project from before the catalog, with files and no record, is
    still listed and registered as before."""
    folder = env.projects / 'my-app'
    with monkeypatch.context() as scoped:
        _unknown_identity(scoped, folder, 'no_inode')
        events = _events(_stream(AppState()))
    assert _kind(events[-1]) == 'error', events
    assert folder.is_dir() and list(folder.iterdir()) == [] and project_catalog.get('my-app') is None
    older = env.projects / 'older-app'
    _write(older / 'src' / 'App.tsx', 'export default () => null')
    _write(older / 'package.json', '{"name": "older"}')
    fresh = AppState()

    listed = {p['id']: p for p in project_service.list_projects(fresh)}

    assert 'my-app' not in listed, listed
    assert fresh.get_project('my-app') is None
    assert list(folder.iterdir()) == [], 'nothing written into the refused folder'
    assert listed['older-app']['status'] == 'built'
    assert (older / 'ncfb' / 'project.json').is_file(), 'the older project is registered as before'
