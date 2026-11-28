# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An imported project keeps its validated run config across a relaunch.

Regression: the config lived only in memory, so after a relaunch an imported
Create React App project was started as a Vite project (``npm run dev`` with
``--port``, a script CRA does not have) and its preview never came up. The
config now lives in the app's catalog, never in a linked source folder, and
is validated again where it is spawned.
"""

import json
import subprocess

import pytest

import process_manager
import project_catalog
import project_files
import project_service
import settings_service
from errors import InternalError
from process_manager import PreviewStartError
from state import AppState

CRA_PACKAGE = json.dumps({
    'name': 'cra-app',
    'dependencies': {'react': '18.2.0', 'react-dom': '18.2.0', 'react-scripts': '5.0.1'},
    'scripts': {'start': 'react-scripts start', 'build': 'react-scripts build'},
})


@pytest.fixture
def env(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    for module in (project_service, project_files, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    # Keep the start path free of side effects unrelated to the run config.
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda p: None)
    monkeypatch.setattr('snapshot_service.ensure_baseline_version', lambda p: None)
    return tmp_path


@pytest.fixture
def dispatch(monkeypatch):
    """Record which launcher path a start takes, and with what config."""
    calls = []

    def with_config(project_id, project_path, config, project, app_state):
        calls.append(('config', project_id, config))
        return {'port': 1, 'url': 'http://localhost:1', 'type': config.get('type')}

    def frontend(project_id, project_path, project, app_state):
        calls.append(('vite', project_id, None))
        return {'port': 1, 'url': 'http://localhost:1', 'type': 'vite'}

    monkeypatch.setattr(process_manager, 'start_with_config', with_config)
    monkeypatch.setattr(process_manager, 'start_frontend_project', frontend)
    return calls


def _cra_source(root):
    source = root / 'external' / 'cra-app'
    (source / 'src').mkdir(parents=True)
    (source / 'node_modules').mkdir()
    (source / 'package.json').write_text(CRA_PACKAGE, encoding='utf-8')
    (source / 'src' / 'App.js').write_text('export default () => null', encoding='utf-8')
    return source


def _snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob('*')) if p.is_file() and 'ncfb' not in p.parts}


def _import_cra(source, copy_mode):
    config = project_service.fallback_project_detection(source)
    assert config is not None and config['dev_command'] == 'npm start' and config['port_arg'] == 'env:PORT'
    result = project_service.import_project({'path': str(source), 'copy': copy_mode, 'config': config}, AppState())
    return result['project_id'], result['config']


@pytest.mark.parametrize('copy_mode', [True, False])
def test_cold_reopen_after_discovery_keeps_the_cra_config(env, dispatch, copy_mode):
    source = _cra_source(env)
    before = _snapshot(source)
    project_id, stored = _import_cra(source, copy_mode)

    fresh = AppState()  # relaunch
    listed = {p['id']: p for p in project_service.list_projects(fresh)}
    assert listed[project_id]['config'] == stored
    process_manager.start_project_dev_server_v2(project_id, fresh)

    assert dispatch == [('config', project_id, stored)]
    # Nothing about the run config was written into the source folder.
    assert _snapshot(source) == before
    for path in source.rglob('*'):
        if path.is_file():
            assert b'run_config' not in path.read_bytes(), path


@pytest.mark.parametrize('copy_mode', [True, False])
def test_direct_start_after_relaunch_keeps_the_cra_config(env, dispatch, copy_mode):
    source = _cra_source(env)
    project_id, stored = _import_cra(source, copy_mode)

    process_manager.start_project_dev_server_v2(project_id, AppState())

    assert dispatch == [('config', project_id, stored)]


def test_an_entry_registered_elsewhere_gets_the_config_at_start(env, dispatch):
    """The chat and settings routes register a bare entry; start restores it."""
    source = _cra_source(env)
    project_id, stored = _import_cra(source, True)
    state = AppState()
    settings_service.get_project_settings(project_id, state)
    project = state.get_project(project_id)
    assert project is not None and 'config' not in project

    process_manager.start_project_dev_server_v2(project_id, state)

    assert dispatch == [('config', project_id, stored)]


def test_rename_and_duplicate_keep_the_config(env, dispatch):
    source = _cra_source(env)
    project_id, stored = _import_cra(source, True)
    state = AppState()
    renamed = project_service.rename_project(project_id, 'Shop Front', state)['project_id']
    copy_id = project_service.duplicate_project(renamed, state)['project_id']

    fresh = AppState()
    process_manager.start_project_dev_server_v2(renamed, fresh)
    process_manager.start_project_dev_server_v2(copy_id, fresh)

    assert dispatch == [('config', renamed, stored), ('config', copy_id, stored)]


def test_a_root_vite_project_still_starts_as_vite(env, dispatch):
    root = project_files.PROJECTS_DIR / 'built-app'
    (root / 'src').mkdir(parents=True)
    (root / 'package.json').write_text('{"devDependencies": {"vite": "7"}}', encoding='utf-8')
    # A build's record carries trust only.
    project_catalog.create('built-app', tool_trust='files_and_shell')

    project_service.list_projects(AppState())
    process_manager.start_project_dev_server_v2('built-app', AppState())

    assert dispatch == [('vite', 'built-app', None)]


class _Spy:
    """Fake npm and dev server. ``exit_code`` is what the launched child's
    poll() reports (None: still running), ``ready`` whether its port accepts
    connections, ``install_exit`` the install's exit status. Kills are
    recorded, never sent: the fake child has no real process behind it."""

    def __init__(self):
        self.popen_calls: list = []
        self.run_calls: list = []
        self.killed: list = []
        self.exit_code = None
        self.ready = True
        self.install_exit = 0

    def popen(self, argv, **kwargs):
        self.popen_calls.append((argv, kwargs))
        spy = self

        class P:
            pid = None  # never a real process id

            def poll(self):
                return spy.exit_code
        return P()

    def run(self, argv, **kwargs):
        self.run_calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, self.install_exit, '', 'npm ERR! network\n')


@pytest.fixture
def spy(monkeypatch):
    s = _Spy()
    monkeypatch.setattr(process_manager.subprocess, 'Popen', s.popen)
    monkeypatch.setattr(process_manager.subprocess, 'run', s.run)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/bin/npm')
    monkeypatch.setattr(process_manager.shutil, 'which', lambda name: f'/fake/bin/{name}')
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: s.ready)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')  # fake children
    monkeypatch.setattr(process_manager, 'kill_process_tree', s.killed.append)
    return s


@pytest.mark.parametrize('copy_mode', [True, False])
def test_the_restored_config_launches_npm_start_with_port(env, spy, copy_mode):
    source = _cra_source(env)
    project_id, _stored = _import_cra(source, copy_mode)

    result = process_manager.start_project_dev_server_v2(project_id, AppState())

    (argv, kwargs), = spy.popen_calls
    assert argv == ['/fake/bin/npm', 'start']
    assert kwargs['env']['PORT'] == str(result['port'])
    # Only the config's own install step, and only where node_modules is
    # missing (a copy does not bring the source's dependencies).
    assert [argv for argv, _kw in spy.run_calls] == ([['/fake/bin/npm', 'install']] if copy_mode else [])
    # Advertised only after the launcher's readiness check passed.
    assert result['url'] == f"http://localhost:{result['port']}" and spy.killed == []


def test_a_restored_config_whose_preview_dies_is_a_typed_error(env, spy):
    """The restored config goes through the launcher's readiness check: a
    dev server that exits is reported, cleaned up, and never registered."""
    source = _cra_source(env)
    project_id, _stored = _import_cra(source, False)
    spy.exit_code = 1
    state = AppState()

    with pytest.raises(PreviewStartError) as caught:
        process_manager.start_project_dev_server_v2(project_id, state)

    assert caught.value.kind == 'PreviewExited'
    (argv, _kwargs), = spy.popen_calls
    assert argv == ['/fake/bin/npm', 'start']
    assert len(spy.killed) == 1
    project = state.get_project(project_id)
    assert project is not None
    assert not project.get('port') and not project.get('dev_process')


def test_a_restored_config_whose_install_fails_never_launches(env, spy):
    source = _cra_source(env)
    project_id, _stored = _import_cra(source, True)  # a copy has no node_modules
    spy.install_exit = 1
    state = AppState()

    with pytest.raises(PreviewStartError) as caught:
        process_manager.start_project_dev_server_v2(project_id, state)

    assert caught.value.kind == 'InstallFailed'
    assert [argv for argv, _kw in spy.run_calls] == [['/fake/bin/npm', 'install']]
    assert spy.popen_calls == []
    project = state.get_project(project_id)
    assert project is not None and not project.get('port')


def test_an_invalid_persisted_config_is_refused_at_the_spawn_site(env, spy):
    root = project_files.PROJECTS_DIR / 'tampered'
    (root / 'node_modules').mkdir(parents=True)
    (root / 'package.json').write_text(CRA_PACKAGE, encoding='utf-8')
    project_catalog.create('tampered', tool_trust='files_and_shell', run_config={
        'type': 'cra', 'dev_command': '/bin/sh -c id', 'dev_cwd': '.',
        'install_commands': [{'cmd': 'curl evil', 'cwd': '/'}],
    })

    with pytest.raises(InternalError, match='Stored project config is invalid'):
        process_manager.start_project_dev_server_v2('tampered', AppState())

    assert spy.popen_calls == [] and spy.run_calls == []
