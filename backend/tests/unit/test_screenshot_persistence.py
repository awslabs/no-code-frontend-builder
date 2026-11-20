# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for durable project screenshot storage."""

import base64
import io
import zipfile
from datetime import datetime

import export_service
import screenshot_service
from state import AppState
import project_files


PNG_BYTES = b'\x89PNG\r\n\x1a\nscreenshot-persistence'
JPEG_BYTES = b'\xff\xd8screenshot-persistence'


def _create_project(tmp_path, monkeypatch):
    project = tmp_path / 'example'
    project.mkdir()
    (project / 'src').mkdir()
    (project / 'src' / 'App.tsx').write_text('export default function App() { return null }')
    monkeypatch.setattr(export_service, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return project


def _screenshot_request():
    image = base64.b64encode(PNG_BYTES).decode('ascii')
    return {
        'image': f'data:image/png;base64,{image}',
        'description': 'Captured preview',
        'source': 'manual',
    }


def _jpeg_screenshot_request():
    image = base64.b64encode(JPEG_BYTES).decode('ascii')
    return {
        'image': f'data:image/jpeg;base64,{image}',
        'description': 'Uploaded screenshot',
        'source': 'manual',
    }


def test_screenshot_persists_after_app_state_is_recreated(tmp_path, monkeypatch):
    project = _create_project(tmp_path, monkeypatch)

    saved = screenshot_service.save_screenshot('example', _screenshot_request(), AppState())
    filename = saved['screenshot']['filename']

    assert (project / 'screenshots' / filename).read_bytes() == PNG_BYTES

    reopened = screenshot_service.list_screenshots('example', AppState())

    assert reopened['count'] == 1
    assert reopened['manualCount'] == 1
    assert reopened['screenshots'][0]['filename'] == filename


def test_screenshots_captured_in_the_same_instant_do_not_overwrite(tmp_path, monkeypatch):
    project = _create_project(tmp_path, monkeypatch)

    class FixedDatetime:
        @classmethod
        def now(cls):
            return datetime(2026, 9, 2, 12, 0, 0, 123456)

    monkeypatch.setattr(screenshot_service, 'datetime', FixedDatetime)

    first = screenshot_service.save_screenshot('example', _screenshot_request(), AppState())
    second = screenshot_service.save_screenshot('example', _screenshot_request(), AppState())

    filenames = {
        first['screenshot']['filename'],
        second['screenshot']['filename'],
    }
    assert len(filenames) == 2
    assert all((project / 'screenshots' / filename).read_bytes() == PNG_BYTES for filename in filenames)


def test_screenshots_use_the_dedicated_export_and_stay_out_of_source_zip(tmp_path, monkeypatch):
    _create_project(tmp_path, monkeypatch)
    screenshot_service.save_screenshot('example', _screenshot_request(), AppState())

    source_archive, _ = export_service.export_project_zip('example', AppState())
    screenshot_archive, _ = screenshot_service.export_screenshots_zip('example', AppState())

    with zipfile.ZipFile(io.BytesIO(source_archive.getvalue())) as source_zip:
        assert all(not name.startswith('screenshots/') for name in source_zip.namelist())

    with zipfile.ZipFile(io.BytesIO(screenshot_archive.getvalue())) as screenshots_zip:
        assert screenshots_zip.namelist() == ['screen-1.png']
        assert screenshots_zip.read('screen-1.png') == PNG_BYTES


def test_screenshot_rejects_invalid_or_oversized_image_data(tmp_path, monkeypatch):
    _create_project(tmp_path, monkeypatch)

    invalid = screenshot_service.save_screenshot('example', {
        'image': 'data:image/gif;base64,R0lGODlh',
        'source': 'manual',
    }, AppState())
    assert invalid[1] == 400

    monkeypatch.setattr(screenshot_service, 'MAX_SCREENSHOT_BYTES', len(PNG_BYTES) - 1)
    oversized = screenshot_service.save_screenshot('example', _screenshot_request(), AppState())
    assert oversized[1] == 413


def test_screenshot_preserves_supported_jpeg_uploads(tmp_path, monkeypatch):
    project = _create_project(tmp_path, monkeypatch)

    saved = screenshot_service.save_screenshot('example', _jpeg_screenshot_request(), AppState())
    filename = saved['screenshot']['filename']

    assert filename.endswith('.jpg')
    assert (project / 'screenshots' / filename).read_bytes() == JPEG_BYTES


def test_annotated_screenshot_keeps_original_name_with_marker(tmp_path, monkeypatch):
    project = _create_project(tmp_path, monkeypatch)
    state = AppState()
    state.set_project('example', {'id': 'example', 'path': str(project)})

    original = screenshot_service.save_screenshot('example', _screenshot_request(), state)['screenshot']['filename']

    annotated_req = {**_screenshot_request(), 'description': 'Annotated', 'annotates': original}
    first = screenshot_service.save_screenshot('example', annotated_req, state)['screenshot']['filename']
    assert first == original.replace('.png', '-annotated.png')

    # Annotating the annotated copy still derives from the original stem
    second = screenshot_service.save_screenshot('example', {**annotated_req, 'annotates': first}, state)['screenshot']['filename']
    assert second == original.replace('.png', '-annotated_2.png')

    # Both the clean original and the annotated copies are kept and exported
    assert (project / 'screenshots' / original).exists()
    listed = screenshot_service.list_screenshots('example', state)
    assert listed['manualCount'] == 3


def test_annotates_rejects_unknown_or_unsafe_references(tmp_path, monkeypatch):
    project = _create_project(tmp_path, monkeypatch)
    state = AppState()
    state.set_project('example', {'id': 'example', 'path': str(project)})
    (project / 'secret.png').write_bytes(PNG_BYTES)

    for bad in ('../secret.png', 'secret.png', 'anything.png', 'screenshot_manual_x.png', 42):
        result = screenshot_service.save_screenshot('example', {**_screenshot_request(), 'annotates': bad}, state)
        assert result == ({'error': 'Invalid screenshot reference'}, 400), bad

    missing = 'screenshot_manual_20260101_000000_000000.png'
    result = screenshot_service.save_screenshot('example', {**_screenshot_request(), 'annotates': missing}, state)
    assert result == ({'error': 'Referenced screenshot not found'}, 404)
    assert not (project / 'screenshots').exists() or not list((project / 'screenshots').iterdir())
