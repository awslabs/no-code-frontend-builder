# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""First-generation engine choice is an owner preference, not project data."""

import json
from unittest.mock import Mock

import pytest

import app
import kiro_cli
import project_catalog
import project_files
import settings_service as settings
from state import AppState


@pytest.fixture
def client(tmp_path, monkeypatch, flask_app):
    monkeypatch.setattr(settings, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    monkeypatch.setattr(app, 'app_state', AppState())
    monkeypatch.setattr(kiro_cli, 'list_kiro_agents', lambda: {'agents': [{'name': 'builder'}]})
    monkeypatch.setattr(kiro_cli, 'list_kiro_models', lambda: {'models': [{'model_name': 'fixture-model'}]})
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', False)
    monkeypatch.setattr(app, 'API_TOKEN', 'test-launch-token')
    return flask_app.test_client()


def headers():
    return {app.API_AUTH_HEADER_NAME: 'test-launch-token'}


def test_app_defaults_and_cold_reads(client):
    path = settings.APP_SETTINGS_FILE
    assert client.get('/api/settings', headers=headers()).get_json()['settings']['generation_engine'] == 'v2'
    assert not path.exists()
    path.write_text('{"effort": "low", "schema_version": 1}', encoding='utf-8')
    assert settings.get_app_settings()['generation_engine'] == 'v2'
    assert json.loads(path.read_text(encoding='utf-8')) == {'effort': 'low', 'schema_version': 1}

    for engine in ('v3', 'v2'):
        saved = client.put('/api/settings', json={'generation_engine': engine}, headers=headers())
        assert saved.status_code == 200
        expected = saved.get_json()['settings']
        assert expected['generation_engine'] == engine and expected['effort'] == 'low'
        assert json.loads(path.read_text(encoding='utf-8')) == expected == settings.get_app_settings()
        partial = client.put('/api/settings', json={'theme_mode': 'light'}, headers=headers())
        assert partial.get_json()['settings']['generation_engine'] == engine

    # An external replacement proves that reads do not use an in-memory decision.
    path.write_text('{"generation_engine": "v3"}', encoding='utf-8')
    assert client.get('/api/settings', headers=headers()).get_json()['settings']['generation_engine'] == 'v3'


@pytest.mark.parametrize('value', ['auto', 'V3', '', None, True, 3, {}, []])
def test_unknown_engine_rejects_whole_update(client, value):
    settings.update_app_settings({'generation_engine': 'v3'})
    before = settings.APP_SETTINGS_FILE.read_bytes()
    response = client.put('/api/settings', headers=headers(), json={'generation_engine': value, 'effort': 'max'})
    assert response.status_code == 400
    assert 'generation_engine' in response.get_json()['error']
    assert settings.APP_SETTINGS_FILE.read_bytes() == before


@pytest.mark.parametrize('trust', ['files_and_shell', 'all_tools'])
def test_engine_switch_preserves_other_preferences(client, trust):
    original = settings.update_app_settings({'model': 'fixture-model', 'effort': 'high',
                                             'agent': 'builder', 'tool_trust': trust})
    for engine in ('v3', 'v2'):
        expected = {**original, 'generation_engine': engine}
        saved = client.put('/api/settings', headers=headers(), json={'generation_engine': engine})
        assert saved.status_code == 200 and saved.get_json()['settings'] == expected
        assert settings.get_app_settings() == expected == json.loads(settings.APP_SETTINGS_FILE.read_text(encoding='utf-8'))


def test_selections_remain_editable_and_validated_with_v3(client):
    original = settings.update_app_settings({'generation_engine': 'v3'})
    assert original['tool_trust'] == 'files_and_shell' and original['agent'] == ''
    selections = {'agent': 'builder', 'tool_trust': 'all_tools', 'model': 'fixture-model', 'effort': 'high'}
    saved = client.put('/api/settings', headers=headers(), json=selections)
    assert saved.status_code == 200 and saved.get_json()['settings'] == {**original, **selections}
    before = settings.APP_SETTINGS_FILE.read_bytes()
    for invalid in ({'agent': 'missing'}, {'tool_trust': 'bad'}):
        assert client.put('/api/settings', headers=headers(), json=invalid).status_code == 400
        assert settings.APP_SETTINGS_FILE.read_bytes() == before


@pytest.mark.parametrize('value', ['future', [], None])
def test_malformed_stored_engine_falls_back_without_rewriting(client, value):
    path = settings.APP_SETTINGS_FILE
    raw = json.dumps({'generation_engine': value, 'agent': 'builder', 'tool_trust': 'all_tools', 'theme_mode': 'light'})
    path.write_text(raw, encoding='utf-8')
    loaded = settings.get_app_settings()
    assert loaded['generation_engine'] == 'v2'
    assert loaded['theme_mode'] == 'light'
    assert loaded['agent'] == 'builder' and loaded['tool_trust'] == 'all_tools'
    assert path.read_text(encoding='utf-8') == raw


def test_malformed_stored_v2_preferences_do_not_change_engine_or_grant_trust(client):
    path = settings.APP_SETTINGS_FILE
    raw = '{"generation_engine": "v3", "agent": "missing", "tool_trust": "bad"}'
    path.write_text(raw, encoding='utf-8')
    loaded = settings.get_app_settings()
    assert loaded['generation_engine'] == 'v3'
    assert loaded['agent'] == '' and loaded['tool_trust'] == 'files_and_shell'
    assert path.read_text(encoding='utf-8') == raw


@pytest.mark.parametrize('malformed', [b'{', b'[]', b'\xff'])
def test_unreadable_app_preferences_cannot_enable_v3(client, malformed):
    settings.APP_SETTINGS_FILE.write_bytes(malformed)
    assert settings.get_app_settings() == settings.BUILTIN_DEFAULTS


def test_engine_neither_inherited_nor_chosen_by_project(client):
    defaults = settings.update_app_settings({'generation_engine': 'v3', 'effort': 'high'})
    path = project_files.PROJECTS_DIR / 'demo'
    path.mkdir(parents=True)
    project_catalog.create('demo', tool_trust='files_and_shell', dir_identity=project_catalog.directory_identity(path))
    record_path = project_catalog.CATALOG_DIR / 'demo.json'
    original_record = record_path.read_bytes()
    assert 'generation_engine' not in json.loads(original_record)
    assert 'generation_engine' not in settings.validate_project_settings({'generation_engine': 'v2'}, base=defaults)
    created = settings.create_project_settings(path, {'generation_engine': 'v2'})
    assert created['effort'] == 'high'
    assert 'generation_engine' not in created
    assert 'generation_engine' not in json.loads(settings.project_settings_path(path).read_text(encoding='utf-8'))

    # Now the owner uses V2. Neither the project file, cache, nor PUT can opt in.
    settings.update_app_settings({'generation_engine': 'v2'})
    path_json = settings.project_settings_path(path)
    path_json.write_text(json.dumps({**created, 'generation_engine': 'v3',
                                     'metadata': {'project_name': 'demo', 'generation_engine': 'v3'}}), encoding='utf-8')
    loaded = settings.load_project_settings(path)
    assert loaded is not None and 'generation_engine' not in loaded
    assert settings.load_project_metadata(path) == {'project_name': 'demo'}
    cached = {'id': 'demo', 'path': str(path), 'settings': {**created, 'generation_engine': 'v3'},
              'generation_engine': 'v3'}
    assert 'generation_engine' not in settings.effective_project_settings(cached)
    assert 'generation_engine' not in cached['settings'] and 'generation_engine' not in cached
    cold = client.get('/api/projects/demo/settings', headers=headers())
    assert cold.status_code == 200 and 'generation_engine' not in cold.get_json()['settings']
    response = client.put('/api/projects/demo/settings', headers=headers(), json={'generation_engine': 'v3', 'effort': 'low'})
    assert response.status_code == 200
    updated = response.get_json()['settings']
    assert updated['effort'] == 'low' and 'generation_engine' not in updated
    md = settings.update_project_metadata(path, {'generation_engine': 'v3', 'project_version': 1})
    assert md == {'project_name': 'demo', 'project_version': 1}
    assert json.loads(path_json.read_text(encoding='utf-8')) == {**updated, 'metadata': md}
    assert record_path.read_bytes() == original_record
    assert settings.get_app_settings()['generation_engine'] == 'v2'


def test_effective_settings_fallbacks_exclude_engine(client):
    settings.update_app_settings({'generation_engine': 'v3'})
    for entry in ({'id': 'missing', 'path': str(project_files.PROJECTS_DIR / 'missing'),
                   'settings': {**settings.PROJECT_DEFAULTS, 'generation_engine': 'v3'}},
                  {'id': 'legacy', 'component_lib': 'obsolete'}):
        assert 'generation_engine' not in settings.effective_project_settings(entry)
        assert 'generation_engine' not in entry['settings']


@pytest.mark.parametrize('capabilities', [{'version': None, 'v3': False}, {'version': '3.0.1', 'v3': True}])
def test_capabilities_requires_local_token_and_passes_probe_result_through(client, monkeypatch, capabilities):
    probe = Mock(return_value=capabilities)
    monkeypatch.setattr(kiro_cli, 'generation_engine_capabilities', probe)
    path = '/api/kiro/engine-capabilities'
    assert client.get(path).status_code == 401
    assert client.get(path, headers={app.API_AUTH_HEADER_NAME: 'incorrect'}).status_code == 401
    assert client.post(path, headers=headers()).status_code == 405
    probe.assert_not_called()
    response = client.get(path, headers=headers())
    assert response.status_code == 200
    assert response.get_json() == capabilities
    probe.assert_called_once_with()
