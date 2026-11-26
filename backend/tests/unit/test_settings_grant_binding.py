# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A project settings save grants tool trust only to the directory the user
chose it for, and a save that does not choose trust never touches the grant.

Regressions:

- A save of an unrelated setting (theme, model, effort, component library,
  and so on) wrote the catalog record anyway, with the ``tool_trust`` and
  ``agent`` it had just read and the identity of whatever directory was at
  the path when it wrote. A folder replaced outside the app during that save
  inherited the earlier folder's elevated grant.
- An explicit choice recorded the identity of the directory at the path at
  the end of the save, not of the one the user chose for: a folder replaced
  after the dialog loaded, or during the save, was granted the trust.

An explicit choice is now bound to the directory whose settings the user
was shown. ``GET`` returns an opaque ``directory_token`` for it, a save that
sets ``tool_trust`` or ``agent`` must echo the token, and the save checks
that the same directory is still at the path before each write and after
the catalog write. Anything else is refused and the record is left as it
was.
"""

import json
import shutil

import pytest

import app as app_module
import kiro_cli
import project_catalog
import project_files
import project_service
import settings_service
from errors import ApiError
from settings_service import effective_project_settings
from state import AppState

GRANT = {'tool_trust': 'all_tools', 'agent': 'builder'}
GRANTED = ('all_tools', 'builder')
DEFAULT = ('files_and_shell', '')
UNRELATED: list[dict[str, object]] = [
    {'theme_mode': 'light'},
    {'model': 'model-b'},
    {'effort': 'high'},
    {'component_lib': 'mui'},
    {'reflection': {'enabled': False, 'max_iterations': 2}},
    {'brand_colors': {'primary': '#000000', 'secondary': '#111111', 'accent': '#222222'}},
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(kiro_cli, 'list_kiro_models', lambda: {
        'models': [{'model_name': 'model-a'}, {'model_name': 'model-b'}], 'default_model': 'model-a'})
    monkeypatch.setattr(kiro_cli, 'list_kiro_agents', lambda: {
        'agents': [{'name': 'builder', 'scope': 'Global', 'description': '', 'default': False}]})
    return tmp_path


def _import(root, linked):
    """A synthetic project imported by copy or by link. Returns the state,
    the id and the directory its settings are read from."""
    source = root / 'external' / 'shop'
    (source / 'src').mkdir(parents=True)
    (source / 'package.json').write_text('{"name": "shop"}', encoding='utf-8')
    state = AppState()
    project_id = project_service.import_project({'path': str(source), 'copy': not linked}, state)['project_id']
    project = state.get_project(project_id)
    assert project is not None
    return state, project_id, project_files.resolve_project_path(project_id, project=project)


def _token(project_id, state):
    result = settings_service.get_project_settings(project_id, state)
    assert result is not None
    return result.get('directory_token')


def _save(project_id, state, payload, token=None):
    body = dict(payload)
    if token is not None:
        body['directory_token'] = token
    return settings_service.update_project_settings(project_id, body, state)


def _grant(project_id, state, payload=GRANT):
    return _save(project_id, state, payload, _token(project_id, state))


def _trust_after_restart(project_id):
    fresh = AppState()  # a relaunch: nothing in memory
    project_service.list_projects(fresh)
    project = fresh.get_project(project_id)
    assert project is not None
    settings = effective_project_settings(project)
    return settings['tool_trust'], settings['agent']


class Swap:
    """Replace the project's directory outside the app, once, at a chosen
    point of a save, and put the original back on request."""

    def __init__(self, folder, aside):
        self.folder, self.aside, self.done = folder, aside, False

    def __call__(self):
        if self.done:
            return
        self.done = True
        shutil.move(str(self.folder), str(self.aside))
        self.folder.mkdir()
        (self.folder / 'marker.txt').write_text('replacement', encoding='utf-8')

    def restore(self):
        shutil.rmtree(self.folder)
        shutil.move(str(self.aside), str(self.folder))


def _arm(monkeypatch, swap, when):
    """Run ``swap`` at ``when`` inside the next save:

    - ``before_write``: after the save read the current settings and the
      grant, before it writes anything
    - ``after_settings_file``: after ``ncfb/project.json`` is written,
      before the catalog record is
    - ``after_catalog_write``: right after the catalog record is written
    """
    if when == 'before_write':
        real = settings_service._write_project_settings

        def write_settings(*args, **kwargs):
            swap()
            return real(*args, **kwargs)

        monkeypatch.setattr(settings_service, '_write_project_settings', write_settings)
    elif when == 'after_settings_file':
        real = settings_service._write_project_settings

        def write_settings(*args, **kwargs):
            result = real(*args, **kwargs)
            swap()
            return result

        monkeypatch.setattr(settings_service, '_write_project_settings', write_settings)
    else:
        real_update = project_catalog.update

        def update(*args, **kwargs):
            result = real_update(*args, **kwargs)
            swap()
            return result

        monkeypatch.setattr(project_catalog, 'update', update)


def _recording(calls, name, real):
    def record(*args, **kwargs):
        calls.append((name, args, kwargs))
        return real(*args, **kwargs)
    return record


# --- unrelated settings never touch the grant -------------------------------

@pytest.mark.parametrize('when', ['no_swap', 'before_write', 'after_settings_file'])
@pytest.mark.parametrize('linked', [False, True], ids=['copied', 'linked'])
@pytest.mark.parametrize('payload', UNRELATED, ids=[next(iter(p)) for p in UNRELATED])
def test_an_unrelated_save_never_rewrites_or_rebinds_the_grant(env, monkeypatch, payload, linked, when):
    state, project_id, folder = _import(env, linked)
    _grant(project_id, state)
    identity = project_catalog.directory_identity(folder)
    before = project_catalog.get(project_id)
    assert before is not None and before['dir_identity'] == identity
    _token(project_id, state)  # the dialog loads the settings first

    swap = Swap(folder, env / 'moved-aside')
    if when != 'no_swap':
        _arm(monkeypatch, swap, when)
    catalog_writes: list = []
    for name in ('update', 'create', 'remove', 'move'):
        monkeypatch.setattr(project_catalog, name, _recording(catalog_writes, name, getattr(project_catalog, name)))

    result = _save(project_id, state, payload)  # no token: it chooses no trust

    assert result is not None and result[1] == 200
    if when != 'no_swap':
        assert swap.done
        # The folder now at the path does not inherit the grant ...
        assert _trust_after_restart(project_id) == DEFAULT
    assert catalog_writes == [], 'an unrelated save never writes the catalog'
    assert project_catalog.get(project_id) == before
    if when != 'no_swap':
        # ... and the folder it was chosen for still has it.
        swap.restore()
    assert _trust_after_restart(project_id) == GRANTED


# --- an explicit choice binds to the directory the user chose for -----------

@pytest.mark.parametrize('when', ['before_write', 'after_settings_file', 'after_catalog_write'])
@pytest.mark.parametrize('linked', [False, True], ids=['copied', 'linked'])
@pytest.mark.parametrize('start', ['default', 'granted'])
def test_an_explicit_choice_is_refused_when_the_folder_changes_mid_save(env, monkeypatch, start, linked, when):
    state, project_id, folder = _import(env, linked)
    if start == 'granted':
        _grant(project_id, state)
    before = project_catalog.get(project_id)
    choice = {'tool_trust': 'files_and_shell', 'agent': ''} if start == 'granted' else GRANT
    token = _token(project_id, state)
    swap = Swap(folder, env / 'moved-aside')
    _arm(monkeypatch, swap, when)

    with pytest.raises(ApiError) as refused:
        _save(project_id, state, choice, token)

    assert refused.value.status == 409
    assert swap.done
    # The record is exactly as it was: not bound to the replacement, not
    # bound to the folder moved away either.
    assert project_catalog.get(project_id) == before
    assert _trust_after_restart(project_id) == DEFAULT
    swap.restore()
    assert _trust_after_restart(project_id) == (GRANTED if start == 'granted' else DEFAULT)


@pytest.mark.parametrize('linked', [False, True], ids=['copied', 'linked'])
def test_a_choice_made_for_a_folder_replaced_since_the_dialog_loaded_is_refused(env, linked):
    state, project_id, folder = _import(env, linked)
    before = project_catalog.get(project_id)
    token = _token(project_id, state)  # the dialog shows the original folder
    swap = Swap(folder, env / 'moved-aside')
    swap()  # replaced outside the app while the dialog is open

    with pytest.raises(ApiError) as refused:
        _save(project_id, state, GRANT, token)

    assert refused.value.status == 409
    assert project_catalog.get(project_id) == before
    assert _trust_after_restart(project_id) == DEFAULT

    # Reloading shows the folder now at the path; choosing again grants it.
    fresh_token = _token(project_id, state)
    assert fresh_token and fresh_token != token
    _save(project_id, state, GRANT, fresh_token)
    assert _trust_after_restart(project_id) == GRANTED
    record = project_catalog.get(project_id)
    assert record is not None and record['dir_identity'] == project_catalog.directory_identity(folder)
    swap.restore()
    assert _trust_after_restart(project_id) == DEFAULT


@pytest.mark.parametrize('payload', [GRANT, {'tool_trust': 'all_tools'}, {'agent': 'builder'},
                                     {'tool_trust': 'files_and_shell', 'theme_mode': 'light'}],
                         ids=['both', 'tool_trust', 'agent', 'unchanged-trust'])
@pytest.mark.parametrize('token', [None, '', 'not-a-token'], ids=['missing', 'empty', 'forged'])
def test_an_explicit_choice_without_the_directory_token_is_refused(env, payload, token):
    state, project_id, _folder = _import(env, linked=False)
    before = project_catalog.get(project_id)

    with pytest.raises(ApiError) as refused:
        _save(project_id, state, payload, token)

    assert refused.value.status == 409
    assert project_catalog.get(project_id) == before
    assert _trust_after_restart(project_id) == DEFAULT


def test_an_explicit_choice_for_a_directory_of_unknown_identity_is_refused(env, monkeypatch):
    state, project_id, _folder = _import(env, linked=False)
    before = project_catalog.get(project_id)
    token = _token(project_id, state)
    monkeypatch.setattr(project_catalog, 'directory_identity', lambda path: None)

    with pytest.raises(ApiError) as refused:
        _save(project_id, state, GRANT, token)

    assert refused.value.status == 409
    assert project_catalog.get(project_id) == before


@pytest.mark.parametrize('linked', [False, True], ids=['copied', 'linked'])
def test_an_explicit_choice_without_a_swap_is_bound_to_its_directory(env, linked):
    state, project_id, folder = _import(env, linked)

    result = _grant(project_id, state)

    assert result is not None and result[1] == 200
    assert (result[0]['settings']['tool_trust'], result[0]['settings']['agent']) == GRANTED
    record = project_catalog.get(project_id)
    assert record is not None
    assert (record['tool_trust'], record['agent']) == GRANTED
    assert record['dir_identity'] == project_catalog.directory_identity(folder)
    assert _trust_after_restart(project_id) == GRANTED


def test_the_settings_routes_hand_out_and_check_the_directory_token(env, flask_app, monkeypatch):
    state, project_id, folder = _import(env, linked=False)
    monkeypatch.setattr(app_module, 'app_state', state)

    with flask_app.test_client() as client:
        loaded = client.get(f'/api/projects/{project_id}/settings').get_json()
        token = loaded['directory_token']
        assert isinstance(token, str) and token

        # An unrelated save needs no token and returns the current one.
        response = client.put(f'/api/projects/{project_id}/settings', json={'theme_mode': 'light'})
        assert response.status_code == 200
        assert response.get_json()['directory_token'] == token

        response = client.put(f'/api/projects/{project_id}/settings', json={'tool_trust': 'all_tools'})
        assert response.status_code == 409
        assert 'tool trust' in response.get_json()['error']

        response = client.put(f'/api/projects/{project_id}/settings',
                              json={'tool_trust': 'all_tools', 'directory_token': token})
        assert response.status_code == 200
        assert response.get_json()['settings']['tool_trust'] == 'all_tools'
        assert response.get_json()['directory_token'] == token

        Swap(folder, env / 'moved-aside')()
        response = client.put(f'/api/projects/{project_id}/settings',
                              json={'agent': 'builder', 'directory_token': token})
        assert response.status_code == 409
        assert json.loads(response.data)['error']

    assert _trust_after_restart(project_id) == DEFAULT
