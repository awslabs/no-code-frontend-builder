# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for design_system_service: validation, store, save-from-project,
prompt rendering, and the Flask routes."""

import json

import pytest


@pytest.fixture
def ds(tmp_path, monkeypatch):
    """design_system_service with its store redirected to a temp dir.

    Avoids importlib.reload, which would rebind SettingsValidationError and
    BUILTIN_DEFAULTS and break other suites sharing the process.
    """
    import design_system_service
    store = tmp_path / 'design-systems'
    monkeypatch.setattr(design_system_service, 'DESIGN_SYSTEMS_DIR', store)
    return design_system_service


def _valid(**over):
    body = {
        'name': 'Acme Bold',
        'brand_colors': {'primary': '#ff0000', 'secondary': '#00ff00', 'accent': '#0000ff'},
    }
    body.update(over)
    return body


def test_create_slugifies_name_and_persists(ds, tmp_path):
    system = ds.create_design_system(_valid())
    assert system['id'] == 'acme-bold'
    assert system['brand_colors']['primary'] == '#ff0000'
    stored = json.loads((tmp_path / 'design-systems' / 'acme-bold.json').read_text())
    assert stored['version'] == ds.DESIGN_SYSTEM_VERSION
    assert stored['created_at'] and stored['updated_at']


def test_create_defaults_are_applied(ds):
    system = ds.create_design_system(_valid())
    assert 'component_lib' not in system
    assert system['theme_mode'] == 'dark'
    assert system['font'] == 'system'
    assert system['radius'] == 'md'
    assert system['density'] == 'comfortable'
    assert system['neutrals'] is None


def test_create_rejects_missing_brand_colors(ds):
    with pytest.raises(ds.SettingsValidationError):
        ds.create_design_system({'name': 'No Colors'})
    with pytest.raises(ds.SettingsValidationError):
        ds.create_design_system({'name': 'Partial', 'brand_colors': {'primary': '#ff0000'}})


def test_create_rejects_bad_choices_and_colors(ds):
    with pytest.raises(ds.SettingsValidationError):
        ds.create_design_system(_valid(font='comic-sans'))
    with pytest.raises(ds.SettingsValidationError):
        ds.create_design_system(_valid(radius='huge'))
    with pytest.raises(ds.SettingsValidationError):
        ds.create_design_system(_valid(brand_colors={'primary': 'red', 'secondary': '#00ff00', 'accent': '#0000ff'}))


# A design system has no component library: the library belongs to the project
# and app settings. Selecting a saved "Roastery" set to Material UI used to
# switch a Cloudscape starter's build to Material UI.

def test_a_component_lib_from_an_older_renderer_is_ignored_not_rejected(ds, tmp_path):
    for value in ('mui', 'bootstrap', 42):
        name = f'Legacy {value}'
        system = ds.create_design_system(_valid(name=name, component_lib=value))
        assert 'component_lib' not in system
        stored = json.loads((tmp_path / 'design-systems' / f"{system['id']}.json").read_text())
        assert 'component_lib' not in stored
    updated = ds.update_design_system('legacy-mui', {'component_lib': 'antd', 'radius': 'lg'})
    assert 'component_lib' not in updated and updated['radius'] == 'lg'
    assert 'component_lib' not in ds.validate_design_system(_valid(component_lib='chakra'))


def test_a_file_from_an_earlier_version_still_loads_and_stays_untouched(ds, tmp_path):
    store = tmp_path / 'design-systems'
    store.mkdir(parents=True)
    legacy = store / 'roastery.json'
    raw = json.dumps({
        'version': 1, 'id': 'roastery', 'name': 'Roastery', 'description': '',
        'component_lib': 'mui', 'theme_mode': 'dark',
        'brand_colors': {'primary': '#c97b3a', 'secondary': '#6b3e26', 'accent': '#e8b86d'},
        'neutrals': None, 'font': 'system', 'radius': 'sm', 'density': 'compact', 'notes': '',
        'created_at': '2026-11-30T00:00:00Z', 'updated_at': '2026-11-30T00:00:00Z',
    }, indent=2) + '\n'
    legacy.write_text(raw, encoding='utf-8')
    before = legacy.stat().st_mtime_ns

    listed = ds.list_design_systems()
    assert [s['id'] for s in listed] == ['roastery']
    got = ds.get_design_system('roastery')
    assert got is not None and 'component_lib' not in got and 'component_lib' not in listed[0]
    assert got['theme_mode'] == 'dark' and got['radius'] == 'sm'
    assert ds.resolve_for_settings({'design_system': 'roastery'})['name'] == 'Roastery'
    # Reading never rewrites the file.
    assert legacy.read_text(encoding='utf-8') == raw
    assert legacy.stat().st_mtime_ns == before


def test_an_invalid_legacy_component_lib_does_not_hide_the_system(ds, tmp_path):
    store = tmp_path / 'design-systems'
    store.mkdir(parents=True)
    (store / 'old.json').write_text(json.dumps({'id': 'old', 'name': 'Old', 'component_lib': 'bootstrap',
        'brand_colors': {'primary': '#111111', 'secondary': '#222222', 'accent': '#333333'}}))
    assert [s['id'] for s in ds.list_design_systems()] == ['old']


def test_routes_accept_and_drop_component_lib(ds, flask_app):
    client = flask_app.test_client()
    created = client.post('/api/design-systems', json=_valid(component_lib='mui'))
    assert created.status_code == 201
    assert 'component_lib' not in created.get_json()['design_system']
    updated = client.put('/api/design-systems/acme-bold', json={'component_lib': 'antd', 'density': 'compact'})
    assert updated.status_code == 200
    body = updated.get_json()['design_system']
    assert 'component_lib' not in body and body['density'] == 'compact'
    assert 'component_lib' not in client.get('/api/design-systems/acme-bold').get_json()['design_system']


def test_duplicate_id_conflicts(ds):
    ds.create_design_system(_valid())
    with pytest.raises(ds.DesignSystemExists):
        ds.create_design_system(_valid())


def test_notes_strip_control_chars_and_cap_length(ds):
    system = ds.create_design_system(_valid(notes='line1\x00\x07 line2'))
    assert '\x00' not in system['notes'] and '\x07' not in system['notes']
    with pytest.raises(ds.SettingsValidationError):
        ds.create_design_system(_valid(name='Long', notes='x' * (ds.MAX_NOTES_LEN + 1)))


def test_update_merges_and_preserves_created_at(ds):
    created = ds.create_design_system(_valid())
    updated = ds.update_design_system('acme-bold', {'radius': 'full', 'notes': 'tighter'})
    assert updated['radius'] == 'full'
    assert updated['notes'] == 'tighter'
    assert updated['brand_colors']['primary'] == '#ff0000'  # untouched
    assert updated['created_at'] == created['created_at']


def test_update_missing_raises(ds):
    with pytest.raises(ds.DesignSystemNotFound):
        ds.update_design_system('ghost', {'radius': 'sm'})


def test_delete(ds):
    ds.create_design_system(_valid())
    ds.delete_design_system('acme-bold')
    assert ds.get_design_system('acme-bold') is None
    with pytest.raises(ds.DesignSystemNotFound):
        ds.delete_design_system('acme-bold')


def test_invalid_id_is_not_found_not_traversal(ds, tmp_path):
    # Path-y / dash-leading ids never resolve outside the store
    assert ds.get_design_system('../secrets') is None
    assert ds.get_design_system('-rf') is None
    with pytest.raises(ds.SettingsValidationError):
        ds._path_for('../escape')


def test_load_skips_corrupt_and_invalid_files(ds, tmp_path):
    d = tmp_path / 'design-systems'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'good.json').write_text(json.dumps({'id': 'good', 'name': 'Good',
        'brand_colors': {'primary': '#111111', 'secondary': '#222222', 'accent': '#333333'}}))
    (d / 'broken.json').write_text('{ not json')
    (d / 'invalid.json').write_text(json.dumps({'id': 'invalid', 'name': ''}))  # missing colors + name
    ids = [s['id'] for s in ds.list_design_systems()]
    assert ids == ['good']


def test_resolve_for_settings_and_dangling(ds):
    system = ds.create_design_system(_valid())
    assert ds.resolve_for_settings({'design_system': system['id']})['id'] == 'acme-bold'
    assert ds.resolve_for_settings({'design_system': 'missing'}) is None
    assert ds.resolve_for_settings({'design_system': ''}) is None
    assert ds.resolve_for_settings(None) is None


def test_instructions_include_all_facets(ds):
    from kiro_integration import _format_brand_colors
    system = ds.create_design_system(_valid(font='mono', radius='full', density='spacious',
                                            neutrals={'background': '#0a0a0a', 'text': '#fafafa'},
                                            notes='Editorial, generous margins.'))
    text = ds.design_system_instructions(system, 'shadcn', _format_brand_colors)
    assert 'DESIGN SYSTEM: Acme Bold' in text
    assert 'ui-monospace' in text
    assert '9999px' in text            # radius full
    assert 'spacious' in text
    assert 'Neutral palette' in text and '#0a0a0a' in text
    assert 'Editorial, generous margins.' in text


def _legacy_mui_roastery(ds):
    """A saved "Roastery" whose file, written by an earlier version, says Material UI."""
    ds.DESIGN_SYSTEMS_DIR.mkdir(parents=True, exist_ok=True)
    (ds.DESIGN_SYSTEMS_DIR / 'roastery.json').write_text(json.dumps({
        'id': 'roastery', 'name': 'Roastery', 'component_lib': 'mui', 'theme_mode': 'dark',
        'brand_colors': {'primary': '#c97b3a', 'secondary': '#6b3e26', 'accent': '#e8b86d'},
    }), encoding='utf-8')


def _assert_cloudscape_colors(text):
    # The system's colours are rendered in the project's library's syntax.
    assert '--color-background-button-primary-default: #c97b3a' in text
    assert "Apply via MUI's createTheme()" not in text and "main: '#c97b3a'" not in text


def test_instructions_use_the_project_library_not_a_legacy_one(ds):
    from kiro_integration import _format_brand_colors
    _legacy_mui_roastery(ds)
    system = ds.get_design_system('roastery')
    text = ds.design_system_instructions(system, 'cloudscape', _format_brand_colors)
    assert 'DESIGN SYSTEM: Roastery' in text
    _assert_cloudscape_colors(text)


def test_build_prompt_uses_the_project_library_with_a_legacy_system(ds, tmp_path):
    import kiro_integration
    from settings_service import BUILTIN_DEFAULTS
    _legacy_mui_roastery(ds)
    project_path = tmp_path / 'coffee'
    project_path.mkdir()
    settings = {**BUILTIN_DEFAULTS, 'component_lib': 'cloudscape', 'design_system': 'roastery'}
    prompt = kiro_integration._compose_build_prompt(project_path, 'A coffee roaster ops app.', settings, [])
    assert 'DESIGN SYSTEM: Roastery' in prompt
    assert 'COMPONENT LIBRARY: cloudscape' in prompt and 'COMPONENT LIBRARY: mui' not in prompt
    _assert_cloudscape_colors(prompt)


def test_build_prompt_uses_the_builds_color_mode_not_the_systems(ds, tmp_path):
    # Selecting a design system fills its color mode into the composer, and
    # the user can still flip it for a build. The build's theme_mode (the
    # composer's) is what the prompt uses; the system's own is not read again.
    import kiro_integration
    from settings_service import BUILTIN_DEFAULTS
    _legacy_mui_roastery(ds)  # theme_mode dark
    project_path = tmp_path / 'coffee'
    project_path.mkdir()
    for mode in ('light', 'dark'):
        settings = {**BUILTIN_DEFAULTS, 'component_lib': 'cloudscape', 'design_system': 'roastery', 'theme_mode': mode}
        prompt = kiro_integration._compose_build_prompt(project_path, 'A coffee roaster ops app.', settings, [])
        assert 'DESIGN SYSTEM: Roastery' in prompt
        assert f'COLOR SCHEME: {mode} by default' in prompt


def test_chat_context_uses_the_project_library_with_a_legacy_system(ds, tmp_path, monkeypatch):
    import kiro_integration
    from settings_service import BUILTIN_DEFAULTS
    _legacy_mui_roastery(ds)
    settings = {**BUILTIN_DEFAULTS, 'component_lib': 'cloudscape', 'design_system': 'roastery'}
    monkeypatch.setattr(kiro_integration, 'effective_project_settings', lambda project: settings)
    project = {'id': 'coffee', 'path': str(tmp_path / 'coffee')}
    prefix = kiro_integration._get_chat_context_prefix(project, tmp_path / 'coffee')
    assert '- Component library: cloudscape' in prefix
    assert 'DESIGN SYSTEM: Roastery' in prefix
    _assert_cloudscape_colors(prefix)


@pytest.fixture
def project_directory(tmp_path, monkeypatch):
    import project_files
    folder = tmp_path / 'p1'
    folder.mkdir()
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return folder


def test_save_from_project(ds, monkeypatch, project_directory):
    class FakeState:
        projects = {
            'p1': {
                'id': 'p1', 'name': 'Dashboard', 'path': str(project_directory),
                'settings': {
                    'component_lib': 'mui', 'theme_mode': 'light',
                    'brand_colors': {'primary': '#123456', 'secondary': '#234567', 'accent': '#345678'},
                },
            }
        }
    # effective_project_settings reads the cached 'settings' when present
    monkeypatch.setattr(ds, 'effective_project_settings', lambda p: p['settings'])
    system = ds.design_system_from_project('p1', {'name': 'Dashboard System'}, FakeState())
    assert system['theme_mode'] == 'light'
    assert system['brand_colors']['primary'] == '#123456'
    # The project's library stays a project setting; it is not copied.
    assert 'component_lib' not in system
    stored = json.loads((ds.DESIGN_SYSTEMS_DIR / f"{system['id']}.json").read_text())
    assert 'component_lib' not in stored
    # A component_lib in the request body is ignored too.
    again = ds.design_system_from_project('p1', {'name': 'Second', 'component_lib': 'antd'}, FakeState())
    assert 'component_lib' not in again


def test_save_from_project_without_colors_raises(ds, monkeypatch, project_directory):
    class FakeState:
        projects = {'p1': {'id': 'p1', 'name': 'X', 'path': str(project_directory),
                           'settings': {'component_lib': 'mui', 'theme_mode': 'dark', 'brand_colors': None}}}
    monkeypatch.setattr(ds, 'effective_project_settings', lambda p: p['settings'])
    with pytest.raises(ds.SettingsValidationError):
        ds.design_system_from_project('p1', {}, FakeState())


def test_save_from_a_project_without_an_authorized_folder_is_not_found(ds, monkeypatch, tmp_path):
    """A project whose folder is not its authorized root (here: a link the
    app never adopted) is not a source for a design system."""
    folder = tmp_path / 'folder'
    folder.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(folder, target_is_directory=True)
    settings = {'component_lib': 'mui', 'theme_mode': 'dark',
                'brand_colors': {'primary': '#111111', 'secondary': '#222222', 'accent': '#333333'}}

    class FakeState:
        projects = {'p1': {'id': 'p1', 'name': 'X', 'path': str(alias), 'settings': settings}}
    monkeypatch.setattr(ds, 'effective_project_settings', lambda p: p['settings'])
    with pytest.raises(ds.DesignSystemNotFound):
        ds.design_system_from_project('p1', {}, FakeState())
    assert not ds.DESIGN_SYSTEMS_DIR.exists() or list(ds.DESIGN_SYSTEMS_DIR.iterdir()) == []


def test_options_shape(ds):
    opts = ds.design_system_options()
    assert {'fonts', 'radius_levels', 'density_levels'} <= set(opts)
    assert any(f['id'] == 'system' for f in opts['fonts'])


@pytest.mark.parametrize('operation', ['create', 'update'])
def test_writes_never_follow_a_link_planted_at_the_temporary_name(ds, tmp_path, operation):
    """A link at the old predictable ``<id>.json.tmp`` name must not be
    written through: the store writes a fresh, randomly named temporary file."""
    if operation == 'update':
        ds.create_design_system(_valid())
    outside = tmp_path / 'outside.txt'
    outside.write_text('private', encoding='utf-8')
    ds.DESIGN_SYSTEMS_DIR.mkdir(exist_ok=True)
    planted = ds.DESIGN_SYSTEMS_DIR / 'acme-bold.json.tmp'
    planted.symlink_to(outside)

    if operation == 'create':
        system = ds.create_design_system(_valid())
    else:
        system = ds.update_design_system('acme-bold', {'description': 'Updated'})

    assert outside.read_text(encoding='utf-8') == 'private'
    assert planted.is_symlink()
    stored = json.loads((ds.DESIGN_SYSTEMS_DIR / 'acme-bold.json').read_text(encoding='utf-8'))
    assert stored['id'] == system['id'] == 'acme-bold'
    if operation == 'update':
        assert stored['description'] == 'Updated'
    assert sorted(p.name for p in ds.DESIGN_SYSTEMS_DIR.iterdir()) == ['acme-bold.json', 'acme-bold.json.tmp']
