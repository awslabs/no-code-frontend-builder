# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Authenticated shutdown cleanup touches only registered project runtimes."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

import app
import process_manager
import project_catalog
import project_files
import version_preview_service as vps
from errors import InternalError
from state import AppState


@pytest.fixture
def shutdown_state(monkeypatch):
    state = AppState()
    monkeypatch.setattr(app, 'app_state', state)
    monkeypatch.setattr(app, 'API_TOKEN', 'shutdown-test-token')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', False)
    return state


@pytest.fixture
def auth_headers():
    return {app.API_AUTH_HEADER_NAME: 'shutdown-test-token'}


@pytest.fixture
def runtime(tmp_path, monkeypatch, shutdown_state):
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(process_manager, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)

    def create(project_id):
        root = projects / project_id
        source = root / 'src' / 'App.tsx'
        source.parent.mkdir(parents=True)
        source.write_text('live source', encoding='utf-8')
        dependencies = root / 'node_modules' / 'dependency' / 'index.js'
        dependencies.parent.mkdir(parents=True)
        dependencies.write_text('dependency target', encoding='utf-8')
        snapshot = root / '.history' / '20261101_120000_000000' / 'project'
        snapshot_source = snapshot / 'src' / 'App.tsx'
        snapshot_source.parent.mkdir(parents=True)
        snapshot_source.write_text('historical source', encoding='utf-8')
        metadata = snapshot.parent / 'metadata.json'
        metadata.write_text('{"version": 0}', encoding='utf-8')
        older = root / '.history' / '20261001_120000_000000' / 'project'
        older.mkdir(parents=True)
        (older / 'keep.txt').write_text('older history', encoding='utf-8')
        assert vps.link_node_modules(older, root)
        vps.link_ignore_boundary(older)
        assert vps.link_node_modules(snapshot, root)
        vps.link_ignore_boundary(snapshot)
        preview, live, legacy = (Mock() for _ in range(3))
        for proc in (preview, live, legacy):
            proc.poll.return_value = None
        project = {
            'id': project_id,
            'path': str(root),
            'port': 3000,
            'dev_process': live,
            'lambda_process': legacy,
            vps.PREVIEW_KEY: {
                'timestamp': snapshot.parent.name,
                'version': 0,
                'port': 3001,
                'process': preview,
                'snapshot_project': str(snapshot),
                'project_identity': project_catalog.directory_identity(root),
                'snapshot_identity': project_catalog.directory_identity(snapshot),
            },
        }
        shutdown_state.set_project(project_id, project)
        return SimpleNamespace(
            root=root, source=source, dependencies=dependencies, snapshot=snapshot,
            snapshot_source=snapshot_source, metadata=metadata, older=older,
            preview=preview, live=live, legacy=legacy, project=project,
        )

    return create


@pytest.mark.parametrize('token', [None, 'wrong-token', '\xff'])
def test_stop_all_rejects_invalid_token_before_cleanup(
        monkeypatch, flask_app, shutdown_state, runtime, token):
    project = runtime('registered')
    stop = Mock()
    listing = Mock(wraps=shutdown_state.list_projects)
    kill = Mock()
    monkeypatch.setattr(process_manager, 'stop_all_project_dev_servers', stop)
    monkeypatch.setattr(shutdown_state, 'list_projects', listing)
    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)
    headers = {} if token is None else {app.API_AUTH_HEADER_NAME: token}

    with flask_app.test_client() as client:
        response = client.post('/api/projects/stop-all', headers=headers)

    assert response.status_code == 401
    stop.assert_not_called()
    listing.assert_not_called()
    kill.assert_not_called()
    assert project.project['dev_process'] is project.live
    assert project.project[vps.PREVIEW_KEY]['process'] is project.preview
    assert (project.snapshot / 'node_modules').exists()


def test_stop_all_fails_closed_without_configured_token(
        monkeypatch, flask_app, shutdown_state):
    monkeypatch.setattr(app, 'API_TOKEN', '')
    stop = Mock()
    monkeypatch.setattr(process_manager, 'stop_all_project_dev_servers', stop)

    with flask_app.test_client() as client:
        response = client.post('/api/projects/stop-all')

    assert response.status_code == 401
    stop.assert_not_called()


