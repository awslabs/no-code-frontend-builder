# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which project folder the program-launching routes may hand to Kiro.

Open in Kiro IDE, handoff and design critique start Kiro IDE or kiro-cli in
an existing project's folder. That folder must be an authorized project
root (``project_files.authorized_project_root``): a registered entry's
path, a linked import registered in the catalog (warm or after a restart),
or an ordinary folder listed directly under the projects folder. Anything
else is "Project not found" and nothing is started, read or written.

Driven through the Flask test client with a temporary home, projects folder,
settings file and catalog. No program is started: ``Popen`` and
``run_kiro_stream`` are replaced by recorders. Links are ordinary directory
symlinks between temporary folders.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

import app
import export_service
import kiro_ide
import kiro_integration
import project_catalog
import project_files
import project_service
import settings_service
from state import AppState


def _events(response):
    assert response.status_code == 200, response.get_data(as_text=True)
    return [json.loads(line.removeprefix('data: ')) for line in
            response.get_data(as_text=True).splitlines() if line.startswith('data: ')]


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f'directory symlinks unavailable: {e}')


def _frontend_folder(parent: Path, name: str) -> Path:
    folder = parent / name
    folder.mkdir(parents=True)
    (folder / 'package.json').write_text(json.dumps({'name': name, 'scripts': {'dev': 'vite'}}),
                                         encoding='utf-8')
    return folder


def _tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*'))


class IdeRecorder:
    """Stands in for ``subprocess.Popen`` in export_service."""

    def __init__(self):
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        return self


class CliRecorder:
    """Stands in for ``kiro_integration.run_kiro_stream``; records each cwd."""

    def __init__(self):
        self.cwds = []

    def __call__(self, prompt, cwd, *args, **kwargs):
        self.cwds.append(cwd)
        yield '# Project Handoff - shop'
        yield ''
        yield 'A small shop front.'


@pytest.fixture
def roots(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / '.kiro').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('KIRO_HOME', str(home / '.kiro'))
    data = tmp_path / 'App Data'
    projects = data / 'projects'
    projects.mkdir(parents=True)
    for mod in (project_files, project_service, export_service, kiro_integration):
        monkeypatch.setattr(mod, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_service, 'DATA_DIR', data)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    outside = tmp_path / 'Work Folder'
    outside.mkdir()
    return {'projects': projects, 'outside': outside}


@pytest.fixture
def launchers(monkeypatch):
    saved = kiro_ide._cache
    kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': ['/usr/local/bin/kiro']}
    ide, cli = IdeRecorder(), CliRecorder()
    monkeypatch.setattr(export_service.subprocess, 'Popen', ide)
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', cli)
    yield ide, cli
    kiro_ide._cache = saved


def _launch_all(client, project_id):
    ide = client.post(f'/api/projects/{project_id}/open-in-kiro')
    handoff = _events(client.post(f'/api/projects/{project_id}/generate-handoff'))
    critique = _events(client.post(f'/api/projects/{project_id}/design-critique'))
    return ide, handoff, critique


def _assert_launched_at(client, launchers, project_id, folder: Path):
    ide_calls, cli = launchers
    ide, handoff, _critique = _launch_all(client, project_id)
    assert ide.status_code == 200, ide.get_json()
    assert ide.get_json() == {'status': 'ok', 'path': str(folder.resolve())}
    assert ide_calls.calls == [['/usr/local/bin/kiro', str(folder.resolve())]]
    assert [Path(cwd).resolve() for cwd in cli.cwds] == [folder.resolve()] * 2
    assert handoff[-1]['status'] == 'complete'
    assert (folder / 'HANDOFF.md').is_file()


def _assert_refused(client, launchers, project_id):
    ide_calls, cli = launchers
    ide, handoff, critique = _launch_all(client, project_id)
    assert ide.status_code == 404
    assert ide.get_json() == {'error': 'Project not found'}
    assert handoff == [{'error': 'Project not found'}]
    assert critique == [{'error': 'Project not found'}]
    assert ide_calls.calls == []
    assert cli.cwds == []


def _import(client, source: Path, name: str, copy: bool) -> str:
    r = client.post('/api/projects/import', json={'path': str(source), 'name': name, 'copy': copy})
    assert r.status_code == 200, r.get_json()
    return r.get_json()['project_id']


# ---------------------------------------------------------------------------
# Authorized roots
# ---------------------------------------------------------------------------

