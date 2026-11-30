# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Project content routes use the authorized directory or refuse without side effects."""

import json
import os
from pathlib import Path
import pytest
import app
import architecture_service
import design_system_service
import export_service
import kiro_ide
import kiro_integration
import process_manager
import project_catalog
import project_files
import project_service
import settings_service
import snapshot_service
import version_preview_service
from state import AppState

CONSUMERS = (
    'architecture_service', 'code_view_service', 'component_service', 'design_critique_service',
    'design_system_service', 'diff_service', 'export_service', 'kiro_integration', 'kiro_output',
    'mock_data_service', 'process_manager', 'project_service', 'reference_image_service',
    'route_parser_service', 'screenshot_service', 'settings_service', 'snapshot_service',
    'source_edit_service', 'transcript_service',
)

TS = '20260101_120000'

SHOT = 'screenshot_manual_20260101_120000_000000.png'

CONTENT_ROUTES: list[tuple[str, str, dict | None]] = [
    ('GET', 'settings', None),
    ('PUT', 'settings', {'theme_mode': 'light'}),
    ('POST', 'rename', {'name': 'Other Shop'}),
    ('POST', 'duplicate', {}),
    ('POST', 'design-systems/save-as', {'name': 'From the shop'}),
    ('POST', 'start', None),
    ('POST', 'start-legacy', None),
    ('POST', 'open-in-kiro', None),
    ('GET', f'screenshots/{SHOT}', None),
    ('POST', 'screenshots/bulk', {'items': []}),
    ('POST', 'exports', {'filename': 'deck.pdf', 'data': ''}),
    ('GET', 'export-zip', None),
    ('GET', 'design-critique', None),
    ('GET', 'history', None),
    ('POST', f'history/{TS}/restore', None),
    ('POST', f'history/{TS}/preview', None),
    ('GET', f'history/{TS}/diff', None),
    ('DELETE', f'history/{TS}', None),
    ('GET', 'transcript', None),
    ('POST', 'screenshot', {'image': ''}),
    ('GET', 'screenshots', None),
    ('DELETE', 'screenshots', None),
    ('GET', 'screenshots-zip', None),
    ('POST', 'reference-images', {'image': '', 'description': ''}),
    ('GET', 'reference-images', None),
    ('DELETE', 'reference-images/ref_1.png', None),
    ('POST', 'chat', {'message': 'Make the header blue'}),
    ('POST', 'ask', {'message': 'What does this page do?'}),
    ('POST', 'generate-spec', {}),
    ('POST', 'architecture/generate', {}),
    ('GET', 'routes', None),
    ('GET', 'navigation-map', None),
    ('GET', 'components', None),
    ('GET', 'mock-data', None),
    ('GET', 'mock-data/find?text=Ana', None),
    ('GET', 'mock-data/items.json', None),
    ('PUT', 'mock-data/items.json', {'data': []}),
    ('GET', 'files', None),
    ('GET', 'files/src/App.tsx', None),
    ('GET', 'source/context?file=src/App.tsx&line=1', None),
    ('POST', 'source/text', {'loc': 'src/App.tsx:1:1', 'kind': 'children', 'old': 'Hi', 'new': 'Hello'}),
]

SSE_ROUTES = ['generate-handoff', 'design-critique']


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f'directory symlinks unavailable: {e}')


def _frontend_folder(parent: Path, name: str) -> Path:
    folder = parent / name
    (folder / 'src').mkdir(parents=True)
    (folder / 'data').mkdir()
    (folder / 'package.json').write_text(json.dumps({'name': name, 'scripts': {'dev': 'vite'}}),
                                         encoding='utf-8')
    (folder / 'src' / 'App.tsx').write_text(f'export default () => <p>{name}</p>\n', encoding='utf-8')
    (folder / 'data' / 'items.json').write_text('[{"name": "Ana"}]\n', encoding='utf-8')
    return folder


def _contents(root: Path) -> dict:
    """Every entry below ``root`` with its bytes (None for a folder)."""
    return {p.relative_to(root).as_posix(): (None if p.is_dir() else p.read_bytes())
            for p in sorted(root.rglob('*'))}


def _events(response):
    assert response.status_code == 200, response.get_data(as_text=True)
    return [json.loads(line.removeprefix('data: ')) for line in
            response.get_data(as_text=True).splitlines() if line.startswith('data: ')]


def _call(client, method, project_id, path, body):
    return client.open(f'/api/projects/{project_id}/{path}', method=method, json=body)


