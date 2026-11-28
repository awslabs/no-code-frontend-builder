# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for app-level defaults and per-project settings.

Covers validation (including argument-injection guards), persistence, the
translation of settings into kiro-cli arguments, hydration of legacy
projects, and the HTTP routes.
"""

import io
import json

import pytest

import settings_service
import project_files
from settings_service import (
    BUILTIN_DEFAULTS,
    SettingsValidationError,
    kiro_chat_args,
    validate_settings,
)


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    """Point app-level and project storage at a temp dir; make kiro-cli
    listings deterministic so validation does not shell out."""
    import kiro_cli

    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    monkeypatch.setattr(kiro_cli, 'list_kiro_models', lambda: {
        'models': [{'model_name': 'model-a'}, {'model_name': 'model-b'}], 'default_model': 'model-a'})
    monkeypatch.setattr(kiro_cli, 'list_kiro_agents', lambda: {
        'agents': [{'name': 'builder', 'scope': 'Global', 'description': '', 'default': True}]})
    (tmp_path / 'projects').mkdir()
    return tmp_path


# =============================================================================
# Validation
# =============================================================================

class TestValidation:
    def test_defaults_are_complete_and_pass_validation(self, isolated_settings):
        assert validate_settings({}) == BUILTIN_DEFAULTS

    def test_unknown_keys_are_dropped(self, isolated_settings):
        result = validate_settings({'not_a_setting': 1, 'effort': 'high'})
        assert 'not_a_setting' not in result
        assert result['effort'] == 'high'

    @pytest.mark.parametrize('effort', ['low', 'medium', 'high', 'xhigh', 'max', ''])
    def test_valid_effort_levels(self, isolated_settings, effort):
        assert validate_settings({'effort': effort})['effort'] == effort

    def test_invalid_effort_rejected(self, isolated_settings):
        with pytest.raises(SettingsValidationError):
            validate_settings({'effort': 'ultra'})

    def test_known_model_accepted_unknown_rejected(self, isolated_settings):
        assert validate_settings({'model': 'model-b'})['model'] == 'model-b'
        with pytest.raises(SettingsValidationError):
            validate_settings({'model': 'model-z'})

    def test_model_or_agent_cannot_start_with_a_dash(self, isolated_settings, monkeypatch):
        """A value beginning with '-' could be parsed by kiro-cli as a flag."""
        import kiro_cli
        monkeypatch.setattr(kiro_cli, 'list_kiro_models', lambda: {'models': [], 'default_model': ''})
        monkeypatch.setattr(kiro_cli, 'list_kiro_agents', lambda: {'agents': []})
        with pytest.raises(SettingsValidationError):
            validate_settings({'model': '--trust-all-tools'})
        with pytest.raises(SettingsValidationError):
            validate_settings({'agent': '-x'})
        with pytest.raises(SettingsValidationError):
            validate_settings({'agent': 'name with space'})

    def test_known_agent_accepted_unknown_rejected(self, isolated_settings):
        assert validate_settings({'agent': 'builder'})['agent'] == 'builder'
        with pytest.raises(SettingsValidationError):
            validate_settings({'agent': 'ghost'})

    def test_agent_accepted_when_listing_unavailable(self, isolated_settings, monkeypatch):
        import kiro_cli
        monkeypatch.setattr(kiro_cli, 'list_kiro_agents', lambda: {'agents': []})
        assert validate_settings({'agent': 'offline-agent'})['agent'] == 'offline-agent'

    def test_tool_trust_only_accepts_presets(self, isolated_settings):
        assert validate_settings({'tool_trust': 'files_and_shell'})['tool_trust'] == 'files_and_shell'
        assert validate_settings({'tool_trust': 'all_tools'})['tool_trust'] == 'all_tools'
        with pytest.raises(SettingsValidationError):
            validate_settings({'tool_trust': 'read,write'})
        # 'all' was the historical default id; it is removed, so it no longer
        # validates (a stored one is coerced to the default, tested below).
        with pytest.raises(SettingsValidationError):
            validate_settings({'tool_trust': 'all'})

    def test_reflection_bounds(self, isolated_settings):
        ok = validate_settings({'reflection': {'enabled': False, 'max_iterations': 0}})
        assert ok['reflection'] == {'enabled': False, 'max_iterations': 0}
        with pytest.raises(SettingsValidationError):
            validate_settings({'reflection': {'max_iterations': 99}})
        with pytest.raises(SettingsValidationError):
            validate_settings({'reflection': {'enabled': 'yes'}})
        with pytest.raises(SettingsValidationError):
            validate_settings({'reflection': {'max_iterations': True}})

    def test_brand_colors_hex_only_and_nullable(self, isolated_settings):
        assert validate_settings({'brand_colors': {'primary': '#ABCDEF'}})['brand_colors']['primary'] == '#abcdef'
        assert validate_settings({'brand_colors': None})['brand_colors'] is None
        with pytest.raises(SettingsValidationError):
            validate_settings({'brand_colors': {'primary': 'red'}})
        with pytest.raises(SettingsValidationError):
            validate_settings({'brand_colors': {'primary': '#fff'}})

    def test_partial_payload_keeps_base_values(self, isolated_settings):
        base = validate_settings({'effort': 'max', 'component_lib': 'mui'})
        result = validate_settings({'theme_mode': 'light'}, base=base)
        assert result['effort'] == 'max'
        assert result['component_lib'] == 'mui'
        assert result['theme_mode'] == 'light'

    # builder_theme is the builder window's own appearance — decoupled from the
    # project's theme_mode, which describes the generated app.
    def test_builder_theme_defaults_to_system(self, isolated_settings):
        assert validate_settings({})['builder_theme'] == 'system'
        assert settings_service.get_app_settings()['builder_theme'] == 'system'

    @pytest.mark.parametrize('value', ['dark', 'light', 'system'])
    def test_builder_theme_accepts_three_values(self, isolated_settings, value):
        assert validate_settings({'builder_theme': value})['builder_theme'] == value

    @pytest.mark.parametrize('value', ['auto', 'DARK', '', 1, True, None])
    def test_builder_theme_rejects_other_values(self, isolated_settings, value):
        if value is None:
            # None means "not provided": falls back to the default, like every choice field.
            assert validate_settings({'builder_theme': None})['builder_theme'] == 'system'
            return
        with pytest.raises(SettingsValidationError):
            validate_settings({'builder_theme': value})

    def test_builder_theme_round_trips_through_app_settings(self, isolated_settings):
        settings_service.update_app_settings({'builder_theme': 'light'})
        assert settings_service.get_app_settings()['builder_theme'] == 'light'
        # Unrelated: the project's generated-app theme is untouched.
        assert settings_service.get_app_settings()['theme_mode'] == 'dark'
        assert 'system' in settings_service.settings_options()['builder_themes']


def test_tool_trust_copy_does_not_promise_that_file_tools_stay_in_the_project():
    presets = {p['id']: p for p in settings_service.settings_options()['tool_trust_presets']}
    assert list(presets) == ['files_and_shell', 'all_tools']
    for preset in presets.values():
        assert 'stay inside this project' not in preset['description']
        assert 'sandbox' not in preset['description'].lower()
    assert presets['all_tools']['description'].endswith(
        "Kiro's agent settings scope its file tools to this project, but on "
        'Kiro CLI 3.x they may not stay inside it.')


def test_the_web_app_fallback_copy_matches_the_backend():
    """The renderer shows its own copy of the presets until the backend answers."""
    import pathlib
    fallback = pathlib.Path(__file__).resolve().parents[3] / 'web-app' / 'src' / 'lib' / 'settings.ts'
    if not fallback.exists():
        pytest.skip('web-app sources are not present')
    text = fallback.read_text(encoding='utf-8')
    for preset in settings_service.settings_options()['tool_trust_presets']:
        assert preset['description'] in text, preset['id']


# =============================================================================
# kiro-cli argument construction
# =============================================================================

class TestKiroArgs:
    def test_defaults_match_historical_invocation(self):
        assert kiro_chat_args(BUILTIN_DEFAULTS) == [
            'chat', '--no-interactive', '--trust-tools=read,write,shell,glob,grep,code']
        assert kiro_chat_args(None, resume_id='f83ccb29-790e-4213-a796-9e19e394b795') == [
            'chat', '--resume-id', 'f83ccb29-790e-4213-a796-9e19e394b795', '--no-interactive', '--trust-tools=read,write,shell,glob,grep,code']

    def test_bare_resume_is_never_emitted_and_bad_ids_are_refused(self):
        # --resume continues the newest conversation in the directory, which
        # a design review or the architecture doc may have started.
        assert '--resume' not in kiro_chat_args(None, resume_id='f83ccb29-790e-4213-a796-9e19e394b795')
        for bad in ('--trust-all-tools', '-x', 'abc def', 'zz-not-hex', '../x', 'f83ccb29;rm'):
            with pytest.raises(ValueError):
                kiro_chat_args(None, resume_id=bad)

    def test_all_settings_become_flags(self):
        args = kiro_chat_args({**BUILTIN_DEFAULTS, 'model': 'model-a', 'effort': 'high',
                               'agent': 'builder', 'tool_trust': 'files_and_shell'})
        # The model is not a flag (kiro-cli ignores --model non-interactively); it
        # rides in the generated project agent, whose name replaces the user's.
        assert args == ['chat', '--effort', 'high', '--agent', 'builder',
                        '--no-interactive', '--trust-tools=read,write,shell,glob,grep,code']
        # With a project agent the file-tool boundary is the agent's own
        # toolsSettings; the default preset still passes --trust-tools (which
        # does not override the paths), and --trust-all-tools is never added.
        assert kiro_chat_args({**BUILTIN_DEFAULTS, 'agent': 'builder'}, agent_override='ncfb-proj') == [
            'chat', '--agent', 'ncfb-proj', '--no-interactive',
            '--trust-tools=read,write,shell,glob,grep,code']

    def test_restricted_preset_excludes_network_and_aws_tools(self):
        args = kiro_chat_args({**BUILTIN_DEFAULTS, 'tool_trust': 'files_and_shell'})
        trust = [a for a in args if a.startswith('--trust-tools=')][0]
        for denied in ('aws', 'web_fetch', 'subagent', '@'):
            assert denied not in trust
        assert '--trust-all-tools' not in args

    def test_run_kiro_stream_uses_settings(self, monkeypatch, tmp_path):
        import kiro_integration
        captured: dict = {}

        class FakeProc:
            stdout = io.StringIO('')
            returncode = 0
            def wait(self):
                return 0
            def poll(self):
                return 0

        def fake_popen(cmd, **kwargs):
            captured['cmd'] = cmd
            captured['shell'] = kwargs.get('shell')
            return FakeProc()

        import kiro_cli
        monkeypatch.setattr(kiro_cli.subprocess, 'Popen', fake_popen)
        monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
        monkeypatch.setattr(kiro_cli, 'USE_WSL', False)

        settings = {**BUILTIN_DEFAULTS, 'model': 'model-a', 'effort': 'low', 'tool_trust': 'files_and_shell'}
        list(kiro_integration.run_kiro_stream('hello', str(tmp_path), None, resume_id='f83ccb29-790e-4213-a796-9e19e394b795', settings=settings))

        assert captured['shell'] is False
        agent = 'ncfb-' + tmp_path.name.lower()
        assert captured['cmd'] == ['/bin/kiro-cli', 'chat', '--resume-id', 'f83ccb29-790e-4213-a796-9e19e394b795', '--effort', 'low', '--agent', agent,
                                   '--no-interactive', '--trust-tools=read,write,shell,glob,grep,code']
        assert (tmp_path / '.kiro' / 'agents' / f'{agent}.json').exists()

    def test_run_kiro_stream_legacy_model_kwarg_still_works(self, monkeypatch, tmp_path):
        import kiro_integration
        captured: dict = {}

        class FakeProc:
            stdout = io.StringIO('')
            returncode = 0
            def wait(self):
                return 0
            def poll(self):
                return 0

        import kiro_cli
        monkeypatch.setattr(kiro_cli.subprocess, 'Popen',
                            lambda cmd, **kw: captured.setdefault('cmd', cmd) and FakeProc())
        monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
        monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
        list(kiro_integration.run_kiro_stream('hello', str(tmp_path), None, model='model-b'))
        agent = 'ncfb-' + tmp_path.name.lower()
        assert captured['cmd'] == ['/bin/kiro-cli', 'chat', '--agent', agent, '--no-interactive',
                                   '--trust-tools=read,write,shell,glob,grep,code']
        assert json.loads((tmp_path / '.kiro' / 'agents' / f'{agent}.json').read_text())['model'] == 'model-b'


# =============================================================================
# Persistence and hydration
# =============================================================================

class TestPersistence:
    def test_app_settings_roundtrip(self, isolated_settings):
        assert settings_service.get_app_settings() == BUILTIN_DEFAULTS
        saved = settings_service.update_app_settings({'effort': 'high', 'model': 'model-a'})
        assert saved['effort'] == 'high'
        assert settings_service.get_app_settings() == saved
        assert json.loads(settings_service.APP_SETTINGS_FILE.read_text())['model'] == 'model-a'

    def test_corrupt_stored_value_falls_back_to_default(self, isolated_settings):
        settings_service.APP_SETTINGS_FILE.write_text(json.dumps({'effort': 'bogus', 'theme_mode': 'light'}))
        loaded = settings_service.get_app_settings()
        assert loaded['effort'] == ''
        assert loaded['theme_mode'] == 'light'

    def test_stored_legacy_all_tool_trust_coerces_to_default(self, isolated_settings):
        # Projects and app settings saved under the old 'all' default must load
        # as the new default, not fail — and must not silently keep MCP trust.
        settings_service.APP_SETTINGS_FILE.write_text(json.dumps({'tool_trust': 'all'}))
        assert settings_service.get_app_settings()['tool_trust'] == 'files_and_shell'

    def test_new_project_snapshots_defaults_plus_overrides(self, isolated_settings):
        settings_service.update_app_settings({'effort': 'xhigh', 'tool_trust': 'files_and_shell'})
        project = isolated_settings / 'projects' / 'demo'
        project.mkdir()
        created = settings_service.create_project_settings(project, {'component_lib': 'shadcn'})
        assert created['effort'] == 'xhigh'
        assert created['tool_trust'] == 'files_and_shell'
        assert created['component_lib'] == 'shadcn'
        assert settings_service.project_settings_path(project).is_file()

        # Changing app defaults afterwards does not alter the project.
        settings_service.update_app_settings({'effort': 'low'})
        assert settings_service.load_project_settings(project)['effort'] == 'xhigh'

    def test_legacy_project_infers_library_and_migrates_once(self, isolated_settings):
        project = isolated_settings / 'projects' / 'old'
        project.mkdir()
        (project / 'package.json').write_text(json.dumps({'dependencies': {'@mui/material': '5'}}))
        entry = {'id': 'old', 'path': str(project)}

        effective = settings_service.effective_project_settings(entry)
        assert effective['component_lib'] == 'mui'
        assert effective['brand_colors'] is None  # unknown palette, not a fabricated one
        assert entry['component_lib'] == 'mui'
        assert settings_service.project_settings_path(project).is_file()

        # Second call is served from the entry cache and the file
        entry2 = {'id': 'old', 'path': str(project)}
        assert settings_service.effective_project_settings(entry2)['component_lib'] == 'mui'

    def test_chat_context_prefix_uses_persisted_settings(self, isolated_settings):
        from kiro_integration import _get_chat_context_prefix
        project = isolated_settings / 'projects' / 'p'
        project.mkdir()
        settings_service.create_project_settings(project, {
            'component_lib': 'chakra', 'theme_mode': 'light',
            'brand_colors': {'primary': '#112233', 'secondary': '#445566', 'accent': '#778899'}})
        prefix = _get_chat_context_prefix({'id': 'p', 'path': str(project)})
        assert 'chakra' in prefix
        assert 'light' in prefix
        assert '#112233' in prefix


# =============================================================================
# Routes
# =============================================================================

@pytest.fixture
def client(isolated_settings, monkeypatch, flask_app):
    import app as app_module
    import state
    monkeypatch.setattr(app_module, 'API_TOKEN', '')
    monkeypatch.setattr(state.app_state, 'projects', {})
    return flask_app.test_client()


class TestRoutes:
    def test_get_settings_returns_settings_and_options(self, client):
        res = client.get('/api/settings')
        assert res.status_code == 200
        body = res.get_json()
        assert body['settings'] == BUILTIN_DEFAULTS
        assert 'high' in body['options']['effort_levels']
        assert {p['id'] for p in body['options']['tool_trust_presets']} == {'files_and_shell', 'all_tools'}

    def test_put_settings_validates(self, client):
        assert client.put('/api/settings', json={'effort': 'nope'}).status_code == 400
        res = client.put('/api/settings', json={'effort': 'medium', 'agent': 'builder'})
        assert res.status_code == 200
        assert res.get_json()['settings']['agent'] == 'builder'
        assert client.get('/api/settings').get_json()['settings']['effort'] == 'medium'

    def test_agents_route(self, client):
        res = client.get('/api/kiro/agents')
        assert res.status_code == 200
        assert res.get_json()['agents'][0]['name'] == 'builder'

    def test_project_settings_roundtrip_and_404(self, client, isolated_settings):
        assert client.get('/api/projects/missing/settings').status_code == 404
        assert client.put('/api/projects/missing/settings', json={}).status_code == 404

        project = isolated_settings / 'projects' / 'demo'
        project.mkdir()
        (project / 'package.json').write_text('{}')

        res = client.get('/api/projects/demo/settings')
        assert res.status_code == 200
        assert res.get_json()['settings']['component_lib'] == 'cloudscape'

        res = client.put('/api/projects/demo/settings', json={'model': 'model-b', 'effort': 'max'})
        assert res.status_code == 200
        assert res.get_json()['settings']['model'] == 'model-b'
        stored = json.loads(settings_service.project_settings_path(project).read_text())
        assert stored['effort'] == 'max'

        assert client.put('/api/projects/demo/settings', json={'model': 'model-z'}).status_code == 400

    def test_project_settings_path_traversal_is_rejected(self, client):
        res = client.get('/api/projects/..%2F..%2Fetc/settings')
        assert res.status_code in (404, 400)


# =============================================================================
# Agent list parsing
# =============================================================================

def test_list_kiro_agents_enumerates_config_files(tmp_path, monkeypatch):
    import json as _json
    import kiro_cli as k
    agents_dir = tmp_path / '.kiro' / 'agents'
    agents_dir.mkdir(parents=True)
    (agents_dir / 'ankit.json').write_text(_json.dumps({'name': 'ankit', 'description': 'Mine'}))
    (agents_dir / 'builder.json').write_text(_json.dumps({'name': 'builder', 'description': ''}))
    (agents_dir / 'broken.json').write_text('{ not json')          # skipped
    (agents_dir / 'config.json.example').write_text('{}')          # not *.json glob match on .example
    monkeypatch.setattr(k.Path, 'home', staticmethod(lambda: tmp_path))
    monkeypatch.setattr(k, '_kiro_default_agent_name', lambda: 'ankit')
    k._kiro_agents_cache['result'] = None

    agents = k.list_kiro_agents()['agents']
    by_name = {a['name']: a for a in agents}
    assert set(by_name) == {'ankit', 'builder'}
    assert by_name['ankit']['default'] is True
    assert by_name['builder']['default'] is False
    assert by_name['ankit']['description'] == 'Mine'


def test_list_kiro_agents_empty_when_no_dir(tmp_path, monkeypatch):
    import kiro_cli as k
    monkeypatch.setattr(k.Path, 'home', staticmethod(lambda: tmp_path))
    monkeypatch.setattr(k, '_kiro_default_agent_name', lambda: '')
    k._kiro_agents_cache['result'] = None
    assert k.list_kiro_agents() == {'agents': []}


def test_schema_version_stamped_and_legacy_version_dropped(isolated_settings):
    """project.json carries schema_version (not the old 'version'), and a
    legacy file with 'version' still loads, migrated on read."""
    project = isolated_settings / 'proj'
    settings_service.create_project_settings(project, {'model': 'model-a'})
    loaded = settings_service.load_project_settings(project)
    assert loaded is not None
    assert loaded['schema_version'] == settings_service.SETTINGS_VERSION
    assert 'version' not in loaded

    path = settings_service.project_settings_path(project)
    path.write_text(json.dumps({'version': 1, 'model': 'model-b'}), encoding='utf-8')
    migrated = settings_service.load_project_settings(project)
    assert migrated is not None
    assert migrated['schema_version'] == settings_service.SETTINGS_VERSION
    assert migrated['model'] == 'model-b'
    assert 'version' not in migrated


def test_metadata_preserved_across_settings_writes(isolated_settings):
    """Metadata and settings are independent writers of project.json: neither
    clobbers the other, in either order."""
    project = isolated_settings / 'proj'
    settings_service.update_project_metadata(
        project, {'project_name': 'App', 'creation_complete': None})
    settings_service.create_project_settings(project, {'model': 'model-a'})
    # A later settings save must not drop metadata.
    settings_service.save_project_settings(
        project, settings_service.validate_settings({'theme_mode': 'dark'}))

    md = settings_service.load_project_metadata(project)
    assert md['project_name'] == 'App'
    assert 'creation_complete' in md and md['creation_complete'] is None

    # A metadata update preserves the settings keys.
    settings_service.update_project_metadata(
        project, {'creation_complete': '2026-01-01T00:00:00Z', 'project_version': 0})
    stored = json.loads(settings_service.project_settings_path(project).read_text(encoding='utf-8'))
    assert stored['theme_mode'] == 'dark'
    assert stored['metadata']['project_version'] == 0
    assert stored['metadata']['creation_complete'] == '2026-01-01T00:00:00Z'
