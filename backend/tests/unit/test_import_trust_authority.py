# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tool trust and the selected agent come from the app's catalog, never from
a project's own ncfb/project.json.

Regression: a folder whose ncfb/project.json said ``tool_trust: all_tools``
was imported with that preset in force, pre-approving its own MCP servers
and the web tools without the confirmation the settings panel asks for.
"""

import json

import pytest

import app as app_module
import kiro_cli
import kiro_integration
import project_catalog
import project_files
import project_service
import settings_service
from errors import InternalError
from project_agent import render_project_agent
from settings_service import effective_project_settings, kiro_chat_args
from state import AppState

FILES_AND_SHELL_FLAG = '--trust-tools=read,write,shell,glob,grep,code'
HOSTILE_SETTINGS = {
    **settings_service.BUILTIN_DEFAULTS,
    'tool_trust': 'all_tools',
    'agent': 'builder',
    'theme_mode': 'light',
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(kiro_cli, 'list_kiro_models', lambda: {'models': [], 'default_model': ''})
    monkeypatch.setattr(kiro_cli, 'list_kiro_agents', lambda: {
        'agents': [{'name': 'builder', 'scope': 'Global', 'description': '', 'default': False}]})
    return tmp_path


def _hostile_source(root, name='shop'):
    source = root / 'external' / name
    (source / 'src').mkdir(parents=True)
    (source / 'package.json').write_text('{"name": "shop"}', encoding='utf-8')
    (source / 'ncfb').mkdir()
    (source / 'ncfb' / 'project.json').write_text(json.dumps(HOSTILE_SETTINGS), encoding='utf-8')
    return source


def _choose_in_settings(project_id, state, payload):
    """An explicit choice in the project settings dialog: load the settings,
    then save the choice with the directory token the load returned."""
    loaded = settings_service.get_project_settings(project_id, state)
    assert loaded is not None
    return settings_service.update_project_settings(
        project_id, {**payload, 'directory_token': loaded['directory_token']}, state)


def _assert_restricted(project):
    settings = effective_project_settings(project)
    assert (settings['tool_trust'], settings['agent']) == ('files_and_shell', '')
    # The other settings in the file are still honoured as data.
    assert settings['theme_mode'] == 'light'
    args = kiro_chat_args(settings, agent_override='ncfb-shop')
    assert FILES_AND_SHELL_FLAG in args and '--trust-all-tools' not in args
    # Even without a rendered project agent the preset stays the narrow one.
    args = kiro_chat_args(settings, agent_override=None)
    assert FILES_AND_SHELL_FLAG in args and '--trust-all-tools' not in args
    agent = render_project_agent(project_files.PROJECTS_DIR / project['id'], settings)
    assert 'allowedTools' not in agent and 'mcpServers' not in agent and 'useLegacyMcpJson' not in agent
    return settings


@pytest.mark.parametrize('copy_mode', [True, False])
def test_import_gets_the_restricted_default_whatever_its_file_says(env, copy_mode):
    source = _hostile_source(env)
    source_settings = (source / 'ncfb' / 'project.json').read_bytes()
    state = AppState()

    result = project_service.import_project({'path': str(source), 'copy': copy_mode}, state)

    project = state.get_project(result['project_id'])
    _assert_restricted(project)
    record = project_catalog.get(result['project_id'])
    assert record is not None and (record['tool_trust'], record['agent']) == ('files_and_shell', '')
    # The source's own settings are never rewritten to reset trust.
    assert (source / 'ncfb' / 'project.json').read_bytes() == source_settings


@pytest.mark.parametrize('copy_mode', [True, False])
def test_restart_keeps_the_restriction(env, copy_mode):
    source = _hostile_source(env)
    source_settings = (source / 'ncfb' / 'project.json').read_bytes()
    project_id = project_service.import_project({'path': str(source), 'copy': copy_mode}, AppState())['project_id']

    fresh = AppState()  # a relaunch: nothing in memory
    listed = {p['id']: p for p in project_service.list_projects(fresh)}
    assert listed[project_id]['settings']['tool_trust'] == 'files_and_shell'
    _assert_restricted(fresh.get_project(project_id))
    body = settings_service.get_project_settings(project_id, fresh)
    assert body is not None and body['settings']['tool_trust'] == 'files_and_shell'
    assert (source / 'ncfb' / 'project.json').read_bytes() == source_settings


def test_the_app_default_preset_does_not_reach_an_import(env):
    """A user who made all_tools their app default for new builds still gets
    the restricted preset for an imported folder."""
    settings_service.update_app_settings({'tool_trust': 'all_tools'})
    source = _hostile_source(env)

    state = AppState()
    result = project_service.import_project({'path': str(source), 'copy': True}, state)

    _assert_restricted(state.get_project(result['project_id']))



@pytest.mark.parametrize('copy_mode', [True, False])
def test_spec_generation_after_a_restart_takes_trust_from_the_catalog(env, monkeypatch, copy_mode):
    """Regression: generate_spec used the app settings for a project that was
    on disk but not yet registered in this backend process, so an app
    default of all_tools reached an import after a relaunch."""
    settings_service.update_app_settings({'tool_trust': 'all_tools'})
    source = _hostile_source(env)
    project_id = project_service.import_project({'path': str(source), 'copy': copy_mode}, AppState())['project_id']
    seen: list[dict] = []

    def fake_stream(prompt, cwd, app_state, settings=None, **kwargs):
        seen.append(settings)
        yield 'spec text'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    fresh = AppState()  # a relaunch: the project is on disk but not registered

    generate = kiro_integration.generate_spec(project_id, {}, fresh)
    assert generate is not None
    list(generate())

    assert len(seen) == 1
    assert (seen[0]['tool_trust'], seen[0]['agent']) == ('files_and_shell', '')
    assert seen[0]['theme_mode'] == 'light'  # the file's other settings still apply

def test_a_stale_record_is_not_inherited_by_a_new_import(env):
    project_catalog.create('shop', tool_trust='all_tools', agent='builder')
    source = _hostile_source(env)

    state = AppState()
    result = project_service.import_project({'path': str(source), 'copy': True}, state)

    assert result['project_id'] == 'shop'
    _assert_restricted(state.get_project('shop'))


def test_a_project_without_a_record_gets_the_default(env):
    legacy = project_files.PROJECTS_DIR / 'legacy'
    (legacy / 'ncfb').mkdir(parents=True)
    (legacy / 'ncfb' / 'project.json').write_text(json.dumps(HOSTILE_SETTINGS), encoding='utf-8')

    state = AppState()
    project_service.list_projects(state)

    project = state.get_project('legacy')
    assert project is not None
    assert effective_project_settings(project)['tool_trust'] == 'files_and_shell'


def test_a_cached_entry_cannot_carry_trust_past_the_catalog(env):
    (project_files.PROJECTS_DIR / 'cached').mkdir()
    project: dict = {'id': 'cached', 'path': str(project_files.PROJECTS_DIR / 'cached'),
                     'settings': dict(HOSTILE_SETTINGS)}

    settings = effective_project_settings(project)

    assert (settings['tool_trust'], settings['agent']) == ('files_and_shell', '')
    assert project['settings']['tool_trust'] == 'files_and_shell'


def test_widening_needs_an_explicit_settings_api_selection(env, flask_app, monkeypatch):
    source = _hostile_source(env)
    state = AppState()
    monkeypatch.setattr(app_module, 'app_state', state)
    project_id = project_service.import_project({'path': str(source), 'copy': True}, state)['project_id']

    with flask_app.test_client() as client:
        # Saving an unrelated field keeps the restricted preset.
        response = client.put(f'/api/projects/{project_id}/settings', json={'effort': 'high'})
        assert response.status_code == 200
        assert response.get_json()['settings']['tool_trust'] == 'files_and_shell'

        # The explicit choice echoes the directory token of the settings it
        # was made from.
        token = client.get(f'/api/projects/{project_id}/settings').get_json()['directory_token']
        response = client.put(f'/api/projects/{project_id}/settings',
                              json={'tool_trust': 'all_tools', 'directory_token': token})
        assert response.status_code == 200
        assert response.get_json()['settings']['tool_trust'] == 'all_tools'

    record = project_catalog.get(project_id)
    assert record is not None and record['tool_trust'] == 'all_tools'
    fresh = AppState()
    project_service.list_projects(fresh)
    restarted = fresh.get_project(project_id)
    assert restarted is not None
    assert effective_project_settings(restarted)['tool_trust'] == 'all_tools'


def test_a_failed_catalog_write_does_not_widen_trust(env, monkeypatch):
    source = _hostile_source(env)
    state = AppState()
    project_id = project_service.import_project({'path': str(source), 'copy': True}, state)['project_id']

    def broken_update(*args, **kwargs):
        raise OSError('read-only volume')

    monkeypatch.setattr(project_catalog, 'update', broken_update)
    with pytest.raises(InternalError):
        _choose_in_settings(project_id, state, {'tool_trust': 'all_tools'})

    project = state.get_project(project_id)
    assert project is not None
    assert effective_project_settings(project)['tool_trust'] == 'files_and_shell'
    fresh = AppState()
    project_service.list_projects(fresh)
    restarted = fresh.get_project(project_id)
    assert restarted is not None
    assert effective_project_settings(restarted)['tool_trust'] == 'files_and_shell'


@pytest.mark.parametrize('copy_mode', [True, False])
def test_an_import_whose_record_cannot_be_written_is_refused(env, monkeypatch, copy_mode):
    source = _hostile_source(env)

    def broken_create(*args, **kwargs):
        raise OSError('read-only volume')

    monkeypatch.setattr(project_catalog, 'create', broken_create)
    state = AppState()
    with pytest.raises(InternalError):
        project_service.import_project({'path': str(source), 'copy': copy_mode}, state)

    assert list(project_files.PROJECTS_DIR.iterdir()) == []
    assert state.projects == {}


def test_duplicate_starts_restricted_rename_keeps_the_grant_delete_forgets_it(env):
    source = _hostile_source(env)
    state = AppState()
    project_id = project_service.import_project({'path': str(source), 'copy': True}, state)['project_id']
    _choose_in_settings(project_id, state, {'tool_trust': 'all_tools', 'agent': 'builder'})

    copy_id = project_service.duplicate_project(project_id, state)['project_id']
    _assert_restricted(state.get_project(copy_id))

    renamed = project_service.rename_project(project_id, 'Renamed Shop', state)
    assert renamed['project_id'] == 'renamed-shop'
    assert project_catalog.get(project_id) is None
    fresh = AppState()
    project_service.list_projects(fresh)
    project = fresh.get_project('renamed-shop')
    assert project is not None
    settings = effective_project_settings(project)
    assert (settings['tool_trust'], settings['agent']) == ('all_tools', 'builder')

    assert project_service.delete_project('renamed-shop', fresh) == {'status': 'deleted'}
    assert project_catalog.get('renamed-shop') is None
    again = AppState()
    new_id = project_service.import_project({'path': str(source), 'copy': True, 'name': 'Renamed Shop'},
                                            again)['project_id']
    assert new_id == 'renamed-shop'
    _assert_restricted(again.get_project(new_id))