class Recorder:
    """Records each call; returns ``result`` (or yields ``lines``)."""

    def __init__(self, result=None, lines=None):
        self.calls: list = []
        self.result, self.lines = result, lines

    def __call__(self, *args, **kwargs):
        self.calls.append(args)
        if self.lines is not None:
            return iter(self.lines)
        return self.result


@pytest.fixture
def roots(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / '.kiro').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('KIRO_HOME', str(home / '.kiro'))
    data = tmp_path / 'App Data'
    projects = data / 'projects'
    projects.mkdir(parents=True)
    for mod in (project_files, project_service, export_service, kiro_integration, process_manager):
        monkeypatch.setattr(mod, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_service, 'DATA_DIR', data)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', data / 'settings.json')
    monkeypatch.setattr(design_system_service, 'DESIGN_SYSTEMS_DIR', data / 'design-systems')
    outside = tmp_path / 'Work Folder'
    outside.mkdir()
    return {'projects': projects, 'outside': outside, 'data': data}


@pytest.fixture
def spies(monkeypatch):
    """Recorders for everything that would start a program or a server."""
    saved = kiro_ide._cache
    kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': ['/usr/local/bin/kiro']}
    recorders = {
        'ide': Recorder(result=object()),
        'kiro': Recorder(lines=['A small shop front.']),
        'start_with_config': Recorder(result={'port': 1, 'url': 'http://localhost:1', 'type': 'vite'}),
        'start_frontend': Recorder(result={'port': 1, 'url': 'http://localhost:1', 'type': 'vite'}),
        'preview_launch': Recorder(result=(None, 1)),
        'plugins': Recorder(),
        'baseline': Recorder(),
    }
    monkeypatch.setattr(export_service.subprocess, 'Popen', recorders['ide'])
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', recorders['kiro'])
    monkeypatch.setattr(architecture_service, 'run_kiro_stream', recorders['kiro'])
    monkeypatch.setattr(process_manager, 'start_with_config', recorders['start_with_config'])
    monkeypatch.setattr(process_manager, 'start_frontend_project', recorders['start_frontend'])
    monkeypatch.setattr(version_preview_service, '_launch', recorders['preview_launch'])
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', recorders['plugins'])
    monkeypatch.setattr(snapshot_service, 'ensure_baseline_version', recorders['baseline'])
    monkeypatch.setattr(app, '_kiro_auth_gate', lambda: None)
    yield recorders
    kiro_ide._cache = saved


def _nothing_started(spies):
    return {name: rec.calls for name, rec in spies.items() if rec.calls} == {}


def _started_in(spies) -> list[Path]:
    """The root each dev-server start was dispatched with."""
    calls = spies['start_with_config'].calls + spies['start_frontend'].calls
    return [Path(args[1]) for args in calls]


def _import(client, source: Path, copy: bool, name: str = 'Shop') -> str:
    r = client.post('/api/projects/import', json={'path': str(source), 'name': name, 'copy': copy})
    assert r.status_code == 200, r.get_json()
    return r.get_json()['project_id']


def _restart(monkeypatch) -> AppState:
    fresh = AppState()
    monkeypatch.setattr(app, 'app_state', fresh)
    return fresh


def _install_decision(monkeypatch, decision):
    for name in CONSUMERS:
        monkeypatch.setattr(f'{name}.authorized_project_root', decision)


def test_every_content_route_consults_the_shared_decision(client, fresh_app_state, roots, spies,
                                                          monkeypatch):
    """With a decision that refuses, every content route is "Project not
    found" for an ordinary registered project, asks the decision, and
    neither writes nor starts anything."""
    folder = _frontend_folder(roots['projects'], 'shop')
    fresh_app_state.set_project('shop', {'id': 'shop', 'name': 'shop', 'path': str(folder),
                                         'status': 'built'})
    # The same project is usable with the real decision.
    for path in ('settings', 'files', 'history', 'export-zip', 'mock-data'):
        assert client.get(f'/api/projects/shop/{path}').status_code == 200, path
    before = _contents(roots['data'])
    asked: list = []

    def refuse(project_id, project=None, **kwargs):
        asked.append(project_id)
        return None

    _install_decision(monkeypatch, refuse)
    for method, path, body in CONTENT_ROUTES:
        asked.clear()
        response = _call(client, method, 'shop', path, body)
        assert response.status_code == 404, (method, path, response.get_data(as_text=True))
        assert asked, f'{method} {path} did not consult the decision'
    for path in SSE_ROUTES:
        asked.clear()
        assert _events(client.post(f'/api/projects/shop/{path}')) == [{'error': 'Project not found'}]
        assert asked, path
    asked.clear()
    assert client.get('/api/projects/shop/architecture').get_json() == {'content': None}
    assert asked

    assert _contents(roots['data']) == before
    assert _nothing_started(spies)


