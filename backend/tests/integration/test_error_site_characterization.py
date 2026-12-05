# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Characterization of every ``return {'error': ...}, status`` site being migrated.

These tests pin the CURRENT behavior of the service modules that still report
failures as ``({'error': message}, status)`` tuples, before those sites are
converted to ``raise <ApiError subclass>``. Each test drives the real route
(no patching of the service under test) against a temporary project and
asserts the exact HTTP status and the exact JSON body. A site that cannot be
reached through its route is driven at the function level through
``_tuple_form``, which hands a raised ApiError back as the tuple it replaced,
so the same assertion is valid before and after the migration.

The suite is written per module so a module can be migrated and its tests
re-run in isolation. Anything marked ``xfail(strict=True)`` is a defect in the
current behavior recorded on purpose: the test states what the code should
do, the marker records what it does instead, and the marker must be removed
in the commit that fixes it.
"""

import errno
import json
import subprocess
from pathlib import Path

import pytest

import export_service
import kiro_ide
import kiro_integration
import mock_data_service
import process_manager
import project_files
import reference_image_service
import screenshot_service
import snapshot_service
import version_preview_service
from errors import APP_LOG_HINT, ApiError

TS = '20260101_000000_000000'
PNG_1X1 = (
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
)
PNG_DATA_URL = f'data:image/png;base64,{PNG_1X1}'


def _tuple_form(fn):
    """Call a service function; a raised ApiError comes back as its tuple."""
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return exc.to_response()
    return call


def _assert_error(response, status, message):
    __tracebackhide__ = True
    assert response.status_code == status, response.get_data(as_text=True)
    assert response.get_json() == {'error': message}


# Synthetic stand-ins for the detail a real OS or launcher failure carries:
# the error text and an absolute path. Neither may reach the client.
_RAW_DETAIL = 'SENTINEL-raw-os-detail'
_RAW_PATH = '/synthetic/sentinel/private-path'
_SYNTHETIC_LAUNCHER = '/synthetic/sentinel/kiro'


def _assert_no_raw_detail(response, project_root: Path):
    __tracebackhide__ = True
    text = response.get_data(as_text=True)
    for leaked in (_RAW_DETAIL, _RAW_PATH, _SYNTHETIC_LAUNCHER, 'Errno',
                   str(project_root), str(project_root.resolve())):
        assert leaked not in text, f'{leaked!r} reached the client: {text}'


def _fail_screenshot_writes(monkeypatch, fail_count=None):
    """Make writes of screenshot image files raise a synthetic ``OSError``.

    Only ``screenshots/screenshot_*`` targets fail, at most ``fail_count``
    times; every other write goes through. Returns the refused paths.
    """
    refused: list[Path] = []
    original = Path.write_bytes

    def write_bytes(self, data):
        if (self.parent.name == 'screenshots' and self.name.startswith('screenshot_')
                and (fail_count is None or len(refused) < fail_count)):
            refused.append(self)
            raise OSError(errno.ENOSPC, _RAW_DETAIL, _RAW_PATH)
        return original(self, data)

    monkeypatch.setattr(Path, 'write_bytes', write_bytes)
    return refused


@pytest.fixture
def project(tmp_path, monkeypatch, fresh_app_state):
    """A registered, built project at ``tmp_path/proj`` with ``src/``."""
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default function App() { return <div/> }\n')
    (root / 'package.json').write_text('{"name": "proj"}\n')
    for module in (project_files, kiro_integration, export_service, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', tmp_path)
    fresh_app_state.set_project('proj', {
        'id': 'proj', 'name': 'proj', 'path': str(root), 'status': 'built',
        'has_conversation': False,
    })
    return root


def _cut_version(root: Path, message='first', kind='build') -> dict:
    return snapshot_service.create_version(root, message, kind)


# =============================================================================
# starter_service.get_starter (1 site)
# =============================================================================

class TestStarterService:
    def test_invalid_starter_id(self, client):
        _assert_error(client.get('/api/starters/Not_Valid'), 400, 'Invalid starter id')

    def test_missing_starter_is_404(self, client):
        _assert_error(client.get('/api/starters/no-such-starter'), 404, 'Project not found')


# =============================================================================
# settings_service.update_project_settings (1 site)
# =============================================================================

class TestSettingsService:
    def test_invalid_settings(self, client, project):
        r = client.put('/api/projects/proj/settings', json={'model': 123})
        _assert_error(r, 400, 'model must be a string')


# =============================================================================
# code_view_service.get_project_file (2 sites)
# =============================================================================

class TestCodeViewService:
    def test_excluded_path_is_invalid(self, client, project):
        r = client.get('/api/projects/proj/files/node_modules/x.js')
        _assert_error(r, 400, 'Invalid file path')

    def test_missing_file(self, client, project):
        r = client.get('/api/projects/proj/files/src/Missing.tsx')
        _assert_error(r, 404, 'File not found')


# =============================================================================
# diff_service.get_snapshot_diff (2 sites)
# =============================================================================

class TestDiffService:
    def test_invalid_timestamp(self, client, project):
        r = client.get('/api/projects/proj/history/not-a-ts/diff')
        _assert_error(r, 400, 'Invalid snapshot timestamp')

    def test_version_not_found(self, client, project):
        r = client.get(f'/api/projects/proj/history/{TS}/diff')
        _assert_error(r, 404, 'Version not found')


# =============================================================================
# reference_image_service.upload / delete (3 sites)
# =============================================================================

class TestReferenceImageService:
    def test_upload_without_image(self, client, project):
        r = client.post('/api/projects/proj/reference-images', json={'image': '', 'description': 'x'})
        _assert_error(r, 400, 'No image data provided')

    def test_upload_without_description(self, client, project):
        r = client.post('/api/projects/proj/reference-images', json={'image': PNG_DATA_URL})
        _assert_error(r, 400, 'A description is required for reference images')

    def test_upload_rejects_non_image_data_url(self, client, project):
        r = client.post('/api/projects/proj/reference-images',
                        json={'image': 'data:text/plain;base64,aGk=', 'description': 'x'})
        _assert_error(r, 400, 'Screenshot must be a PNG or JPEG data URL')

    def test_delete_rejects_traversal(self, client, project):
        r = client.delete('/api/projects/proj/reference-images/..evil.png')
        _assert_error(r, 400, 'Invalid filename')

    def test_delete_containment_check_at_function_level(self, project, fresh_app_state):
        # The route cannot carry a separator into <filename>; drive the
        # function to reach the containment branch with a name the first
        # check lets through but resolve() carries out of the refs dir.
        delete = _tuple_form(reference_image_service.delete_reference_image)
        refs = reference_image_service._refs_dir(project)
        refs.mkdir(parents=True, exist_ok=True)
        (refs / 'link.png').symlink_to(project / 'package.json')
        assert delete('proj', 'link.png', fresh_app_state) == ({'error': 'Invalid filename'}, 400)


# =============================================================================
# process_manager: start (2 migratable sites; stop's 404 is internal, see report)
# =============================================================================

class TestProcessManager:
    @pytest.fixture
    def projects_dir(self, tmp_path, monkeypatch):
        monkeypatch.setattr(process_manager, 'PROJECTS_DIR', tmp_path)
        return tmp_path

    def test_start_missing_directory(self, client, projects_dir):
        r = client.post('/api/projects/ghost/start')
        _assert_error(r, 404, 'Project directory not found')

    def test_start_without_npm(self, client, projects_dir, monkeypatch):
        (projects_dir / 'proj').mkdir()
        (projects_dir / 'proj' / 'package.json').write_text('{}')
        import preview_plugins
        monkeypatch.setattr(preview_plugins, 'sync_preview_plugins', lambda p: None)
        monkeypatch.setattr(snapshot_service, 'ensure_baseline_version', lambda p: None)
        monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: None)
        r = client.post('/api/projects/proj/start')
        _assert_error(r, 500, 'npm not found')

    def test_stop_unknown_project_route(self, client):
        # This site stays a tuple: project_service calls the locked helper
        # and discards its result, so raising would abort delete/rename.
        _assert_error(client.post('/api/projects/ghost/stop'), 404, 'Project not found')


# =============================================================================
# kiro_integration: pre-stream validation (5 sites)
# =============================================================================

class TestKiroIntegration:
    def test_ask_question_too_long(self, client, project):
        r = client.post('/api/projects/proj/ask', json={'message': 'x' * 4001})
        _assert_error(r, 400, 'Question is too long (4,000 characters max)')

    def test_working_backwards_invalid_settings(self, client):
        r = client.post('/api/backwards/stream', json={'input': 'hi', 'settings': {'model': 123}})
        _assert_error(r, 400, 'model must be a string')

    def test_build_invalid_settings(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', tmp_path)
        r = client.post('/api/build/stream', json={'name': 'My App', 'model': 123})
        _assert_error(r, 400, 'model must be a string')

    def test_build_invalid_name(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', tmp_path)
        r = client.post('/api/build/stream', json={'name': '../x'})
        _assert_error(r, 400, "Project name cannot contain path separators or '..'")

    def test_build_missing_name(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', tmp_path)
        r = client.post('/api/build/stream', json={})
        _assert_error(r, 400, 'Project name is required')

    def test_build_invalid_path_at_function_level(self, tmp_path, monkeypatch, fresh_app_state):
        # sanitize_project_name runs first through the route, so the
        # containment branch is only reachable by forcing the check itself.
        monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', tmp_path)
        import validation
        monkeypatch.setattr(validation, 'validate_path_within_directory', lambda *a: False)
        build = _tuple_form(kiro_integration.build_project_stream)
        assert build({'name': 'My App'}, fresh_app_state) == ({'error': 'Invalid project path'}, 400)


# =============================================================================
# snapshot_service: restore (3) and delete (4)
# =============================================================================

class TestSnapshotService:
    def test_restore_invalid_timestamp(self, client, project):
        r = client.post('/api/projects/proj/history/bad/restore')
        _assert_error(r, 400, 'Invalid snapshot timestamp')

    def test_restore_linked_snapshot_path(self, client, project, tmp_path):
        outside = tmp_path / 'outside'
        (outside / 'project').mkdir(parents=True)
        (outside / 'metadata.json').write_text('{"version": 0}')
        (project / '.history').mkdir()
        (project / '.history' / TS).symlink_to(outside, target_is_directory=True)
        r = client.post(f'/api/projects/proj/history/{TS}/restore')
        _assert_error(r, 400, 'Invalid snapshot path')

    def test_restore_version_not_found(self, client, project):
        r = client.post(f'/api/projects/proj/history/{TS}/restore')
        _assert_error(r, 404, 'Version not found')

    def test_delete_invalid_timestamp(self, client, project):
        r = client.delete('/api/projects/proj/history/bad')
        _assert_error(r, 400, 'Invalid snapshot timestamp')

    def test_delete_linked_snapshot_path(self, client, project, tmp_path):
        outside = tmp_path / 'outside'
        outside.mkdir()
        (outside / 'metadata.json').write_text('{"version": 0}')
        (project / '.history').mkdir()
        (project / '.history' / TS).symlink_to(outside, target_is_directory=True)
        r = client.delete(f'/api/projects/proj/history/{TS}')
        _assert_error(r, 400, 'Invalid snapshot path')

    def test_delete_version_not_found(self, client, project):
        r = client.delete(f'/api/projects/proj/history/{TS}')
        _assert_error(r, 404, 'Version not found')

    def test_delete_current_version(self, client, project):
        v0 = _cut_version(project)
        r = client.delete(f"/api/projects/proj/history/{v0['timestamp']}")
        _assert_error(r, 400, 'The current version cannot be deleted')


# =============================================================================
# version_preview_service.start (6 migratable sites; stop's 404 is internal)
# =============================================================================

class TestVersionPreviewService:
    def test_invalid_timestamp(self, client, project):
        r = client.post('/api/projects/proj/history/bad/preview')
        _assert_error(r, 400, 'Invalid snapshot timestamp')

    def test_unregistered_project(self, client, project):
        r = client.post(f'/api/projects/ghost/history/{TS}/preview')
        _assert_error(r, 404, 'Project not found')

    def test_version_not_found(self, client, project):
        r = client.post(f'/api/projects/proj/history/{TS}/preview')
        _assert_error(r, 404, 'Version not found')

    def test_npm_missing(self, client, project, monkeypatch):
        v0 = _cut_version(project)
        monkeypatch.setattr(version_preview_service, 'find_npm_executable', lambda: None)
        r = client.post(f"/api/projects/proj/history/{v0['timestamp']}/preview")
        _assert_error(r, 500, 'npm was not found. Install Node.js to preview versions.')

    def test_no_node_modules(self, client, project, monkeypatch):
        v0 = _cut_version(project)
        monkeypatch.setattr(version_preview_service, 'find_npm_executable', lambda: '/usr/bin/npm')
        r = client.post(f"/api/projects/proj/history/{v0['timestamp']}/preview")
        _assert_error(r, 409, 'The project has no installed dependencies yet; open the current version first.')

    def test_launch_failure(self, client, project, monkeypatch):
        (project / 'node_modules' / '.bin').mkdir(parents=True)
        v0 = _cut_version(project)
        snap = project / '.history' / v0['timestamp'] / 'project'
        monkeypatch.setattr(version_preview_service, 'find_npm_executable', lambda: '/usr/bin/npm')

        def boom(snapshot_project, npm_path):
            raise RuntimeError('Vite did not answer')

        monkeypatch.setattr(version_preview_service, '_launch', boom)
        r = client.post(f"/api/projects/proj/history/{v0['timestamp']}/preview")
        _assert_error(r, 500, f'The preview of this version could not be started. {APP_LOG_HINT}')
        assert not (snap / 'node_modules').exists()

    def test_launch_that_never_serves_keeps_its_own_message(self, client, project, monkeypatch):
        (project / 'node_modules' / '.bin').mkdir(parents=True)
        v0 = _cut_version(project)
        monkeypatch.setattr(version_preview_service, 'find_npm_executable', lambda: '/usr/bin/npm')

        def boom(snapshot_project, npm_path):
            raise version_preview_service.PreviewDidNotStart('The preview server did not start. '
                                                             'Another program is already using port 5555.')

        monkeypatch.setattr(version_preview_service, '_launch', boom)
        r = client.post(f"/api/projects/proj/history/{v0['timestamp']}/preview")
        _assert_error(r, 500, 'The preview server did not start. Another program is already using port 5555.')

    def test_stop_unregistered_project_route(self, client, project):
        # Stays a tuple: snapshot_service and process_manager call the locked
        # helper for side effects and never check its result.
        r = client.delete(f'/api/projects/ghost/history/{TS}/preview')
        _assert_error(r, 404, 'Project not found')


# =============================================================================
# screenshot_service: export zip (2), bulk (2), file (2); save_screenshot's
# four sites stay tuples because save_screenshots_bulk inspects them.
# =============================================================================

class TestScreenshotService:
    def test_export_without_screenshots_dir(self, client, project):
        r = client.get('/api/projects/proj/screenshots-zip')
        _assert_error(r, 404, 'No screenshots found')

    def test_export_with_empty_screenshots_dir(self, client, project):
        # A legacy _auto_ capture (bulk capture from an earlier build) IS a
        # screenshot and exports; only a directory with no captures at all is a 404.
        shots = project / 'screenshots'
        shots.mkdir()
        r = client.get('/api/projects/proj/screenshots-zip')
        _assert_error(r, 404, 'No screenshots found')
        (shots / 'screenshot_auto_20260101_000000_000000.png').write_bytes(b'\x89PNG')
        r = client.get('/api/projects/proj/screenshots-zip')
        assert r.status_code == 200

    def test_bulk_items_not_a_list(self, client, project):
        r = client.post('/api/projects/proj/screenshots/bulk', json={'items': 'nope'})
        _assert_error(r, 400, 'items must be a list of 1–50 entries')

    def test_bulk_items_empty(self, client, project):
        r = client.post('/api/projects/proj/screenshots/bulk', json={'items': []})
        _assert_error(r, 400, 'items must be a list of 1–50 entries')

    def test_bulk_invalid_route(self, client, project):
        r = client.post('/api/projects/proj/screenshots/bulk',
                        json={'items': [{'route': 'orders', 'image': PNG_DATA_URL}]})
        _assert_error(r, 400, "Invalid route: 'orders'")

    def test_bulk_route_with_double_slash(self, client, project):
        r = client.post('/api/projects/proj/screenshots/bulk',
                        json={'items': [{'route': '//x', 'image': PNG_DATA_URL}]})
        _assert_error(r, 400, "Invalid route: '//x'")

    def test_bulk_collects_per_item_save_failures(self, client, project):
        # The internal contract the migration must not break: a rejected
        # image becomes a `failures` entry, not an HTTP error.
        r = client.post('/api/projects/proj/screenshots/bulk',
                        json={'items': [{'route': '/a', 'image': 'nope'}, {'route': '/b', 'image': ''}]})
        assert r.status_code == 200
        assert r.get_json() == {
            'status': 'saved', 'saved': [],
            'failures': [
                {'route': '/a', 'error': 'Screenshot must be a PNG or JPEG data URL'},
                {'route': '/b', 'error': 'No image data provided'},
            ],
        }

    _SAVE_FAILED = ('Failed to save image. Check that the project folder is writable '
                    'and the disk has free space, then try again.')

    def test_save_write_failure_returns_fixed_message(self, client, project, monkeypatch):
        refused = _fail_screenshot_writes(monkeypatch)
        r = client.post('/api/projects/proj/screenshot',
                        json={'image': PNG_DATA_URL, 'source': 'manual'})
        _assert_error(r, 500, self._SAVE_FAILED)
        _assert_no_raw_detail(r, project)
        assert len(refused) == 1
        assert list((project / 'screenshots').iterdir()) == []

    def test_bulk_write_failure_is_a_fixed_per_item_failure(self, client, project, monkeypatch):
        # The first image write fails; the batch still saves and indexes the
        # second, and the failed item carries the fixed message.
        refused = _fail_screenshot_writes(monkeypatch, fail_count=1)
        r = client.post('/api/projects/proj/screenshots/bulk', json={'items': [
            {'route': '/a', 'image': PNG_DATA_URL},
            {'route': '/b', 'image': PNG_DATA_URL},
        ]})
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()
        assert set(body) == {'status', 'saved', 'failures'}
        assert body['status'] == 'saved'
        assert body['failures'] == [{'route': '/a', 'error': self._SAVE_FAILED}]
        assert len(body['saved']) == 1
        saved = body['saved'][0]
        assert saved['route'] == '/b'
        assert screenshot_service._SCREENSHOT_NAME_RE.fullmatch(saved['filename'])
        _assert_no_raw_detail(r, project)
        assert len(refused) == 1
        shots = project / 'screenshots'
        assert (shots / saved['filename']).read_bytes().startswith(b'\x89PNG')
        assert json.loads((shots / 'index.json').read_text(encoding='utf-8')) == {'/b': saved['filename']}

    def test_file_invalid_name(self, client, project):
        r = client.get('/api/projects/proj/screenshots/package.json')
        _assert_error(r, 400, 'Invalid screenshot name')

    def test_file_not_found(self, client, project):
        r = client.get('/api/projects/proj/screenshots/screenshot_manual_20260101_000000_000000.png')
        _assert_error(r, 404, 'Screenshot not found')


# =============================================================================
# export_service: zip (2), save_export (8); open_in_kiro stays (see report)
# =============================================================================

def _export_body(filename='deck.pdf', payload=b'%PDF-1.4\n'):
    import base64
    return {'filename': filename, 'data': base64.b64encode(payload).decode()}


class TestExportService:
    def test_zip_failure(self, client, project, monkeypatch, caplog):
        def broken_zip(*a, **k):
            raise RuntimeError('zip exploded in /Users/someone/proj')
        monkeypatch.setattr(export_service.zipfile, 'ZipFile', broken_zip)
        r = client.get('/api/projects/proj/export-zip')
        _assert_error(r, 500, f'Could not create the ZIP file. {APP_LOG_HINT}')
        assert 'zip exploded in /Users/someone/proj' in caplog.text

    def test_zip_invalid_path_at_function_level(self, fresh_app_state):
        export = _tuple_form(export_service.export_project_zip)
        assert export('not/a/project-id', fresh_app_state) == ({'error': 'Invalid project path'}, 400)

    def test_save_export_body_not_an_object(self, client, project):
        r = client.post('/api/projects/proj/exports', json=[1, 2])
        _assert_error(r, 400, 'Invalid body')

    def test_save_export_invalid_filename(self, client, project):
        r = client.post('/api/projects/proj/exports', json=_export_body(filename='../x.pdf'))
        _assert_error(r, 400, 'Invalid export filename')

    def test_save_export_too_large(self, client, project, monkeypatch):
        monkeypatch.setattr(export_service, 'MAX_EXPORT_BYTES', 8)
        r = client.post('/api/projects/proj/exports', json=_export_body(payload=b'%PDF-1.4 and more bytes'))
        _assert_error(r, 413, 'Export too large')

    def test_save_export_invalid_base64(self, client, project):
        r = client.post('/api/projects/proj/exports', json={'filename': 'deck.pdf', 'data': '@@@'})
        _assert_error(r, 400, 'Invalid base64 payload')

    def test_save_export_wrong_signature(self, client, project):
        r = client.post('/api/projects/proj/exports', json=_export_body(filename='deck.pptx', payload=b'%PDF'))
        _assert_error(r, 400, 'Payload is not a PPTX file')

    def test_save_export_linked_exports_dir(self, client, project, tmp_path):
        outside = tmp_path / 'elsewhere'
        outside.mkdir()
        (project / 'exports').symlink_to(outside, target_is_directory=True)
        r = client.post('/api/projects/proj/exports', json=_export_body())
        _assert_error(r, 400, 'Invalid export directory')

    def test_save_export_linked_destination(self, client, project, tmp_path):
        (project / 'exports').mkdir()
        (project / 'exports' / 'deck.pdf').symlink_to(tmp_path / 'nowhere.pdf')
        r = client.post('/api/projects/proj/exports', json=_export_body())
        _assert_error(r, 400, 'Invalid export destination')
        assert not (tmp_path / 'nowhere.pdf').exists()

    def test_open_in_kiro_not_installed_keeps_installed_flag(self, client, project, monkeypatch):
        # Not migrated: the body carries an extra key ApiError cannot render.
        monkeypatch.setattr(kiro_ide, 'launch_command', lambda p: None)
        r = client.post('/api/projects/proj/open-in-kiro')
        assert r.status_code == 409
        assert r.get_json() == {'error': kiro_ide.NOT_INSTALLED_MESSAGE, 'installed': False}

    @staticmethod
    def _launch_spy(monkeypatch, failure=None):
        """Replace ``Popen`` in export_service; record argv and raise ``failure``."""
        calls = []

        def popen(args, **kwargs):
            calls.append(list(args))
            if failure is not None:
                raise failure
            return object()

        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)
        return calls

    @pytest.mark.parametrize('failure', [
        OSError(errno.EACCES, _RAW_DETAIL, _RAW_PATH),
        subprocess.SubprocessError(f'{_RAW_DETAIL}: {_RAW_PATH}'),
    ], ids=['os-error', 'subprocess-error'])
    def test_open_in_kiro_launch_failure_returns_fixed_message(self, client, project, monkeypatch, failure):
        monkeypatch.setattr(kiro_ide, 'launch_command', lambda p: [_SYNTHETIC_LAUNCHER, p])
        calls = self._launch_spy(monkeypatch, failure)
        r = client.post('/api/projects/proj/open-in-kiro')
        _assert_error(r, 500, 'Kiro IDE could not be started. Try again, or open the project '
                              'folder from Kiro IDE (File > Open Folder).')
        _assert_no_raw_detail(r, project)
        assert calls == [[_SYNTHETIC_LAUNCHER, str(project.resolve())]]

    def test_open_in_kiro_missing_launcher_keeps_not_installed_409(self, client, project, monkeypatch):
        monkeypatch.setattr(kiro_ide, 'launch_command', lambda p: [_SYNTHETIC_LAUNCHER, p])
        calls = self._launch_spy(monkeypatch, FileNotFoundError(errno.ENOENT, _RAW_DETAIL, _RAW_PATH))
        r = client.post('/api/projects/proj/open-in-kiro')
        assert r.status_code == 409
        assert r.get_json() == {'error': kiro_ide.NOT_INSTALLED_MESSAGE, 'installed': False}
        _assert_no_raw_detail(r, project)
        assert len(calls) == 1

    def test_open_in_kiro_unsupported_path_returns_fixed_409(self, client, project, monkeypatch):
        # The fixed constant is returned, not the exception's own text.
        def refuse(path):
            raise kiro_ide.UnsupportedLaunchPath(f'{_RAW_DETAIL}: {path}')
        monkeypatch.setattr(kiro_ide, 'launch_command', refuse)
        calls = self._launch_spy(monkeypatch)
        r = client.post('/api/projects/proj/open-in-kiro')
        assert r.status_code == 409
        assert r.get_json() == {'error': kiro_ide.BATCH_PATH_MESSAGE, 'installed': True}
        _assert_no_raw_detail(r, project)
        assert calls == []

    def test_open_in_kiro_success_body_is_unchanged(self, client, project, monkeypatch):
        monkeypatch.setattr(kiro_ide, 'launch_command', lambda p: [_SYNTHETIC_LAUNCHER, p])
        calls = self._launch_spy(monkeypatch)
        r = client.post('/api/projects/proj/open-in-kiro')
        assert r.status_code == 200
        assert r.get_json() == {'status': 'ok', 'path': str(project.resolve())}
        assert calls == [[_SYNTHETIC_LAUNCHER, str(project.resolve())]]


# =============================================================================
# mock_data_service: get (4), put (7), find (1)
# =============================================================================

class TestMockDataService:
    @pytest.fixture
    def data_dir(self, project):
        d = project / 'data'
        d.mkdir()
        (d / 'customers.json').write_text('[{"id": 1}]\n')
        return d

    def test_get_non_json_path(self, client, project, data_dir):
        r = client.get('/api/projects/proj/mock-data/notes.txt')
        _assert_error(r, 400, 'Invalid data file path')

    def test_get_missing_file(self, client, project, data_dir):
        r = client.get('/api/projects/proj/mock-data/missing.json')
        _assert_error(r, 404, 'Data file not found')

    def test_get_oversized_file(self, client, project, data_dir, monkeypatch):
        monkeypatch.setattr(mock_data_service, 'MAX_BYTES', 4 * 1024 * 1024)
        (data_dir / 'big.json').write_bytes(b'[' + b'1,' * (2 * 1024 * 1024) + b'1]')
        r = client.get('/api/projects/proj/mock-data/big.json')
        _assert_error(r, 413, 'File exceeds 4 MB and cannot be edited here')

    def test_get_invalid_json(self, client, project, data_dir):
        (data_dir / 'broken.json').write_text('{not json')
        r = client.get('/api/projects/proj/mock-data/broken.json')
        _assert_error(r, 422, 'File is not valid JSON: Expecting property name enclosed in double quotes: line 1 column 2 (char 1)')

    def test_put_non_json_path(self, client, project, data_dir):
        r = client.put('/api/projects/proj/mock-data/notes.txt', json={'data': []})
        _assert_error(r, 400, 'Invalid data file path')

    def test_put_body_without_data(self, client, project, data_dir):
        r = client.put('/api/projects/proj/mock-data/customers.json', json={'rows': []})
        _assert_error(r, 400, 'Request body must be {"data": ...}')

    def test_put_body_not_an_object(self, client, project, data_dir):
        r = client.put('/api/projects/proj/mock-data/customers.json', json=[1])
        _assert_error(r, 400, 'Request body must be {"data": ...}')

    def test_put_unserializable_at_function_level(self, project, data_dir, fresh_app_state):
        # request.json can never carry a non-serializable value.
        put = _tuple_form(mock_data_service.put_mock_data_file)
        result = put('proj', 'customers.json', {'data': [object()]}, fresh_app_state)
        assert result[1] == 400
        assert result[0]['error'].startswith('Data is not JSON-serializable: ')

    def test_put_too_many_bytes(self, client, project, data_dir, monkeypatch):
        monkeypatch.setattr(mock_data_service, 'MAX_BYTES', 1024 * 1024)
        r = client.put('/api/projects/proj/mock-data/customers.json', json={'data': 'x' * (1024 * 1024)})
        _assert_error(r, 413, 'Data exceeds 1 MB')

    def test_put_too_many_rows(self, client, project, data_dir, monkeypatch):
        monkeypatch.setattr(mock_data_service, 'MAX_TABLE_ROWS', 3)
        r = client.put('/api/projects/proj/mock-data/customers.json', json={'data': [1, 2, 3, 4]})
        _assert_error(r, 413, 'Data exceeds 3 rows')

    def test_put_existing_file_too_large(self, client, project, data_dir, monkeypatch):
        monkeypatch.setattr(mock_data_service, 'MAX_BYTES', 16)
        (data_dir / 'customers.json').write_text('[' + '1,' * 20 + '1]')
        r = client.put('/api/projects/proj/mock-data/customers.json', json={'data': [1]})
        _assert_error(r, 413, 'Existing data file is too large to edit')
        assert (data_dir / 'customers.json').read_text() == '[' + '1,' * 20 + '1]'

    def test_put_recheck_at_function_level(self, project, data_dir, fresh_app_state, monkeypatch):
        # The second _resolve_data_file call guards a race after mkdir; force
        # it to fail on the recheck only.
        calls = {'n': 0}
        real = mock_data_service._resolve_data_file

        def flaky(project_path, rel):
            calls['n'] += 1
            return None if calls['n'] == 2 else real(project_path, rel)

        monkeypatch.setattr(mock_data_service, '_resolve_data_file', flaky)
        put = _tuple_form(mock_data_service.put_mock_data_file)
        result = put('proj', 'new/file.json', {'data': [1]}, fresh_app_state)
        assert result == ({'error': 'Invalid data file path'}, 400)
        assert not (data_dir / 'new' / 'file.json').exists()

    def test_find_requires_text(self, client, project, data_dir):
        r = client.get('/api/projects/proj/mock-data/find?text=')
        _assert_error(r, 400, 'text is required (max 500 chars)')

    def test_find_rejects_long_text(self, client, project, data_dir):
        r = client.get('/api/projects/proj/mock-data/find?text=' + 'x' * 501)
        _assert_error(r, 400, 'text is required (max 500 chars)')
