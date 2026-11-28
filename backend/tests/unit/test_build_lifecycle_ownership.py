# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A running first build owns its project until it finishes.

Regression: deleting or renaming a project during its background first build
left Kiro running; the build then wrote its request and first version into
whatever folder had the same name, and a deleted project came back broken.
Delete, rename, duplicate and bulk delete are now refused while the build
runs, and the build checks before each later write that the project is still
the one it reserved (same state entry, same catalog instance id).
"""

import json
import shutil
import subprocess
import threading

import pytest

import app as app_module
import config
import kiro_integration
import process_manager
import project_catalog
import project_files
import project_service
import settings_service
import snapshot_service
from errors import Conflict
from state import AppState


class FakeProc:
    pid = 4242

    def __init__(self):
        self.killed = False

    def poll(self):
        return 0 if self.killed else None


@pytest.fixture
def build_env(tmp_path, monkeypatch):
    template = tmp_path / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'src' / 'App.tsx').write_text('export default () => null', encoding='utf-8')
    (template / 'package.json').write_text('{"name": "t"}', encoding='utf-8')
    projects = tmp_path / 'projects'
    projects.mkdir()

    monkeypatch.setattr(config, 'FRONTEND_TEMPLATE_DIR', template)
    for module in (kiro_integration, project_files, project_service, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda s: None)
    # Fake dev servers listen nowhere: do not wait for the first one.
    monkeypatch.setattr(kiro_integration, 'FIRST_PREVIEW_WAIT_S', 0.0)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/test/npm')
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout='', stderr=''))
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', lambda *a, **k: FakeProc())
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: setattr(proc, 'killed', True))

    def no_restart(project, *args, **_callbacks):
        return
        yield  # pragma: no cover

    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', no_restart)

    versions = []
    real_create_version = snapshot_service.create_version

    def recording_create_version(project_path, *args, **kwargs):
        versions.append(project_path)
        return real_create_version(project_path, *args, **kwargs)

    monkeypatch.setattr(snapshot_service, 'create_version', recording_create_version)

    hooks: dict = {}

    def kiro(prompt, cwd, app_state=None, **kw):
        yield 'thinking...'
        if 'during_kiro' in hooks:
            hooks['during_kiro']()
        yield 'done.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)
    return projects, hooks, versions


def _start(state, settings=None):
    request = {'name': 'My App', 'requirements': 'an app'}
    if settings:
        request['settings'] = settings
    gen = kiro_integration.build_project_stream(request, state)()
    for chunk in gen:
        if 'Kiro is writing your code' in chunk:
            return gen
    pytest.fail('build never reached the Kiro run')


def _events(chunks):
    return [json.loads(c[len('data: '):]) for c in chunks if c.startswith('data: ')]


def test_lifecycle_actions_are_refused_while_the_first_build_runs(build_env, flask_app, monkeypatch):
    projects, _hooks, versions = build_env
    state = AppState()
    monkeypatch.setattr(app_module, 'app_state', state)
    gen = _start(state)
    folder = projects / 'my-app'

    with pytest.raises(Conflict, match='still building'):
        project_service.delete_project('my-app', state)
    with pytest.raises(Conflict, match='still building'):
        project_service.rename_project('my-app', 'Other App', state)
    with pytest.raises(Conflict, match='still building'):
        project_service.rename_project('my-app', 'My App', state)  # same folder, new display name
    with pytest.raises(Conflict, match='still building'):
        project_service.duplicate_project('my-app', state)
    bulk = project_service.bulk_delete_projects(['my-app'], state)
    assert bulk['deleted'] == [] and 'still building' in bulk['errors'][0]['error']
    with flask_app.test_client() as client:
        assert client.delete('/api/projects/my-app').status_code == 409
        assert client.post('/api/projects/my-app/rename', json={'name': 'Other'}).status_code == 409
        assert client.post('/api/projects/my-app/duplicate', json={}).status_code == 409
        response = client.post('/api/projects/bulk-delete', json={'project_ids': ['my-app']})
        assert response.status_code == 200 and response.get_json()['deleted'] == []
    assert sorted(p.name for p in projects.iterdir()) == ['my-app']

    events = _events(list(gen))

    assert events[-1] == {'status': 'complete', 'project_id': 'my-app'}
    project = state.get_project('my-app')
    assert project is not None and project['status'] == 'built'
    assert versions == [folder] and (folder / 'src' / 'App.tsx').is_file()
    # Once built, the same actions work again.
    assert project_service.duplicate_project('my-app', state)['project_id'] == 'my-app-copy'
    assert project_service.delete_project('my-app-copy', state) == {'status': 'deleted'}


def test_cancel_removes_the_project_and_its_record(build_env):
    projects, _hooks, _versions = build_env
    state = AppState()
    gen = _start(state)
    first = project_catalog.instance_id('my-app')
    assert first is not None

    gen.close()  # Cancel build

    assert state.get_project('my-app') is None
    assert not (projects / 'my-app').exists()
    assert project_catalog.get('my-app') is None

    events = _events(list(kiro_integration.build_project_stream({'name': 'My App'}, state)()))
    assert events[-1]['status'] == 'complete'
    second = project_catalog.instance_id('my-app')
    assert second is not None and second != first


def _replace(state, projects, mode):
    """Remove the building project behind the build's back and put another
    project under the same id (bypassing the refusal tested above)."""
    folder = projects / 'my-app'
    state.remove_project('my-app')
    shutil.rmtree(folder)
    project_catalog.remove('my-app')
    folder.mkdir()
    (folder / 'marker.txt').write_text('replacement', encoding='utf-8')
    record = project_catalog.create('my-app', tool_trust='files_and_shell') if mode != 'no-record' else None
    entry = {'id': 'my-app', 'path': str(folder), 'status': 'built'}
    if mode == 'registered':
        state.set_project('my-app', entry)
    return record, entry


@pytest.mark.parametrize('mode', ['registered', 'unregistered', 'no-record'])
@pytest.mark.parametrize('when', ['during_kiro', 'during_reflection'])
def test_a_same_id_replacement_never_receives_the_old_builds_writes(build_env, monkeypatch, mode, when):
    projects, hooks, versions = build_env
    state = AppState()
    replaced: dict = {}

    def replace():
        replaced['record'], replaced['entry'] = _replace(state, projects, mode)

    if when == 'during_kiro':
        hooks['during_kiro'] = replace
    else:
        def reflection(*args, **kwargs):
            replace()
            yield 'data: {"type": "reflection"}\n\n'
        monkeypatch.setattr(kiro_integration, '_run_build_reflection', reflection)

    events = _events(list(kiro_integration.build_project_stream({'name': 'My App'}, state)()))

    assert 'removed or replaced' in events[-1].get('error', '')
    assert not any(e.get('status') == 'complete' for e in events)
    folder = projects / 'my-app'
    assert [p.name for p in folder.iterdir()] == ['marker.txt']
    assert versions == []
    record = project_catalog.get('my-app')
    assert record == replaced['record']
    assert state.get_project('my-app') is (replaced['entry'] if mode == 'registered' else None)


def test_a_completed_build_keeps_its_record_and_chosen_trust(build_env):
    _projects, _hooks, _versions = build_env
    state = AppState()

    events = _events(list(kiro_integration.build_project_stream(
        {'name': 'My App', 'settings': {'tool_trust': 'all_tools'}}, state)()))

    assert events[-1]['status'] == 'complete'
    record = project_catalog.get('my-app')
    assert record is not None and record['tool_trust'] == 'all_tools'
    fresh = AppState()
    project_service.list_projects(fresh)
    project = fresh.get_project('my-app')
    assert project is not None
    assert settings_service.effective_project_settings(project)['tool_trust'] == 'all_tools'


def test_a_build_whose_record_cannot_be_written_does_not_start(build_env, monkeypatch):
    projects, _hooks, _versions = build_env

    def broken_create(*args, **kwargs):
        raise OSError('read-only volume')

    monkeypatch.setattr(project_catalog, 'create', broken_create)
    state = AppState()

    events = _events(list(kiro_integration.build_project_stream({'name': 'My App'}, state)()))

    assert 'error' in events[-1]
    assert list(projects.iterdir()) == []
    assert state.projects == {}


def test_a_delete_from_another_thread_is_refused_during_the_kiro_run(build_env):
    projects, hooks, versions = build_env
    state = AppState()
    in_kiro, release = threading.Event(), threading.Event()

    def hold():
        in_kiro.set()
        assert release.wait(10)

    hooks['during_kiro'] = hold
    chunks: list = []
    worker = threading.Thread(target=lambda: chunks.extend(
        kiro_integration.build_project_stream({'name': 'My App'}, state)()))
    worker.start()
    try:
        assert in_kiro.wait(10)
        outcome: dict = {}

        def delete():
            try:
                outcome['result'] = project_service.delete_project('my-app', state)
            except Conflict as e:
                outcome['conflict'] = str(e)

        deleter = threading.Thread(target=delete)
        deleter.start()
        deleter.join(10)
        assert 'still building' in outcome.get('conflict', '')
    finally:
        release.set()
        worker.join(10)

    assert _events(chunks)[-1] == {'status': 'complete', 'project_id': 'my-app'}
    assert versions == [projects / 'my-app']


def test_delete_waits_for_a_duplicate_that_is_copying(build_env, monkeypatch):
    projects, _hooks, _versions = build_env
    source = projects / 'app'
    (source / 'src').mkdir(parents=True)
    (source / 'src' / 'App.tsx').write_text('export default () => null', encoding='utf-8')
    state = AppState()
    state.set_project('app', {'id': 'app', 'path': str(source), 'status': 'built'})
    copying, release = threading.Event(), threading.Event()
    real_copy = project_service._copy_project_tree

    def slow_copy(src, dst, tag):
        copying.set()
        assert release.wait(10)
        return real_copy(src, dst, tag)

    monkeypatch.setattr(project_service, '_copy_project_tree', slow_copy)
    order: list = []
    duplicator = threading.Thread(target=lambda: order.append(
        ('duplicated', project_service.duplicate_project('app', state)['project_id'])))
    deleter = threading.Thread(target=lambda: order.append(
        ('deleted', project_service.delete_project('app', state))))
    duplicator.start()
    try:
        assert copying.wait(10)
        deleter.start()
        deleter.join(0.3)
        assert deleter.is_alive(), 'delete must wait for the locked duplicate'
    finally:
        release.set()
        duplicator.join(10)
        deleter.join(10)

    assert order == [('duplicated', 'app-copy'), ('deleted', {'status': 'deleted'})]
    assert (projects / 'app-copy' / 'src' / 'App.tsx').is_file()
    assert not source.exists()