class TestAuthorizedRoots:
    def test_registered_folder_outside_the_projects_folder(self, client, fresh_app_state, roots,
                                                           launchers):
        folder = _frontend_folder(roots['outside'], "Ana's Shop (v2)")
        fresh_app_state.set_project('anas-shop', {'id': 'anas-shop', 'name': 'anas-shop',
                                                  'path': str(folder), 'status': 'built'})
        _assert_launched_at(client, launchers, 'anas-shop', folder)

    def test_linked_import(self, client, roots, launchers):
        source = _frontend_folder(roots['outside'], 'R&D Shop')
        project_id = _import(client, source, 'RnD Shop', copy=False)
        _assert_launched_at(client, launchers, project_id, source)

    @pytest.mark.parametrize('listed', [False, True], ids=['unlisted', 'listed'])
    def test_linked_import_after_a_restart(self, client, roots, launchers, monkeypatch, listed):
        source = _frontend_folder(roots['outside'], 'R&D Shop')
        project_id = _import(client, source, 'RnD Shop', copy=False)
        monkeypatch.setattr(app, 'app_state', AppState())
        if listed:
            assert project_id in {p['id'] for p in client.get('/api/projects').get_json()}
            entry = app.app_state.get_project(project_id)
            assert entry is not None and entry['path'] == str(roots['projects'] / project_id)
        _assert_launched_at(client, launchers, project_id, source)

    def test_linked_import_with_its_recorded_identity(self, client, roots, launchers, monkeypatch):
        source = _frontend_folder(roots['outside'], 'shop')
        project_id = _import(client, source, 'Shop', copy=False)
        project_catalog.update(project_id, dir_identity=project_catalog.directory_identity(source))
        monkeypatch.setattr(app, 'app_state', AppState())
        _assert_launched_at(client, launchers, project_id, source)

    def test_ordinary_legacy_folder_under_the_projects_folder(self, client, roots, launchers):
        folder = _frontend_folder(roots['projects'], 'old-shop')
        _assert_launched_at(client, launchers, 'old-shop', folder)
        # Found, not registered: the lookup adds nothing to the app state.
        assert app.app_state.get_project('old-shop') is None

    def test_registered_entry_is_not_looked_up_on_disk(self, client, fresh_app_state, roots,
                                                       launchers, monkeypatch):
        folder = _frontend_folder(roots['projects'], 'shop')
        fresh_app_state.set_project('shop', {'id': 'shop', 'name': 'shop', 'path': str(folder),
                                             'status': 'built'})
        listings = []
        def record_lookup(*args):
            listings.append(args)
            return None

        monkeypatch.setattr(project_files, '_managed_dir_entry', record_lookup)
        _assert_launched_at(client, launchers, 'shop', folder)
        assert listings == []


# ---------------------------------------------------------------------------
# Refused roots
# ---------------------------------------------------------------------------