def test_routes_use_the_root_the_decision_returns(client, fresh_app_state, roots, spies, monkeypatch):
    """The registered entry names one folder and the decision another: the
    routes read, write and start in the decision's folder only."""
    decided = _frontend_folder(roots['projects'], 'shop')
    registered = _frontend_folder(roots['outside'], 'registered')
    before = _contents(registered)
    fresh_app_state.set_project('shop', {'id': 'shop', 'name': 'shop', 'path': str(registered),
                                         'status': 'built'})
    _install_decision(monkeypatch, lambda project_id, project=None, **kwargs: decided)

    assert client.put('/api/projects/shop/settings', json={'theme_mode': 'light'}).status_code == 200
    assert json.loads((decided / 'ncfb' / 'project.json').read_text(encoding='utf-8'))['theme_mode'] == 'light'
    code = client.get('/api/projects/shop/files/src/App.tsx').get_json()
    assert '<p>shop</p>' in code['content']
    assert client.post('/api/projects/shop/start').status_code == 200
    assert _started_in(spies) == [decided]
    chat = client.post('/api/projects/shop/chat', json={'message': 'Make the header blue'})
    assert chat.status_code == 200
    chat.get_data()
    assert [Path(args[1]) for args in spies['kiro'].calls] == [decided]

    assert _contents(registered) == before


@pytest.mark.parametrize('restarted', [False, True], ids=['warm', 'after-restart'])
def test_a_linked_import_works_through_every_kind_of_route(client, roots, spies, monkeypatch, restarted):
    source = _frontend_folder(roots['outside'], 'R&D Shop')
    project_id = _import(client, source, copy=False)
    record = project_catalog.get(project_id)
    assert record is not None and record['link'] == {
        'type': 'linked_import', 'target': os.path.realpath(source),
        'identity': project_catalog.directory_identity(source)}
    if restarted:
        _restart(monkeypatch)
        assert project_id in {p['id'] for p in client.get('/api/projects').get_json()}

    assert client.get(f'/api/projects/{project_id}/settings').status_code == 200
    assert client.put(f'/api/projects/{project_id}/settings', json={'theme_mode': 'light'}).status_code == 200
    assert (source / 'ncfb' / 'project.json').is_file()
    assert client.get(f'/api/projects/{project_id}/files/src/App.tsx').status_code == 200
    assert client.get(f'/api/projects/{project_id}/mock-data/items.json').get_json()['data'] == [{'name': 'Ana'}]
    assert client.get(f'/api/projects/{project_id}/history').status_code == 200
    assert client.get(f'/api/projects/{project_id}/export-zip').status_code == 200
    assert client.post(f'/api/projects/{project_id}/start').status_code == 200
    assert [p.resolve() for p in _started_in(spies)] == [source.resolve()]

    renamed = client.post(f'/api/projects/{project_id}/rename', json={'name': 'Renamed Shop'}).get_json()
    assert renamed['renamed'] is True
    new_id = renamed['project_id']
    assert (roots['projects'] / new_id).is_symlink()
    entry = app.app_state.get_project(new_id)
    assert entry is not None and entry['path'] == os.path.realpath(source)
    assert client.get(f'/api/projects/{new_id}/settings').status_code == 200
    copy = client.post(f'/api/projects/{new_id}/duplicate', json={}).get_json()
    copied = roots['projects'] / copy['project_id']
    assert copied.is_dir() and not copied.is_symlink() and (copied / 'src' / 'App.tsx').is_file()


@pytest.mark.parametrize('restarted', [False, True], ids=['warm', 'after-restart'])
def test_a_copied_import_and_a_legacy_folder_keep_working(client, roots, spies, monkeypatch, restarted):
    source = _frontend_folder(roots['outside'], 'shop')
    copied_id = _import(client, source, copy=True)
    legacy = _frontend_folder(roots['projects'], 'old-shop')
    if restarted:
        _restart(monkeypatch)

    for project_id, folder in ((copied_id, roots['projects'] / copied_id), ('old-shop', legacy)):
        assert client.get(f'/api/projects/{project_id}/settings').status_code == 200
        assert client.get(f'/api/projects/{project_id}/files/src/App.tsx').status_code == 200
        assert client.post(f'/api/projects/{project_id}/start').status_code == 200
        assert _started_in(spies)[-1].resolve() == folder.resolve()


