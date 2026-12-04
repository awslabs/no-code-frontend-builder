# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cancelling a build (closing its SSE stream) must remove the dev server,
the state entry, and the partial project — not leave it stuck 'building'."""

import subprocess

import pytest

import config
import kiro_integration
import project_files
import process_manager
from state import AppState


class FakeProc:
    def __init__(self):
        self.killed = False
        self.pid = 4242

    def poll(self):
        return None if not self.killed else 0


@pytest.fixture
def build_env(tmp_path, monkeypatch):
    template = tmp_path / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'src' / 'App.tsx').write_text('export default () => null')
    (template / 'package.json').write_text('{"name": "t"}')
    projects = tmp_path / 'projects'
    projects.mkdir()

    monkeypatch.setattr(config, 'FRONTEND_TEMPLATE_DIR', template)
    monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', projects)
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(process_manager.time, 'sleep', lambda s: None)
    # Fake dev servers listen nowhere: do not wait for the first one.
    monkeypatch.setattr(kiro_integration, 'FIRST_PREVIEW_WAIT_S', 0.0)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/test/npm')
    import settings_service
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')

    monkeypatch.setattr(subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout='', stderr=''))
    fake_dev = FakeProc()
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', lambda *a, **k: fake_dev)

    killed: list = []

    def record_kill(proc):
        killed.append(proc)
        proc.killed = True

    monkeypatch.setattr(process_manager, 'kill_process_tree', record_kill)

    def endless_kiro(prompt, cwd, app_state=None, **kw):
        yield 'thinking...'
        yield 'still working...'
        while True:
            yield 'more output'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', endless_kiro)
    return projects, killed, fake_dev


def test_cancelled_build_cleans_up(build_env):
    projects, killed, fake_dev = build_env
    state = AppState()
    gen_fn = kiro_integration.build_project_stream({'name': 'My App', 'requirements': 'an app'}, state)
    assert callable(gen_fn), gen_fn
    gen = gen_fn()

    saw_registration = False
    for chunk in gen:
        if 'preview_ready' in chunk:
            saw_registration = True
            break
    assert saw_registration
    assert state.get_project('my-app') is not None
    assert (projects / 'my-app').exists()

    gen.close()  # the client hit Cancel build / disconnected

    assert state.get_project('my-app') is None, 'state entry must be removed'
    assert not (projects / 'my-app').exists(), 'partial project dir must be removed'
    assert fake_dev in killed, 'dev server must be killed'


def test_failed_build_cleans_up(build_env, monkeypatch):
    projects, killed, fake_dev = build_env

    def exploding_kiro(prompt, cwd, app_state=None, **kw):
        raise RuntimeError('kiro fell over')
        yield  # pragma: no cover

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', exploding_kiro)
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App', 'requirements': 'x'}, state)()
    chunks = list(gen)
    assert any('error' in c for c in chunks)
    assert state.get_project('my-app') is None
    assert not (projects / 'my-app').exists()
    assert fake_dev in killed


@pytest.mark.parametrize('close_at_complete', [True, False])
def test_completed_build_keeps_resources(build_env, monkeypatch, close_at_complete):
    projects, killed, fake_dev = build_env
    replacement_dev = FakeProc()

    def finished_kiro(*args, **kwargs):
        yield 'Finished writing the app.'

    def restart(project, *args, on_spawn=None, **_checks):
        project['dev_process'] = replacement_dev
        if on_spawn is not None:
            on_spawn(replacement_dev)
        yield 'data: {"status": "restarting"}\n\n'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', finished_kiro)
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', restart)
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    for chunk in gen:
        if '"status": "complete"' in chunk:
            break
    else:
        pytest.fail('Build did not complete')

    if close_at_complete:
        gen.close()
    else:
        assert list(gen) == []

    project = state.get_project('my-app')
    assert project['status'] == 'built'
    assert project['has_conversation'] is True
    assert project['dev_process'] is replacement_dev
    assert (projects / 'my-app' / 'src' / 'App.tsx').is_file()
    assert not killed
    assert not fake_dev.killed and not replacement_dev.killed


@pytest.mark.parametrize('directory_exists', [True, False])
def test_rejected_existing_project_close_keeps_state_and_process(build_env, directory_exists):
    projects, killed, _ = build_env
    project_path = projects / 'my-app'
    if directory_exists:
        project_path.mkdir()
        (project_path / 'keep.txt').write_text('existing content')
    existing = {'status': 'built', 'dev_process': FakeProc()}
    state = AppState()
    state.set_project('my-app', existing)
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()

    assert 'Project already exists' in next(gen)
    gen.close()

    assert state.get_project('my-app') is existing
    assert existing['status'] == 'built'
    assert not killed
    if directory_exists:
        assert (project_path / 'keep.txt').read_text() == 'existing content'
    else:
        assert not project_path.exists()


def test_same_name_race_close_keeps_other_build(build_env):
    projects, killed, _ = build_env
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    assert 'Setting up project' in next(gen)
    (projects / 'my-app').mkdir()
    existing = {'status': 'building', 'dev_process': FakeProc()}
    state.set_project('my-app', existing)

    assert 'Project already exists' in next(gen)
    gen.close()

    assert state.get_project('my-app') is existing
    assert (projects / 'my-app').is_dir()
    assert not killed


def test_cancellation_closes_active_kiro_before_deleting_project(build_env, monkeypatch):
    projects, killed, fake_dev = build_env
    closed = []

    def active_kiro():
        try:
            yield 'Writing app files.'
            pytest.fail('Cancelled Kiro must not resume')
        finally:
            assert (projects / 'my-app').exists()
            closed.append(True)

    # Retain a reference so garbage collection cannot close Kiro for us.
    stream = active_kiro()
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', lambda *a, **k: stream)
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    for chunk in gen:
        if 'Writing app files.' in chunk:
            break
    else:
        pytest.fail('Kiro did not start')
    gen.close()

    assert closed == [True]
    assert state.get_project('my-app') is None
    assert not (projects / 'my-app').exists()
    assert killed == [fake_dev]


def test_cancellation_during_restart_stops_both_servers_but_keeps_the_saved_build(build_env, monkeypatch):
    """The restart runs after v0 is cut: a cancel there stops the original
    and the replacement dev server, but the saved source, v0 and catalog
    record stay, as a built project whose preview can be retried."""
    import project_catalog
    import snapshot_service

    projects, killed, fake_dev = build_env
    replacement_dev = FakeProc()

    def finished_kiro(*args, **kwargs):
        yield 'Finished writing the app.'

    def restart(project, *args, on_spawn=None, **_checks):
        project['dev_process'] = replacement_dev
        if on_spawn is not None:
            on_spawn(replacement_dev)
        yield 'data: {"status": "restarting"}\n\n'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', finished_kiro)
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', restart)
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    for chunk in gen:
        if '"status": "restarting"' in chunk:
            break
    else:
        pytest.fail('Dev server did not restart')
    gen.close()

    assert killed == [replacement_dev, fake_dev]
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['port'] is None and entry['dev_process'] is None
    assert (projects / 'my-app' / 'src' / 'App.tsx').is_file()
    assert [v['version'] for v in snapshot_service._iter_versions(projects / 'my-app')] == [0]
    assert project_catalog.instance_id('my-app') is not None


def test_cancel_does_not_remove_replacement_state_or_kill_its_process(build_env):
    projects, killed, fake_dev = build_env
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    for chunk in gen:
        if 'preview_ready' in chunk:
            break
    replacement: dict = {'status': 'built', 'dev_process': FakeProc()}
    state.set_project('my-app', replacement)
    gen.close()

    assert state.get_project('my-app') is replacement
    assert (projects / 'my-app').is_dir()
    assert killed == [fake_dev]
    assert not replacement['dev_process'].killed


@pytest.mark.parametrize('close_at_error', [True, False])
def test_failed_build_cleanup_when_error_is_last_consumed_event(build_env, monkeypatch, close_at_error):
    projects, killed, fake_dev = build_env

    def fail(*args, **kwargs):
        raise RuntimeError('Kiro failed before streaming')

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fail)
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    for chunk in gen:
        if '"error"' in chunk:
            assert kiro_integration.BUILD_FAILED_MESSAGE in chunk
            assert 'Kiro failed before streaming' not in chunk
            break
    else:
        pytest.fail('Expected a build error')
    if close_at_error:
        gen.close()
    else:
        assert list(gen) == []

    assert state.get_project('my-app') is None
    assert not (projects / 'my-app').exists()
    assert killed == [fake_dev]


def test_partial_template_copy_is_owned_and_cleaned_up(build_env, monkeypatch):
    projects, killed, _ = build_env

    def fail_copy(source, target, **kwargs):
        (target / 'partial.txt').write_text('partial copy')
        raise OSError('template copy failed')

    monkeypatch.setattr(kiro_integration.shutil, 'copytree', fail_copy)
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    assert 'Setting up project' in next(gen)
    assert kiro_integration.BUILD_FAILED_MESSAGE in next(gen)
    gen.close()

    assert not (projects / 'my-app').exists()
    assert state.get_project('my-app') is None
    assert not killed


@pytest.mark.parametrize('close_at_error', [True, False])
def test_missing_npm_cleans_up_owned_directory(build_env, monkeypatch, close_at_error):
    projects, killed, _ = build_env
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: None)
    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    for chunk in gen:
        if '"error"' in chunk:
            assert 'npm not found' in chunk
            break
    else:
        pytest.fail('Expected missing npm error')
    if close_at_error:
        gen.close()
    else:
        assert list(gen) == []

    assert not (projects / 'my-app').exists()
    assert state.get_project('my-app') is None
    assert not killed


def test_discovery_during_install_does_not_adopt_cancelled_build(build_env, monkeypatch):
    """Home's list_projects() running while a backgrounded build installs
    dependencies used to register the directory as a finished project; cancel
    then preserved it and blocked retrying the same name."""
    projects, killed, _ = build_env
    import project_service
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    state = AppState()
    discovered = []

    def install_with_discovery(cmd, *args, **kwargs):
        if cmd[-1] == 'install':
            discovered.extend(project_service.list_projects(state))
        return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', install_with_discovery)
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    for chunk in gen:
        if 'Starting implementation' in chunk:
            break
    else:
        pytest.fail('Build did not get past dependency installation')

    assert [p['id'] for p in discovered] == ['my-app']
    assert discovered[0]['status'] == 'building', 'discovery must see the build, not adopt it'
    gen.close()

    assert state.get_project('my-app') is None
    assert not (projects / 'my-app').exists()

    # Nothing left behind: the same name builds again.
    monkeypatch.setattr(subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout='', stderr=''))
    retry = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    assert any('preview_ready' in chunk for chunk in _until(retry, 'preview_ready'))
    retry.close()


def test_build_state_is_registered_before_dependency_install(build_env, monkeypatch):
    projects, _, _ = build_env
    state = AppState()
    seen = []

    def install(cmd, *args, **kwargs):
        seen.append(state.get_project('my-app'))
        return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', install)
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    list(_until(gen, 'preview_ready'))
    registered = state.get_project('my-app')
    gen.close()

    assert seen and seen[0] is registered, 'the reserved entry must be updated, not replaced'
    assert seen[0]['status'] == 'building'


def _until(gen, marker):
    for chunk in gen:
        yield chunk
        if marker in chunk:
            return
