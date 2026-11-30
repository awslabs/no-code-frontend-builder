# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The screenshot collection directory is checked against the project root.

List, ZIP export and Clear validate each screenshot relative to the
``screenshots`` directory; the directory itself must first be checked
against the project root, before anything probes, enumerates or changes it.

These tests use ordinary synthetic directories under ``tmp_path``. Where a
rejection is needed, ``validate_unlinked_project_path`` is replaced by a
fake that refuses the collection directory, and sentinels record any
existence probe, enumeration or file operation that follows.
"""

import base64
import io
import os
import zipfile
from pathlib import Path

import pytest

import project_files
import project_service
import screenshot_service
from errors import InvalidRequest, NotFound
from state import AppState

PNG_BYTES = b'\x89PNG\r\n\x1a\ncollection-guard'
JPEG_BYTES = b'\xff\xd8collection-guard'
LINK_ERROR = 'Screenshots directory is a link'
REAL_VALIDATE = screenshot_service.validate_unlinked_project_path


def _data_url(content_type, data):
    return f'data:{content_type};base64,' + base64.b64encode(data).decode('ascii')


PNG = _data_url('image/png', PNG_BYTES)
JPEG = _data_url('image/jpeg', JPEG_BYTES)


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default function App() { return null }')
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(project_path: Path) -> AppState:
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built'})
    return state


def _save(state, image=PNG):
    result = screenshot_service.save_screenshot(
        'proj', {'image': image, 'description': 'd', 'source': 'manual'}, state)
    assert result['status'] == 'saved'
    return result['screenshot']['filename']


def _list(state):
    return screenshot_service.list_screenshots('proj', state)


def _clear(state):
    return screenshot_service.delete_screenshots('proj', state)


def _zip(state):
    return screenshot_service.export_screenshots_zip('proj', state)


COLLECTION_OPERATIONS = pytest.mark.parametrize(
    'operation', [_list, _clear, _zip], ids=['list', 'clear', 'zip'])


def _reject_collection_dir(monkeypatch, project):
    """Make validation refuse ``project/screenshots``; record every call."""
    calls = []
    collection = project / 'screenshots'

    def fake_validate(path, project_path):
        calls.append((Path(path), Path(project_path)))
        if Path(path) == collection:
            return False
        return REAL_VALIDATE(path, project_path)

    monkeypatch.setattr(screenshot_service, 'validate_unlinked_project_path', fake_validate)
    return calls


def _install_sentinels(monkeypatch, collection):
    """Record (and fail) any probe, enumeration or change under ``collection``."""
    touched = []

    def inside(path):
        path = Path(path)
        return path == collection or collection in path.parents

    def guard(name):
        original = getattr(Path, name)

        def wrapper(self, *args, **kwargs):
            if inside(self):
                touched.append((name, self))
                raise AssertionError(f'{name} reached {self}')
            return original(self, *args, **kwargs)
        monkeypatch.setattr(Path, name, wrapper)

    for name in ('exists', 'is_dir', 'is_file', 'glob', 'iterdir', 'mkdir', 'unlink',
                 'write_bytes', 'read_bytes'):
        guard(name)

    def forbidden(name):
        def sentinel(*args, **kwargs):
            touched.append((name, args))
            raise AssertionError(f'{name} was invoked')
        return sentinel

    monkeypatch.setattr(screenshot_service, '_screenshot_files', forbidden('_screenshot_files'))
    monkeypatch.setattr(screenshot_service.os, 'chmod', forbidden('chmod'))
    monkeypatch.setattr(screenshot_service.zipfile, 'ZipFile', forbidden('ZipFile'))
    return touched


# --- the guard itself --------------------------------------------------------

def test_guard_accepts_a_missing_or_ordinary_collection_dir(project):
    assert screenshot_service._screenshots_dir(project) == project / 'screenshots'
    assert not os.path.lexists(project / 'screenshots')

    (project / 'screenshots').mkdir()
    assert screenshot_service._screenshots_dir(project) == project / 'screenshots'


def test_guard_raises_the_api_error_when_validation_rejects(project, monkeypatch):
    calls = _reject_collection_dir(monkeypatch, project)

    with pytest.raises(InvalidRequest) as excinfo:
        screenshot_service._screenshots_dir(project)

    assert excinfo.value.to_response() == ({'error': LINK_ERROR}, 400)
    assert calls == [(project / 'screenshots', project)]


# --- List, ZIP and Clear -----------------------------------------------------

@COLLECTION_OPERATIONS
def test_collection_dir_is_validated_against_the_root_before_it_is_probed(
        project, monkeypatch, operation):
    state = _state(project)
    _save(state)
    collection = project / 'screenshots'
    events: list[tuple[str, Path, Path | None]] = []

    def spy_validate(path, project_path):
        events.append(('validate', Path(path), Path(project_path)))
        return REAL_VALIDATE(path, project_path)

    original_exists = Path.exists

    def spy_exists(self, *args, **kwargs):
        if self == collection:
            events.append(('exists', self, None))
        return original_exists(self, *args, **kwargs)

    monkeypatch.setattr(screenshot_service, 'validate_unlinked_project_path', spy_validate)
    monkeypatch.setattr(Path, 'exists', spy_exists)

    operation(state)

    guard_check = ('validate', collection, project)
    probe = ('exists', collection, None)
    assert guard_check in events
    assert probe in events
    assert events.index(guard_check) < events.index(probe)


@COLLECTION_OPERATIONS
def test_rejected_collection_dir_is_never_probed_enumerated_or_changed(
        project, monkeypatch, operation):
    state = _state(project)
    filename = _save(state)
    collection = project / 'screenshots'
    calls = _reject_collection_dir(monkeypatch, project)
    touched = _install_sentinels(monkeypatch, collection)

    with pytest.raises(InvalidRequest) as excinfo:
        operation(state)

    assert excinfo.value.to_response() == ({'error': LINK_ERROR}, 400)
    assert (collection, project) in calls
    assert touched == []
    assert os.path.lexists(collection / filename)


@pytest.mark.parametrize('method, url', [
    ('get', '/api/projects/proj/screenshots'),
    ('delete', '/api/projects/proj/screenshots'),
    ('get', '/api/projects/proj/screenshots-zip'),
], ids=['list', 'clear', 'zip'])
def test_routes_answer_400_without_touching_a_rejected_collection_dir(
        project, monkeypatch, flask_app, method, url):
    import app as app_module

    state = _state(project)
    filename = _save(state)
    collection = project / 'screenshots'
    monkeypatch.setattr(app_module, 'app_state', state)
    _reject_collection_dir(monkeypatch, project)
    touched = _install_sentinels(monkeypatch, collection)

    with flask_app.test_client() as client:
        response = getattr(client, method)(url)

    assert response.status_code == 400
    assert response.get_json() == {'error': LINK_ERROR}
    assert touched == []
    assert os.path.lexists(collection / filename)


def test_missing_collection_keeps_its_responses(project):
    state = _state(project)

    assert _list(state) == {'screenshots': [], 'count': 0, 'manualCount': 0}
    assert _clear(state) == {'status': 'ok', 'deleted': 0}
    with pytest.raises(NotFound, match='No screenshots found'):
        _zip(state)
    assert not os.path.lexists(project / 'screenshots')


def test_empty_collection_keeps_its_responses(project):
    state = _state(project)
    (project / 'screenshots').mkdir()

    assert _list(state) == {'screenshots': [], 'count': 0, 'manualCount': 0}
    assert _clear(state) == {'status': 'ok', 'deleted': 0}
    with pytest.raises(NotFound, match='No screenshots found'):
        _zip(state)
    assert (project / 'screenshots').is_dir()


def test_ordinary_screenshots_are_listed_zipped_and_cleared(project):
    state = _state(project)
    names = {_save(state, PNG), _save(state, JPEG)}

    listed = _list(state)
    assert listed['count'] == 2
    assert {s['filename'] for s in listed['screenshots']} == names

    buffer, download_name = _zip(state)
    assert download_name == 'proj-mockups.zip'
    with zipfile.ZipFile(io.BytesIO(buffer.read())) as archive:
        assert sorted(archive.namelist()) == ['screen-1.png', 'screen-2.png']
        assert {archive.read(n) for n in archive.namelist()} == {PNG_BYTES, JPEG_BYTES}

    assert _clear(state) == {'status': 'ok', 'deleted': 2}
    assert list((project / 'screenshots').iterdir()) == []


def test_linked_leaves_are_still_filtered(project):
    state = _state(project)
    real = _save(state)
    collection = project / 'screenshots'
    # A server-shaped name that links to a sibling inside the same collection.
    (collection / 'screenshot_manual_20260101_000000_000000.png').symlink_to(collection / real)

    listed = _list(state)
    assert [s['filename'] for s in listed['screenshots']] == [real]

    buffer, _name = _zip(state)
    with zipfile.ZipFile(io.BytesIO(buffer.read())) as archive:
        assert archive.namelist() == ['screen-1.png']


def test_linked_import_root_keeps_working(tmp_path, monkeypatch):
    source = tmp_path / 'imported' / 'app'
    (source / 'src').mkdir(parents=True)
    (source / 'package.json').write_text('{"scripts":{"dev":"vite"}}', encoding='utf-8')
    managed = tmp_path / 'projects'
    managed.mkdir()
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', managed)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', managed)
    state = AppState()
    imported = project_service.import_project(
        {'path': str(source), 'name': 'proj', 'copy': False}, state)
    linked_root = managed / imported['project_id']
    assert linked_root.resolve() == source

    filename = _save(state)
    assert (source / 'screenshots' / filename).read_bytes() == PNG_BYTES

    assert screenshot_service._screenshots_dir(linked_root) == linked_root / 'screenshots'
    assert [s['filename'] for s in _list(state)['screenshots']] == [filename]
    buffer, _name = _zip(state)
    with zipfile.ZipFile(io.BytesIO(buffer.read())) as archive:
        assert archive.read('screen-1.png') == PNG_BYTES
    assert _clear(state) == {'status': 'ok', 'deleted': 1}
    assert list((source / 'screenshots').iterdir()) == []


# --- capture keeps its tuple contract ----------------------------------------

def test_capture_returns_the_error_tuple_without_creating_the_dir(project, monkeypatch):
    state = _state(project)
    _reject_collection_dir(monkeypatch, project)
    touched = _install_sentinels(monkeypatch, project / 'screenshots')

    result = screenshot_service.save_screenshot(
        'proj', {'image': PNG, 'description': 'd', 'source': 'manual'}, state)

    assert result == ({'error': LINK_ERROR}, 400)
    assert touched == []
    assert not os.path.lexists(project / 'screenshots')


def test_bulk_capture_records_the_rejection_per_item(project, monkeypatch):
    state = _state(project)
    _reject_collection_dir(monkeypatch, project)
    touched = _install_sentinels(monkeypatch, project / 'screenshots')

    result = screenshot_service.save_screenshots_bulk(
        'proj', {'items': [{'route': '/a', 'image': PNG}, {'route': '/b', 'image': PNG}]}, state)

    assert result == {'status': 'saved', 'saved': [], 'failures': [
        {'route': '/a', 'error': LINK_ERROR},
        {'route': '/b', 'error': LINK_ERROR},
    ]}
    assert touched == []
    assert not os.path.lexists(project / 'screenshots')


def test_capture_still_saves_into_an_ordinary_collection(project):
    state = _state(project)

    filename = _save(state, JPEG)

    assert filename.endswith('.jpg')
    assert (project / 'screenshots' / filename).read_bytes() == JPEG_BYTES
