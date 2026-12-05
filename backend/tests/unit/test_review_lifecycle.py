# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Preview runtime state stays private and shares the project lifecycle."""

import errno
import threading
import json
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import process_manager
import project_catalog
import project_files
import project_service
from errors import APP_LOG_HINT, ApiError, Conflict
import settings_service
import snapshot_service
import version_preview_service as vps
from state import AppState


class FakeProcess:
    pid = 12345

    def __init__(self):
        self.killed = False

    def poll(self):
        return 0 if self.killed else None


@pytest.fixture
def preview(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    root = projects / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('first')
    (root / 'node_modules').mkdir()
    (root / 'node_modules' / 'keep.txt').write_text('dependencies')
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(root), 'status': 'built'})
    # resolve_project_path() reads PROJECTS_DIR from project_files;
    # project_service and process_manager still read their own copies.
    for module in (project_files, project_service, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda path: None)
    monkeypatch.setattr(vps, 'find_npm_executable', lambda: '/usr/bin/npm')
    monkeypatch.setattr(vps, '_serves', lambda process, port: True)
    monkeypatch.setattr(project_service.time, 'sleep', lambda seconds: None)
    process = FakeProcess()
    launch = Mock(return_value=(process, 5555))
    monkeypatch.setattr(vps, '_launch', launch)
    killed = []

    def kill(proc):
        assert proc is not None
        proc.killed = True
        killed.append(proc)

    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)
    version = snapshot_service.create_version(root, 'First', 'build')
    return SimpleNamespace(
        root=root, projects=projects, state=state, process=process, launch=launch,
        killed=killed, timestamp=version['timestamp'],
        snapshot=root / '.history' / version['timestamp'] / 'project',
    )


class Worker(threading.Thread):
    def __init__(self, call, name):
        super().__init__(name=name, daemon=True)
        self.call = call
        self.value = None
        self.error = None

    def run(self):
        try:
            self.value = self.call()
        # Deliberately broad: the worker captures whatever the call raised,
        # including assertion failures, so result() can re-raise it on the
        # test thread instead of losing it in the daemon thread.
        except BaseException as exc:  # noqa: BLE001
            self.error = exc

    def result(self):
        self.join(timeout=5)
        assert not self.is_alive(), f'{self.name} deadlocked'
        if self.error:
            raise self.error
        return self.value


@pytest.fixture
def worker():
    workers = []

    def start(call, name='worker'):
        thread = Worker(call, name)
        workers.append(thread)
        thread.start()
        return thread

    yield start
    for thread in workers:
        thread.result()


def observe_lifecycle_attempt(state, monkeypatch, thread_name='contender'):
    attempted = threading.Event()
    original = state.project_lock

    @contextmanager
    def lock(project_id):
        if threading.current_thread().name == thread_name:
            attempted.set()
        with original(project_id):
            yield

    monkeypatch.setattr(state, 'project_lock', lock)
    return attempted


def start_preview(preview):
    try:
        return vps.start_version_preview('proj', preview.timestamp, preview.state)
    except ApiError as exc:
        # start_version_preview now raises instead of returning the error
        # tuple; surface the same (body, status) so the assertions stay put.
        return exc.to_response()


def act(preview, action):
    if action == 'preview_stop':
        return vps.stop_version_preview('proj', preview.state)
    if action == 'project_stop':
        return process_manager.stop_project_dev_server('proj', preview.state)
    if action == 'delete':
        return project_service.delete_project('proj', preview.state)
    if action == 'bulk_delete':
        return project_service.bulk_delete_projects(['proj'], preview.state)
    if action == 'rename':
        return project_service.rename_project('proj', 'Renamed', preview.state)
    if action == 'delete_snapshot':
        return snapshot_service.delete_project_snapshot('proj', preview.timestamp, preview.state)
    if action == 'rewind':
        generate = snapshot_service.restore_project_snapshot('proj', preview.timestamp, preview.state)
        return list(generate())
    raise AssertionError(action)


@pytest.mark.parametrize('url', ['/api/projects', '/api/projects/proj'])
def test_routes_serialize_real_project_with_active_preview(preview, monkeypatch, url):
    import app

    monkeypatch.setattr(app, 'app_state', preview.state)
    monkeypatch.setattr(app, 'API_TOKEN', '')
    monkeypatch.setitem(app.app.config, 'TESTING', True)
    start_preview(preview)
    runtime = preview.state.get_project('proj')
    runtime['dev_process'] = FakeProcess()
    runtime['lambda_process'] = FakeProcess()
    with app.app.test_client() as client:
        response = client.get(url)

    assert response.status_code == 200
    payload = response.get_json()
    project = payload[0] if isinstance(payload, list) else payload
    assert project['id'] == 'proj'
    assert 'settings' in project
    assert not {'dev_process', 'lambda_process', vps.PREVIEW_KEY} & project.keys()
    assert runtime[vps.PREVIEW_KEY]['process'] is preview.process