def test_authorized_post_delegates_to_registered_state(
        monkeypatch, flask_app, shutdown_state, auth_headers):
    stop = Mock(return_value={'status': 'stopped'})
    monkeypatch.setattr(process_manager, 'stop_all_project_dev_servers', stop)

    with flask_app.test_client() as client:
        response = client.post('/api/projects/stop-all', headers=auth_headers)

    assert response.status_code == 200
    assert response.get_json() == {'status': 'stopped'}
    stop.assert_called_once_with(shutdown_state)


def test_get_cannot_stop_projects(
        monkeypatch, flask_app, shutdown_state, auth_headers, runtime):
    project = runtime('registered')
    stop = Mock()
    kill = Mock()
    monkeypatch.setattr(process_manager, 'stop_all_project_dev_servers', stop)
    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)

    with flask_app.test_client() as client:
        response = client.get('/api/projects/stop-all', headers=auth_headers)

    # GET may match the existing project lookup route, but never cleanup.
    assert response.status_code in (404, 405)
    stop.assert_not_called()
    kill.assert_not_called()
    assert shutdown_state.list_projects() == {'registered': project.project}
    assert project.project['dev_process'] is project.live
    assert project.project[vps.PREVIEW_KEY]['process'] is project.preview
    assert (project.snapshot / 'node_modules').exists()


def test_stop_all_cleans_links_and_servers_idempotently_without_scanning(
        monkeypatch, flask_app, shutdown_state, auth_headers, runtime):
    registered = runtime('registered')
    unregistered = runtime('unregistered')
    shutdown_state.remove_project('unregistered')
    killed = []

    def kill(proc):
        killed.append(proc)
        proc.poll.return_value = 0

    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)
    stop = Mock(wraps=process_manager.stop_project_dev_server)
    monkeypatch.setattr(process_manager, 'stop_project_dev_server', stop)
    original_mode = registered.source.stat().st_mode
    assert (registered.snapshot / 'node_modules').is_symlink() or (
        registered.snapshot / 'node_modules').is_dir()

    with flask_app.test_client() as client:
        first = client.post('/api/projects/stop-all', headers=auth_headers)
        second = client.post('/api/projects/stop-all', headers=auth_headers)
        health = client.get('/api/health', headers=auth_headers)

    assert first.status_code == second.status_code == health.status_code == 200
    assert first.get_json() == second.get_json() == {'status': 'stopped'}
    assert stop.call_args_list == [call('registered', shutdown_state)] * 2
    assert killed == [registered.preview, registered.live, registered.legacy]
    assert all(proc.poll() == 0 for proc in killed)
    assert registered.project['dev_process'] is None
    assert registered.project['lambda_process'] is None
    assert registered.project['port'] is None
    assert vps.PREVIEW_KEY not in registered.project
    assert shutdown_state.get_project('registered') is registered.project
    assert not (registered.snapshot / 'node_modules').exists()
    assert not (registered.snapshot / 'node_modules').is_symlink()
    assert not (registered.snapshot / '.git').exists()
    assert registered.source.read_text(encoding='utf-8') == 'live source'
    assert registered.source.stat().st_mode == original_mode
    assert registered.dependencies.read_text(encoding='utf-8') == 'dependency target'
    assert registered.snapshot_source.read_text(encoding='utf-8') == 'historical source'
    assert registered.metadata.read_text(encoding='utf-8') == '{"version": 0}'
    assert (registered.older / 'keep.txt').read_text(encoding='utf-8') == 'older history'
    assert (registered.older / 'node_modules').exists()
    assert (registered.older / '.git').is_dir()
    assert (unregistered.snapshot / 'node_modules').exists()
    assert (unregistered.snapshot / '.git').is_dir()
    assert unregistered.preview.poll() is None
    assert unregistered.live.poll() is None