def test_choosing_trust_keeps_the_adoption(client, roots, spies):
    source = _frontend_folder(roots['outside'], 'shop')
    project_id = _import(client, source, copy=False)
    adopted = (project_catalog.get(project_id) or {})['link']
    token = client.get(f'/api/projects/{project_id}/settings').get_json()['directory_token']

    response = client.put(f'/api/projects/{project_id}/settings',
                          json={'tool_trust': 'all_tools', 'directory_token': token})

    assert response.status_code == 200
    record = project_catalog.get(project_id)
    assert record is not None and record['tool_trust'] == 'all_tools' and record['link'] == adopted


@pytest.mark.parametrize('entry_point', ['settings', 'start', 'chat'])
def test_cold_registration_remembers_the_managed_slot(client, roots, spies, monkeypatch, entry_point):
    source = _frontend_folder(roots['outside'], 'shop')
    project_id = _import(client, source, copy=False)
    state = _restart(monkeypatch)
    url = f'/api/projects/{project_id}/{entry_point}'
    response = client.get(url) if entry_point == 'settings' else client.post(url, json={'message': 'Describe the page'})
    assert response.status_code == 200
    response.get_data()
    slot = roots['projects'] / project_id
    entry = state.get_project(project_id)
    assert entry is not None and Path(entry['path']) == slot
    assert project_files.authorized_project_root(project_id, entry) == source
    slot.unlink()
    project_catalog.remove(project_id)
    assert project_files.authorized_project_root(project_id, entry) is None


class _JunctionView:
    """Makes ``Path`` report ``slot`` as a junction rather than a symlink,
    as Windows does for a directory junction."""

    def __init__(self, monkeypatch, slot: Path):
        real_is_symlink = Path.is_symlink
        real_is_junction = getattr(Path, 'is_junction', None)

        def is_symlink(path):
            return False if os.path.abspath(path) == os.path.abspath(slot) else real_is_symlink(path)

        def is_junction(path):
            if os.path.abspath(path) == os.path.abspath(slot):
                return os.path.lexists(slot)
            return real_is_junction(path) if real_is_junction else False

        monkeypatch.setattr(Path, 'is_symlink', is_symlink)
        monkeypatch.setattr(Path, 'is_junction', is_junction, raising=False)


class _OsProxy:
    """``os`` for project_service, with ``unlink`` refusing ``slot`` the
    way Windows may for a junction, and ``rmdir`` recorded."""

    def __init__(self, slot: Path):
        self._slot = os.path.abspath(slot)
        self.rmdirs: list[str] = []

    def __getattr__(self, name):
        return getattr(os, name)

    def unlink(self, path, *args, **kwargs):
        if os.path.abspath(path) == self._slot:
            raise PermissionError(13, 'Access is denied', str(path))
        return os.unlink(path, *args, **kwargs)

    def rmdir(self, path, *args, **kwargs):
        self.rmdirs.append(os.path.abspath(path))
        if os.path.abspath(path) == self._slot:
            return os.unlink(path)  # what RemoveDirectoryW does to a junction
        return os.rmdir(path, *args, **kwargs)


@pytest.mark.parametrize('unlink_refused', [False, True], ids=['unlink', 'rmdir-fallback'])
def test_a_junction_slot_is_removed_as_an_entry_only(roots, monkeypatch, unlink_refused):
    target = _frontend_folder(roots['outside'], 'shop')
    os.chmod(target, 0o755)  # nosec B103 - fixture permissions under test
    slot = roots['projects'] / 'shop'
    _link(slot, target)
    project_catalog.create('shop', tool_trust='files_and_shell')
    before = _contents(target)
    walked: list = []
    monkeypatch.setattr(project_service, '_fix_permissions', lambda path: walked.append(path))
    monkeypatch.setattr(project_service.shutil, 'rmtree',
                        lambda path, *a, **k: walked.append(path))
    _JunctionView(monkeypatch, slot)
    proxy = _OsProxy(slot)
    if unlink_refused:
        monkeypatch.setattr(project_service, 'os', proxy)
    assert project_service._is_link(slot)

    assert project_service.delete_project('shop', AppState()) == {'status': 'deleted'}

    assert not os.path.lexists(slot)
    assert walked == []
    assert proxy.rmdirs == ([os.path.abspath(slot)] if unlink_refused else [])
    assert _contents(target) == before
    assert oct(os.stat(target).st_mode & 0o777) == oct(0o755)
    assert project_catalog.get('shop') is None