@pytest.mark.parametrize('action', [
    'preview_stop', 'project_stop', 'delete', 'bulk_delete', 'rename', 'delete_snapshot', 'rewind',
])
def test_teardown_waits_for_startup_publication(preview, monkeypatch, worker, action):
    if action in ('delete_snapshot', 'rewind'):
        (preview.root / 'src' / 'App.tsx').write_text('second')
        snapshot_service.create_version(preview.root, 'Second', 'edit')
    entered = threading.Event()
    release = threading.Event()
    attempted = observe_lifecycle_attempt(preview.state, monkeypatch)

    def launch(*args):
        entered.set()
        assert release.wait(5)
        return preview.process, 5555

    preview.launch.side_effect = launch
    start = worker(lambda: start_preview(preview))
    try:
        assert entered.wait(5)
        stop = worker(lambda: act(preview, action), name='contender')
        assert attempted.wait(5)
        assert preview.killed == []
        assert preview.root.exists()
    finally:
        release.set()
    assert start.result()['port'] == 5555
    result = stop.result()
    assert preview.killed == [preview.process]
    assert not (preview.snapshot / 'node_modules').is_symlink()
    assert all(vps.PREVIEW_KEY not in project for project in preview.state.projects.values())
    if action in ('delete', 'bulk_delete', 'rename'):
        assert preview.state.get_project('proj') is None
        assert not preview.root.exists()
        assert start_preview(preview)[1] == 404
    elif action == 'delete_snapshot':
        assert result['status'] == 'deleted'
        assert not preview.snapshot.parent.exists()
    elif action == 'rewind':
        assert '"status": "complete"' in result[-1]
        assert (preview.root / 'src' / 'App.tsx').read_text() == 'first'


@pytest.mark.parametrize('same_version', [True, False])
def test_concurrent_preview_starts_reuse_or_replace_once(preview, monkeypatch, worker, same_version):
    (preview.root / 'src' / 'App.tsx').write_text('second')
    newer = snapshot_service.create_version(preview.root, 'Second', 'edit')
    timestamp = preview.timestamp if same_version else newer['timestamp']
    second_process = FakeProcess()
    entered = threading.Event()
    release = threading.Event()
    attempted = observe_lifecycle_attempt(preview.state, monkeypatch)

    def launch(*args):
        if preview.launch.call_count == 1:
            entered.set()
            assert release.wait(5)
            return preview.process, 5555
        return second_process, 5556

    preview.launch.side_effect = launch
    first = worker(lambda: start_preview(preview))
    try:
        assert entered.wait(5)
        second = worker(
            lambda: vps.start_version_preview('proj', timestamp, preview.state),
            name='contender',
        )
        assert attempted.wait(5)
        assert preview.launch.call_count == 1
    finally:
        release.set()
    assert first.result()['port'] == 5555
    assert second.result()['port'] == (5555 if same_version else 5556)
    assert preview.launch.call_count == (1 if same_version else 2)
    assert preview.killed == ([] if same_version else [preview.process])
    assert preview.state.get_project('proj')[vps.PREVIEW_KEY]['timestamp'] == timestamp


@pytest.mark.parametrize('action', ['delete', 'bulk_delete', 'rename'])
@pytest.mark.parametrize('linked', [False, True])
def test_crud_cleans_all_servers_and_preserves_linked_source(preview, tmp_path, action, linked):
    external = tmp_path / 'external'
    if linked:
        preview.root.rename(external)
        preview.root.symlink_to(external, target_is_directory=True)
        # The catalog evidence a linked import writes: without it the link
        # is never followed.
        project_catalog.create('proj', tool_trust='files_and_shell')
        project_catalog.update('proj', link=project_files.adopt_linked_import(
            preview.root, external.resolve(), project_catalog.directory_identity(external)))
        # A discovered link need not have import flags in its cached state.
        preview.state.get_project('proj')['path'] = str(external)
    source_file = preview.root / 'src' / 'App.tsx'
    source_mode = source_file.stat().st_mode
    start_preview(preview)
    dev, legacy = FakeProcess(), FakeProcess()
    preview.state.get_project('proj').update(dev_process=dev, lambda_process=legacy, port=3000)

    result = act(preview, action)

    assert isinstance(result, dict)
    assert preview.killed == [preview.process, dev, legacy]
    assert preview.state.get_project('proj') is None
    assert not preview.root.exists()
    if action == 'rename':
        renamed = preview.state.get_project('renamed')
        assert renamed['port'] is None
        assert renamed['dev_process'] is None
        assert renamed['lambda_process'] is None
        assert vps.PREVIEW_KEY not in renamed
        root = Path(renamed['path'])
        assert root == (external if linked else preview.projects / 'renamed')
        assert not (root / '.history' / preview.timestamp / 'project' / 'node_modules').exists()
    if linked:
        assert (external / 'src' / 'App.tsx').read_text() == 'first'
        assert (external / 'src' / 'App.tsx').stat().st_mode == source_mode
        assert (external / 'node_modules' / 'keep.txt').read_text() == 'dependencies'
        assert (external / '.history' / preview.timestamp / 'metadata.json').exists()
        assert not (external / '.history' / preview.timestamp / 'project' / 'node_modules').exists()