class TestRefusedRoots:
    def test_missing_project(self, client, roots, launchers):
        _assert_refused(client, launchers, 'no-such-project')

    def test_id_must_match_the_folder_name_exactly(self, client, roots, launchers):
        _frontend_folder(roots['projects'], 'old-shop')
        _assert_refused(client, launchers, 'Old-Shop')

    def test_file_under_the_projects_folder(self, client, roots, launchers):
        (roots['projects'] / 'notes').write_text('not a project', encoding='utf-8')
        _assert_refused(client, launchers, 'notes')
        assert (roots['projects'] / 'notes').read_text(encoding='utf-8') == 'not a project'

    def test_registered_path_that_is_a_file(self, client, fresh_app_state, roots, launchers):
        file = roots['outside'] / 'notes.txt'
        file.write_text('not a project', encoding='utf-8')
        fresh_app_state.set_project('notes', {'id': 'notes', 'path': str(file), 'status': 'built'})
        _assert_refused(client, launchers, 'notes')

    @pytest.mark.parametrize('registered', [False, True], ids=['unregistered', 'cold-entry'])
    def test_link_without_a_catalog_record(self, client, fresh_app_state, roots, launchers, registered):
        target = _frontend_folder(roots['outside'], 'elsewhere')
        before = _tree(target)
        _link(roots['projects'] / 'stray', target)
        if registered:
            fresh_app_state.set_project('stray', {'id': 'stray', 'name': 'stray',
                                                  'path': str(roots['projects'] / 'stray'),
                                                  'status': 'built'})
        _assert_refused(client, launchers, 'stray')
        assert _tree(target) == before

    def test_listing_or_requesting_a_recordless_link_does_not_adopt_it(self, client, roots,
                                                                        launchers, monkeypatch):
        target = _frontend_folder(roots['outside'], 'unregistered')
        _link(roots['projects'] / 'stray', target)
        before = _tree(target)
        monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', roots['projects'])
        monkeypatch.setattr(app, '_kiro_auth_gate', lambda: None)
        assert 'stray' not in {p['id'] for p in client.get('/api/projects').get_json()}
        assert app.app_state.get_project('stray') is None
        for endpoint in ('ask', 'chat', 'generate-spec'):
            assert client.post(f'/api/projects/stray/{endpoint}', json={'message': 'Describe the shop'}).status_code == 404
        assert client.get('/api/projects/stray/design-critique').status_code == 404
        assert _tree(target) == before

    @pytest.mark.parametrize('restarted', [False, True], ids=['warm', 'cold'])
    def test_dangling_linked_import(self, client, roots, launchers, monkeypatch, restarted):
        source = _frontend_folder(roots['outside'], 'shop')
        project_id = _import(client, source, 'Shop', copy=False)
        shutil.rmtree(source)
        if restarted:
            monkeypatch.setattr(app, 'app_state', AppState())
        _assert_refused(client, launchers, project_id)
        assert not source.exists()

    def test_linked_import_pointed_elsewhere_after_its_trust_was_chosen(self, client, roots,
                                                                        launchers, monkeypatch):
        source = _frontend_folder(roots['outside'], 'shop')
        other = _frontend_folder(roots['outside'], 'other')
        before = _tree(other)
        manifest = (other / 'package.json').read_bytes()
        project_id = _import(client, source, 'Shop', copy=False)
        slot = roots['projects'] / project_id
        slot.unlink()
        _link(slot, other)
        monkeypatch.setattr(app, 'app_state', AppState())
        monkeypatch.setattr(app, '_kiro_auth_gate', lambda: None)
        assert project_id in {p['id'] for p in client.get('/api/projects').get_json()}
        assert client.get(f'/api/projects/{project_id}').get_json()['id'] == project_id
        for endpoint in ('ask', 'chat', 'generate-spec'):
            response = client.post(f'/api/projects/{project_id}/{endpoint}', json={'message': 'Describe the shop'})
            assert response.status_code == 404
        _assert_refused(client, launchers, project_id)
        assert _tree(other) == before
        assert (other / 'package.json').read_bytes() == manifest

    @pytest.mark.parametrize('registered', [False, True], ids=['unlisted', 'cold-entry'])
    def test_built_project_folder_replaced_by_a_link(self, client, fresh_app_state, roots,
                                                     launchers, registered):
        slot = _frontend_folder(roots['projects'], 'shop')
        project_catalog.create('shop', tool_trust='files_and_shell',
                               dir_identity=project_catalog.directory_identity(slot))
        shutil.rmtree(slot)
        target = _frontend_folder(roots['outside'], 'elsewhere')
        before = _tree(target)
        _link(slot, target)
        if registered:
            fresh_app_state.set_project('shop', {'id': 'shop', 'name': 'shop', 'path': str(slot),
                                                 'status': 'built'})
        _assert_refused(client, launchers, 'shop')
        assert _tree(target) == before

    def test_copied_import_folder_replaced_by_a_link(self, client, roots, launchers):
        source = _frontend_folder(roots['outside'], 'shop')
        project_id = _import(client, source, 'Shop', copy=True)
        slot = roots['projects'] / project_id
        entry = app.app_state.get_project(project_id)
        assert entry is not None and entry['is_symlink'] is False
        shutil.rmtree(slot)
        target = _frontend_folder(roots['outside'], 'elsewhere')
        before = _tree(target)
        _link(slot, target)
        _assert_refused(client, launchers, project_id)
        assert _tree(target) == before

    def test_registered_source_replaced_by_a_link(self, client, roots, launchers):
        source = _frontend_folder(roots['outside'], 'shop')
        project_id = _import(client, source, 'Shop', copy=False)
        other = _frontend_folder(roots['outside'], 'other')
        before = _tree(other)
        shutil.rmtree(source)
        _link(source, other)
        _assert_refused(client, launchers, project_id)
        assert _tree(other) == before

    def test_link_registered_outside_the_projects_folder(self, client, fresh_app_state, roots,
                                                         launchers):
        target = _frontend_folder(roots['outside'], 'elsewhere')
        before = _tree(target)
        link = roots['outside'] / 'shop'
        _link(link, target)
        project_catalog.create('shop', tool_trust='files_and_shell')
        fresh_app_state.set_project('shop', {'id': 'shop', 'path': str(link), 'status': 'built'})
        _assert_refused(client, launchers, 'shop')
        assert _tree(target) == before


def test_lookup_helper_reads_a_patched_projects_folder_at_call_time(tmp_path, monkeypatch):
    """Callers that keep their own PROJECTS_DIR (export_service) pass it in;
    the default follows ``project_files.PROJECTS_DIR`` as patched."""
    first, second = tmp_path / 'first', tmp_path / 'second'
    (first / 'shop').mkdir(parents=True)
    second.mkdir()
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', second)
    assert project_files.authorized_project_root('shop') is None
    assert project_files.authorized_project_root('shop', projects_dir=first) == first / 'shop'
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', first)
    assert project_files.authorized_project_root('shop') == Path(os.path.join(first, 'shop'))