def test_empty_registry_is_idempotent(monkeypatch, shutdown_state):
    stop = Mock()
    monkeypatch.setattr(process_manager, 'stop_project_dev_server', stop)

    assert process_manager.stop_all_project_dev_servers(shutdown_state) == {'status': 'stopped'}
    assert process_manager.stop_all_project_dev_servers(shutdown_state) == {'status': 'stopped'}
    stop.assert_not_called()


def test_registry_is_copied_before_cleanup(monkeypatch, shutdown_state):
    shutdown_state.set_project('first', {'id': 'first'})
    shutdown_state.set_project('second', {'id': 'second'})

    def stop(project_id, state):
        if project_id == 'first':
            state.remove_project('first')
            state.set_project('new', {'id': 'new'})
        return {'status': 'stopped'}

    cleanup = Mock(side_effect=stop)
    monkeypatch.setattr(process_manager, 'stop_project_dev_server', cleanup)

    assert process_manager.stop_all_project_dev_servers(shutdown_state) == {'status': 'stopped'}
    assert cleanup.call_args_list == [
        call('first', shutdown_state), call('second', shutdown_state),
    ]


@pytest.mark.parametrize('failure', [
    OSError('private cleanup path'),
    RuntimeError('private cleanup path'),
    InternalError('private cleanup path'),
    ({'error': 'private cleanup path'}, 500),
    ({'error': 'Project not found'}, 404),
])
def test_failure_still_cleans_other_project_and_returns_generic_error(
        monkeypatch, flask_app, shutdown_state, auth_headers, runtime, failure):
    failed = runtime('failed')
    other = runtime('other')
    original_stop = process_manager.stop_project_dev_server

    def stop(project_id, state):
        if project_id == 'failed':
            if isinstance(failure, Exception):
                raise failure
            return failure
        return original_stop(project_id, state)

    cleanup = Mock(side_effect=stop)
    killed = []

    def kill(proc):
        killed.append(proc)
        proc.poll.return_value = 0

    monkeypatch.setattr(process_manager, 'stop_project_dev_server', cleanup)
    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)

    with flask_app.test_client() as client:
        response = client.post('/api/projects/stop-all', headers=auth_headers)

    assert response.status_code == 500
    assert response.get_json() == {
        'error': 'Some project dev servers could not be stopped',
    }
    assert cleanup.call_args_list == [
        call('failed', shutdown_state), call('other', shutdown_state),
    ]
    assert killed == [other.preview, other.live, other.legacy]
    assert other.project['dev_process'] is None
    assert other.project['port'] is None
    assert vps.PREVIEW_KEY not in other.project
    assert not (other.snapshot / 'node_modules').exists()
    assert other.dependencies.read_text(encoding='utf-8') == 'dependency target'
    assert failed.project['dev_process'] is failed.live
    assert (failed.snapshot / 'node_modules').exists()


def test_preview_cleanup_exception_releases_lock_and_continues(
        monkeypatch, flask_app, shutdown_state, auth_headers, runtime):
    failed = runtime('failed')
    other = runtime('other')
    original_stop = vps._stop_version_preview_locked

    def stop_preview(project_id, state):
        if project_id == 'failed':
            raise OSError('private preview path')
        return original_stop(project_id, state)

    def kill(proc):
        proc.poll.return_value = 0

    monkeypatch.setattr(vps, '_stop_version_preview_locked', stop_preview)
    monkeypatch.setattr(process_manager, 'kill_process_tree', kill)

    with flask_app.test_client() as client:
        response = client.post('/api/projects/stop-all', headers=auth_headers)

    assert response.status_code == 500
    assert response.get_json() == {
        'error': 'Some project dev servers could not be stopped',
    }
    assert not shutdown_state.project_lock('failed').locked()
    assert not shutdown_state.project_lock('other').locked()
    assert (failed.snapshot / 'node_modules').exists()
    assert other.preview.poll() == other.live.poll() == other.legacy.poll() == 0
    assert vps.PREVIEW_KEY not in other.project
    assert not (other.snapshot / 'node_modules').exists()
