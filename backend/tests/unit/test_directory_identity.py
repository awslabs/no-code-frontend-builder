# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tool trust and a running first build belong to the project's directory,
not only to its folder name.

Regressions:

- After a relaunch, a folder put at a project's path outside the app (the
  original moved away), or a linked import whose link now pointed somewhere
  else, inherited the old folder's tool-trust preset and selected agent: the
  catalog record was found by folder name alone.
- A first build whose folder was moved away and replaced outside the app
  under the same path wrote its first version, chat log and settings into
  the replacement, and a failure after that deleted the replacement.

The catalog record now carries the ``[st_dev, st_ino]`` of the directory the
trust was chosen for (following a linked import's link), and a build checks
the identity of the folder it reserved before each later write and before
removing a partial build.
"""

import json
import os
import shutil
import subprocess

import pytest

import code_validator.reflection
import config
import kiro_cli
import kiro_integration
import process_manager
import project_catalog
import project_files
import project_service
import settings_service
import snapshot_service
from code_validator.models import CriticIssue, CriticVerdict
from settings_service import effective_project_settings, kiro_chat_args
from state import AppState

FILES_AND_SHELL_FLAG = '--trust-tools=read,write,shell,glob,grep,code'
GRANT = {'tool_trust': 'all_tools', 'agent': 'builder'}
GRANTED = ('all_tools', 'builder')
DEFAULT = ('files_and_shell', '')
# The real phase, captured before the env fixture replaces it.
REAL_BUILD_REFLECTION = kiro_integration._run_build_reflection


class FakeProc:
    pid = 4242

    def __init__(self, cwd=None):
        self.cwd = cwd
        self.killed = False

    def poll(self):
        return 0 if self.killed else None


@pytest.fixture
def env(tmp_path, monkeypatch):
    template = tmp_path / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'src' / 'App.tsx').write_text('export default () => null', encoding='utf-8')
    (template / 'package.json').write_text('{"name": "t"}', encoding='utf-8')
    projects = tmp_path / 'projects'
    projects.mkdir()

    monkeypatch.setattr(config, 'FRONTEND_TEMPLATE_DIR', template)
    for module in (kiro_integration, project_files, project_service, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(kiro_cli, 'list_kiro_models', lambda: {'models': [], 'default_model': ''})
    monkeypatch.setattr(kiro_cli, 'list_kiro_agents', lambda: {
        'agents': [{'name': 'builder', 'scope': 'Global', 'description': '', 'default': False}]})
    monkeypatch.setattr(process_manager.time, 'sleep', lambda s: None)
    # Fake dev servers listen nowhere: do not wait for the first one.
    monkeypatch.setattr(kiro_integration, 'FIRST_PREVIEW_WAIT_S', 0.0)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/test/npm')
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: setattr(proc, 'killed', True))

    hooks: dict = {}
    spawned: list = []

    def npm_install(*args, **kwargs):
        if 'during_install' in hooks:
            hooks['during_install']()
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')

    def popen(argv, cwd=None, **kwargs):
        spawned.append(cwd)
        return FakeProc(cwd)

    monkeypatch.setattr(subprocess, 'run', npm_install)
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', popen)

    def no_restart(project, *args, **_callbacks):
        return
        yield  # pragma: no cover

    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', no_restart)

    versions: list = []
    real_create_version = snapshot_service.create_version

    def recording_create_version(project_path, *args, **kwargs):
        versions.append(project_path)
        return real_create_version(project_path, *args, **kwargs)

    monkeypatch.setattr(snapshot_service, 'create_version', recording_create_version)

    def kiro(prompt, cwd, app_state=None, **kw):
        yield 'thinking...'
        if 'during_kiro' in hooks:
            hooks['during_kiro']()
        yield 'done.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)

    def reflection(*args, **kwargs):
        if 'during_reflection' in hooks:
            hooks['during_reflection']()
        return
        yield  # pragma: no cover

    monkeypatch.setattr(kiro_integration, '_run_build_reflection', reflection)
    return {'root': tmp_path, 'projects': projects, 'hooks': hooks, 'spawned': spawned,
            'versions': versions}


def _events(chunks):
    return [json.loads(c[len('data: '):]) for c in chunks if c.startswith('data: ')]


def _build(state, settings=None):
    request = {'name': 'My App', 'requirements': 'an app'}
    if settings:
        request['settings'] = settings
    return _events(list(kiro_integration.build_project_stream(request, state)()))


def _source(root, name):
    source = root / 'external' / name
    (source / 'src').mkdir(parents=True)
    (source / 'package.json').write_text(json.dumps({'name': name}), encoding='utf-8')
    return source


def _import(env, linked, name='shop'):
    state = AppState()
    source = _source(env['root'], name)
    project_id = project_service.import_project({'path': str(source), 'copy': not linked}, state)['project_id']
    return state, project_id, source


def _trust(project):
    settings = effective_project_settings(project)
    return settings['tool_trust'], settings['agent']


def _choose_in_settings(project_id, state, payload=GRANT):
    """An explicit choice in the project settings dialog: load the settings,
    then save the choice with the directory token the load returned."""
    loaded = settings_service.get_project_settings(project_id, state)
    assert loaded is not None
    return settings_service.update_project_settings(
        project_id, {**payload, 'directory_token': loaded['directory_token']}, state)


def _trust_after_restart(project_id):
    fresh = AppState()  # a relaunch: nothing in memory
    project_service.list_projects(fresh)
    project = fresh.get_project(project_id)
    assert project is not None
    return _trust(project)


def _replace_outside_the_app(folder, aside, kind='directory', external=None):
    """Move ``folder`` away and put another folder (or a link to one) at its path."""
    shutil.move(str(folder), str(aside))
    if kind == 'link':
        assert external is not None
        external.mkdir(parents=True)
        (external / 'marker.txt').write_text('replacement', encoding='utf-8')
        folder.symlink_to(external)
        return external
    folder.mkdir()
    (folder / 'marker.txt').write_text('replacement', encoding='utf-8')
    return folder


# --- m1: a grant is bound to its directory ---------------------------------

def test_a_restart_keeps_the_trust_a_build_was_started_with(env):
    assert _build(AppState(), GRANT)[-1]['status'] == 'complete'

    assert _trust_after_restart('my-app') == GRANTED


@pytest.mark.parametrize('linked', [False, True], ids=['copied', 'linked'])
def test_a_restart_keeps_a_grant_chosen_in_settings(env, linked):
    state, project_id, _source_dir = _import(env, linked)
    _choose_in_settings(project_id, state)

    assert _trust_after_restart(project_id) == GRANTED


@pytest.mark.parametrize('linked', [False, True], ids=['copied', 'linked'])
def test_an_in_app_rename_keeps_the_grant(env, linked):
    state, project_id, _source_dir = _import(env, linked)
    _choose_in_settings(project_id, state)

    assert project_service.rename_project(project_id, 'Renamed Shop', state)['project_id'] == 'renamed-shop'

    renamed = state.get_project('renamed-shop')
    assert renamed is not None and _trust(renamed) == GRANTED
    assert _trust_after_restart('renamed-shop') == GRANTED


@pytest.mark.parametrize('restart', [True, False], ids=['after-restart', 'same-session'])
def test_a_folder_replaced_outside_the_app_does_not_inherit_the_grant(env, restart):
    state = AppState()
    assert _build(state, GRANT)[-1]['status'] == 'complete'
    folder = env['projects'] / 'my-app'
    _replace_outside_the_app(folder, env['root'] / 'moved-aside')

    if restart:
        state = AppState()
        project_service.list_projects(state)
    project = state.get_project('my-app')
    assert project is not None
    assert _trust(project) == DEFAULT
    args = kiro_chat_args(effective_project_settings(project), agent_override='ncfb-my-app')
    assert FILES_AND_SHELL_FLAG in args and '--trust-all-tools' not in args
    # The record is left as it was: it still describes the folder moved away.
    record = project_catalog.get('my-app')
    assert record is not None and record['tool_trust'] == 'all_tools'

    # Settings cannot adopt a replacement. Restoring the original directory
    # restores its grant, without any new settings choice.
    assert settings_service.get_project_settings('my-app', state) is None
    assert not (folder / 'ncfb' / 'project.json').exists()
    folder.rename(env['root'] / 'replacement-aside')
    (env['root'] / 'moved-aside').rename(folder)
    assert _trust_after_restart('my-app') == GRANTED


def test_saving_an_unrelated_setting_after_a_replacement_grants_nothing(env):
    """The contract the project settings dialog relies on: it sends only the
    fields the user changed, and a save without tool_trust or agent keeps
    the replacement's defaults rather than restoring the earlier grant."""
    state = AppState()
    assert _build(state, GRANT)[-1]['status'] == 'complete'
    _replace_outside_the_app(env['projects'] / 'my-app', env['root'] / 'moved-aside')

    settings_service.update_project_settings('my-app', {'theme_mode': 'light'}, state)

    project = state.get_project('my-app')
    assert project is not None and _trust(project) == DEFAULT
    assert _trust_after_restart('my-app') == DEFAULT


@pytest.mark.parametrize('change', ['link-repointed', 'target-replaced'])
def test_a_changed_link_target_does_not_inherit_the_grant(env, change):
    state, project_id, source = _import(env, linked=True)
    _choose_in_settings(project_id, state)
    link = env['projects'] / project_id
    if change == 'link-repointed':
        link.unlink()
        link.symlink_to(_source(env['root'], 'other'))
    else:
        _replace_outside_the_app(source, env['root'] / 'moved-aside')

    assert _trust_after_restart(project_id) == DEFAULT


def test_a_record_without_a_directory_identity_grants_nothing(env):
    """Records written before identities were recorded never reached a
    release; they are read as granting only the defaults."""
    folder = env['projects'] / 'older'
    folder.mkdir()
    project_catalog.CATALOG_DIR.mkdir(parents=True, exist_ok=True)
    (project_catalog.CATALOG_DIR / 'older.json').write_text(json.dumps({
        'instance_id': 'a' * 32, 'tool_trust': 'all_tools', 'agent': 'builder', 'run_config': None,
    }), encoding='utf-8')

    assert _trust_after_restart('older') == DEFAULT


# --- M9: a running build never writes into or deletes a replacement ---------

@pytest.mark.parametrize('kind', ['directory', 'link'])
@pytest.mark.parametrize('when', ['during_install', 'during_kiro', 'during_reflection'])
def test_a_build_never_writes_into_or_deletes_a_folder_replaced_outside_the_app(env, when, kind):
    state = AppState()
    folder = env['projects'] / 'my-app'
    aside = env['root'] / 'moved-aside'
    replaced: dict = {}

    def replace():
        replaced['dir'] = _replace_outside_the_app(folder, aside, kind, env['root'] / 'elsewhere')
        replaced['spawned'] = len(env['spawned'])

    env['hooks'][when] = replace

    events = _build(state)

    assert 'removed or replaced' in events[-1].get('error', '')
    assert not any(e.get('status') in ('version', 'complete') for e in events)
    # Zero writes into the replacement, and it was not deleted.
    assert folder.exists()
    assert sorted(p.name for p in replaced['dir'].iterdir()) == ['marker.txt']
    assert env['versions'] == []
    # No dev server was started in it either.
    assert len(env['spawned']) == replaced['spawned']
    # Legacy ordinary folders may be rediscovered, but not unregistered links.
    assert state.get_project('my-app') is None
    assert project_catalog.get('my-app') is None
    if kind == 'link':
        fresh = AppState()
        assert 'my-app' not in {p['id'] for p in project_service.list_projects(fresh)}
        assert fresh.get_project('my-app') is None
        assert sorted(p.name for p in replaced['dir'].iterdir()) == ['marker.txt']
    else:
        assert _trust_after_restart('my-app') == DEFAULT
    # The folder moved away is not the app's to delete.
    assert (aside / 'package.json').is_file()


def test_reflection_stops_at_its_next_pass_once_the_folder_is_replaced(env, monkeypatch):
    """The real reflection loop, with validation and Kiro stubbed: a folder
    replaced outside the app during the first fix pass gets no further
    validation (which runs the folder's own node_modules/.bin/tsc) and no
    further fix pass (Kiro, with the build's trust, in the folder). The
    build then stops before v0 with the ownership error."""
    state = AppState()
    folder = env['projects'] / 'my-app'
    aside = env['root'] / 'moved-aside'
    monkeypatch.setattr(kiro_integration, '_run_build_reflection', REAL_BUILD_REFLECTION)

    validations: list = []

    def validate(params):
        validations.append(params.project_path)
        issue = CriticIssue(file='src/App.tsx', line=1, severity='error', category='typescript',
                            message='still broken')
        return CriticVerdict(status='fail', issues=[issue], summary='1 error', checks_run=[],
                             timestamp='t', iteration_number=params.iteration)

    monkeypatch.setattr(code_validator.reflection, 'run_code_validation', validate)

    kiro_runs: list = []

    def kiro(prompt, cwd, app_state=None, **kw):
        kiro_runs.append((cwd, (kw.get('settings') or {}).get('tool_trust')))
        if len(kiro_runs) == 1:
            yield '[tool] Creating src/App.tsx'  # the build writes, so reflection runs
            return
        if len(kiro_runs) == 2:
            _replace_outside_the_app(folder, aside)  # during fix pass 1
        yield 'fixed.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)

    events = _build(state, GRANT)

    assert 'removed or replaced' in events[-1].get('error', '')
    assert len(validations) == 1, 'no validation ran in the replacement'
    assert kiro_runs == [(str(folder), 'all_tools')] * 2, 'the build and fix pass 1 only'
    assert not any(e.get('status') in ('version', 'complete') for e in events)
    assert sorted(p.name for p in folder.iterdir()) == ['marker.txt']
    assert env['versions'] == []
    assert (aside / 'package.json').is_file()


@pytest.mark.parametrize('ending', ['error', 'cancel'])
def test_cleanup_after_an_outside_replacement_leaves_the_replacement(env, ending):
    state = AppState()
    folder = env['projects'] / 'my-app'

    def replace_then_fail():
        _replace_outside_the_app(folder, env['root'] / 'moved-aside')
        if ending == 'error':
            raise RuntimeError('reflection failed')

    env['hooks']['during_kiro'] = replace_then_fail
    gen = kiro_integration.build_project_stream({'name': 'My App'}, state)()
    if ending == 'error':
        events = _events(list(gen))
        assert events[-1] == {'error': kiro_integration.BUILD_FAILED_MESSAGE}
    else:
        for chunk in gen:
            if 'thinking...' in chunk:
                break
        next(gen)  # the hook replaces the folder
        gen.close()  # Cancel build

    assert sorted(p.name for p in folder.iterdir()) == ['marker.txt']
    assert state.get_project('my-app') is None
    assert project_catalog.get('my-app') is None


@pytest.mark.parametrize('when', ['after_version', 'cancel_during_restart'])
def test_a_saved_build_neither_adopts_nor_deletes_a_folder_replaced_outside_the_app(env, monkeypatch, when):
    """v0 is saved, so cleanup keeps the project, but the folder now at its
    path is someone else's: it is not deleted, nothing is written into it,
    no preview starts in it, and it does not inherit the build's state entry
    (its Kiro session) or its grant. The saved project's record keeps the
    grant for the folder it was chosen for."""
    state = AppState()
    folder = env['projects'] / 'my-app'
    aside = env['root'] / 'moved-aside'
    restarts: list = []

    def restart(project, project_path, log_tag, **_callbacks):
        restarts.append(project_path)
        if when == 'cancel_during_restart':
            _replace_outside_the_app(folder, aside)
        yield 'data: {"status": "restarting"}\n\n'

    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', restart)
    gen = kiro_integration.build_project_stream(
        {'name': 'My App', 'requirements': 'an app', 'settings': GRANT}, state)()
    events = []
    for chunk in gen:
        events.extend(_events([chunk]))
        if events[-1].get('status') == 'version' and when == 'after_version':
            _replace_outside_the_app(folder, aside)
        if events[-1].get('status') == 'restarting':
            gen.close()  # Cancel build, after v0
            break
    else:
        gen.close()

    assert any(e.get('status') == 'version' for e in events)
    assert not any(e.get('status') == 'complete' for e in events)
    if when == 'after_version':
        assert 'removed or replaced' in events[-1].get('error', '')
        assert restarts == []  # no preview started in the replacement
    # The replacement is untouched and kept.
    assert sorted(p.name for p in folder.iterdir()) == ['marker.txt']
    # The saved project (v0) went with the folder that was moved away.
    assert len(env['versions']) == 1
    assert (aside / 'package.json').is_file() and (aside / '.history').is_dir()
    # Not adopted: the build's entry is not left describing the replacement.
    assert state.get_project('my-app') is None
    assert _trust_after_restart('my-app') == DEFAULT
    # The saved project's record still holds its grant for its own folder.
    shutil.rmtree(folder)
    shutil.move(str(aside), str(folder))
    assert _trust_after_restart('my-app') == GRANTED


def test_cleanup_still_removes_the_builds_own_partial_folder(env):
    state = AppState()

    def fail():
        raise RuntimeError('reflection failed')

    env['hooks']['during_reflection'] = fail

    assert _build(state)[-1] == {'error': kiro_integration.BUILD_FAILED_MESSAGE}
    assert not (env['projects'] / 'my-app').exists()
    assert project_catalog.get('my-app') is None


# --- the identity itself ----------------------------------------------------

def test_directory_identity_follows_a_link_and_is_unknown_for_anything_else(tmp_path):
    folder = tmp_path / 'folder'
    folder.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(folder)
    (tmp_path / 'file').write_text('x', encoding='utf-8')

    identity = project_catalog.directory_identity(folder)
    assert identity == [os.stat(folder).st_dev, os.stat(folder).st_ino]
    assert project_catalog.directory_identity(link) == identity
    assert project_catalog.directory_identity(tmp_path / 'file') is None
    assert project_catalog.directory_identity(tmp_path / 'missing') is None
    assert project_catalog.same_directory(identity, link)
    assert not project_catalog.same_directory(None, folder)
    assert not project_catalog.same_directory(identity, tmp_path / 'missing')


def test_records_carry_the_identity_through_update_and_move(tmp_path):
    folder = tmp_path / 'folder'
    folder.mkdir()
    identity = project_catalog.directory_identity(folder)

    created = project_catalog.create('old', tool_trust='all_tools', dir_identity=identity)
    assert created['dir_identity'] == identity
    assert project_catalog.update('old', agent='builder')['dir_identity'] == identity
    project_catalog.move('old', 'new')
    record = project_catalog.get('new')
    assert record is not None and record['dir_identity'] == identity
    assert project_catalog.update('new', dir_identity=None)['dir_identity'] is None