def test_timestamp_filtered_stop_preserves_other_preview(preview):
    start_preview(preview)
    with preview.state.project_lock('proj'):
        result = vps._stop_version_preview_locked(
            'proj', preview.state, timestamp='20260101_000000_000000',
        )
    assert result['status'] == 'stopped'
    assert preview.killed == []
    assert (preview.snapshot / 'node_modules').exists()
    with preview.state.project_lock('proj'):
        assert vps._stop_version_preview_locked(
            'proj', preview.state, timestamp=preview.timestamp,
        ) == {'status': 'stopped'}
    assert preview.killed == [preview.process]


def test_failed_launch_unlinks_and_releases_lifecycle_lock(preview):
    preview.launch.side_effect = OSError('spawn failed')
    assert start_preview(preview) == (
        {'error': f'The preview of this version could not be started. {APP_LOG_HINT}'}, 500)
    assert vps.PREVIEW_KEY not in preview.state.get_project('proj')
    assert not (preview.snapshot / 'node_modules').exists()
    preview.launch.side_effect = None
    assert start_preview(preview)['port'] == 5555


def test_preview_acquires_version_lock_after_lifecycle_before_history_read(preview, monkeypatch, worker):
    attempted = threading.Event()
    original = snapshot_service.project_version_lock
    lifecycle = preview.state.project_lock('proj')
    read = Mock(wraps=vps._read_metadata)
    monkeypatch.setattr(vps, '_read_metadata', read)

    @contextmanager
    def version_lock(path):
        assert lifecycle.locked()
        attempted.set()
        with original(path):
            yield

    monkeypatch.setattr(vps, 'project_version_lock', version_lock)
    with original(preview.root):
        start = worker(lambda: start_preview(preview))
        assert attempted.wait(5)
        read.assert_not_called()
        preview.launch.assert_not_called()
    assert start.result()['port'] == 5555


def test_preview_holds_version_lock_until_runtime_publication(preview, monkeypatch):
    original = snapshot_service.project_version_lock

    @contextmanager
    def version_lock(path):
        with original(path):
            yield
            assert preview.state.get_project('proj')[vps.PREVIEW_KEY]['process'] is preview.process

    monkeypatch.setattr(vps, 'project_version_lock', version_lock)
    start_preview(preview)


def test_rename_locks_both_ids_in_consistent_order(preview, monkeypatch, worker):
    (preview.projects / 'other').mkdir()
    original_lifecycle = preview.state.project_lock
    original_version = snapshot_service.project_version_lock
    acquisitions: dict = {}

    @contextmanager
    def lifecycle_lock(project_id):
        acquisitions.setdefault(threading.current_thread().name, []).append(project_id)
        with original_lifecycle(project_id):
            yield

    @contextmanager
    def version_lock(path):
        assert original_lifecycle('proj').locked()
        assert original_lifecycle('other').locked()
        with original_version(path):
            yield

    monkeypatch.setattr(preview.state, 'project_lock', lifecycle_lock)
    monkeypatch.setattr(project_service, 'project_version_lock', version_lock)
    gate = threading.Barrier(2)

    def rename(source, target):
        gate.wait(timeout=5)
        try:
            return project_service.rename_project(source, target, preview.state)
        except Conflict as exc:
            # rename_project now raises instead of returning the 409 tuple;
            # surface the same (body, status) so the assertions below stay put.
            return exc.to_response()

    first = worker(lambda: rename('proj', 'other'), name='forward')
    second = worker(lambda: rename('other', 'proj'), name='reverse')
    assert first.result()[1] == 409
    assert second.result()[1] == 409
    assert acquisitions == {'forward': ['other', 'proj'], 'reverse': ['other', 'proj']}


def test_bulk_delete_retains_partial_failures(monkeypatch):
    monkeypatch.setattr(project_service, 'delete_project', Mock(side_effect=[
        ({'status': 'partial', 'warning': 'locked file'}, 207),
        {'status': 'deleted'},
    ]))
    assert project_service.bulk_delete_projects(['failed', 'ok'], AppState()) == {
        'status': 'ok', 'deleted': ['ok'], 'errors': [{'id': 'failed', 'error': 'locked file'}],
    }


def test_bulk_delete_reports_raised_failures_without_their_exception_text(monkeypatch):
    """A Conflict's message is written for the client and is kept, and a
    permission error gets its fixed advice; an unexpected exception's text
    (here a local path) stays in the log."""
    monkeypatch.setattr(project_service, 'delete_project', Mock(side_effect=[
        Conflict('Project is still building'),
        PermissionError(errno.EACCES, 'Permission denied', '/Users/someone/Documents/projects/locked'),
        OSError(errno.EIO, 'Input/output error', '/Users/someone/Documents/projects/flaky'),
        {'status': 'deleted'},
    ]))
    assert project_service.bulk_delete_projects(['busy', 'locked', 'flaky', 'ok'], AppState()) == {
        'status': 'ok', 'deleted': ['ok'], 'errors': [
            {'id': 'busy', 'error': 'Project is still building'},
            {'id': 'locked', 'error': "The app doesn't have permission to write the project files. "
                                      "Check the folder's permissions."},
            {'id': 'flaky', 'error': 'Delete failed'},
        ],
    }


def test_listing_during_delete_does_not_resurrect_cached_project(preview, monkeypatch, worker):
    start_preview(preview)
    entered = threading.Event()
    release = threading.Event()
    attempted = observe_lifecycle_attempt(preview.state, monkeypatch)
    original_kill = process_manager.kill_process_tree

    def kill(proc):
        entered.set()
        assert release.wait(5)
        original_kill(proc)

    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)
    deletion = worker(lambda: act(preview, 'delete'))
    try:
        assert entered.wait(5)
        listing = worker(lambda: project_service.list_projects(preview.state), name='contender')
        assert attempted.wait(5)
    finally:
        release.set()
    assert deletion.result() == {'status': 'deleted'}
    assert listing.result() == []
    assert preview.state.get_project('proj') is None


def test_rename_to_same_id_does_not_reacquire_lock_or_stop_preview(preview, worker):
    start_preview(preview)
    result = worker(lambda: project_service.rename_project('proj', 'Proj', preview.state)).result()
    assert result == {'status': 'ok', 'project_id': 'proj', 'renamed': False}
    assert preview.killed == []
    assert preview.state.get_project('proj')[vps.PREVIEW_KEY]['process'] is preview.process


@pytest.mark.skipif(sys.platform == 'win32', reason='Native npm.cmd launch needs Windows packaging smoke')
def test_real_preview_process_is_serializable_and_stopped(tmp_path, monkeypatch):
    npm = shutil.which('npm')
    if not npm:
        pytest.skip('npm is required for a real-process preview smoke')
    root = tmp_path / 'project'
    root.mkdir()
    (root / 'node_modules').mkdir()
    (root / 'package.json').write_text(json.dumps({'scripts': {'dev': 'node server.cjs'}}))
    (root / 'server.cjs').write_text(
        "const http = require('node:http');\n"
        "const port = Number(process.argv[process.argv.indexOf('--port') + 1]);\n"
        "http.createServer((req, res) => res.end('preview')).listen(port, '127.0.0.1');\n"
    )
    monkeypatch.setattr(vps, 'find_npm_executable', lambda: npm)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    state = AppState()
    state.set_project('project', {'id': 'project', 'path': str(root), 'status': 'built'})
    version = snapshot_service.create_version(root, 'Preview smoke')
    process = None
    try:
        result = vps.start_version_preview('project', version['timestamp'], state)
        assert isinstance(result, dict) and 'port' in result, result
        process = state.get_project('project')[vps.PREVIEW_KEY]['process']
        assert process.poll() is None
        assert json.loads(json.dumps(project_service.get_project('project', state)))['id'] == 'project'
        assert process_manager.stop_project_dev_server('project', state) == {'status': 'stopped'}
        assert process.poll() is not None
        assert not process_manager._port_accepts(result['port'])
        entry = state.get_project('project')
        assert entry is not None and vps.PREVIEW_KEY not in entry
    finally:
        if process is not None and process.poll() is None:
            process_manager.kill_process_tree(process)
        vps.stop_version_preview('project', state)
