# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""project_service error paths, observed through the HTTP routes.

project_service now raises ApiError subclasses where it used to return
``({'error': ...}, status)`` tuples. These tests exercise the real service
functions (no patching of the service itself) against a temporary projects
directory and pin the exact status code and JSON body each failure produces,
which is the contract the tuple returns used to satisfy.
"""

import errno
import shutil
from pathlib import Path

import pytest

import project_service
from errors import APP_LOG_HINT, InvalidRequest


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    return projects


def _make_project(projects_dir: Path, name: str) -> Path:
    path = projects_dir / name
    path.mkdir()
    (path / 'package.json').write_text('{}')
    return path


def _assert_error(response, status, message):
    assert response.status_code == status
    assert response.get_json() == {'error': message}


class TestRename:
    def test_invalid_name(self, client, projects_dir):
        _make_project(projects_dir, 'proj')
        r = client.post('/api/projects/proj/rename', json={'name': ''})
        _assert_error(r, 400, 'Project name is required')

    def test_name_with_traversal(self, client, projects_dir):
        _make_project(projects_dir, 'proj')
        r = client.post('/api/projects/proj/rename', json={'name': '../evil'})
        _assert_error(r, 400, "Project name cannot contain path separators or '..'")

    def test_target_exists(self, client, projects_dir):
        _make_project(projects_dir, 'proj')
        _make_project(projects_dir, 'other')
        r = client.post('/api/projects/proj/rename', json={'name': 'other'})
        _assert_error(r, 409, 'A project named "other" already exists')
        assert (projects_dir / 'proj').exists()

    def test_rename_failure(self, client, projects_dir, monkeypatch):
        _make_project(projects_dir, 'proj')

        def fail(self, target):
            raise OSError('disk says no')

        monkeypatch.setattr(Path, 'rename', fail)
        r = client.post('/api/projects/proj/rename', json={'name': 'renamed'})
        _assert_error(r, 500, 'Could not rename the project folder')

    def test_missing_project_still_404(self, client, projects_dir):
        r = client.post('/api/projects/absent/rename', json={'name': 'renamed'})
        _assert_error(r, 404, 'Project not found')


class TestDuplicate:
    def test_invalid_new_name(self, client, projects_dir):
        _make_project(projects_dir, 'proj')
        r = client.post('/api/projects/proj/duplicate', json={'name': 'a/b'})
        _assert_error(r, 400, "Project name cannot contain path separators or '..'")

    def test_copy_failure(self, client, projects_dir, monkeypatch, caplog):
        _make_project(projects_dir, 'proj')

        def fail(*args, **kwargs):
            raise OSError('copy failed in /Users/someone/projects/proj')

        monkeypatch.setattr(shutil, 'copytree', fail)
        r = client.post('/api/projects/proj/duplicate', json={})
        _assert_error(r, 500, f'Failed to duplicate project. {APP_LOG_HINT}')
        assert not (projects_dir / 'proj-copy').exists()
        assert 'copy failed in /Users/someone/projects/proj' in caplog.text

    def test_copy_failure_on_a_full_disk_says_so(self, client, projects_dir, monkeypatch):
        _make_project(projects_dir, 'proj')

        def fail(*args, **kwargs):
            raise OSError(errno.ENOSPC, 'No space left on device', '/Users/someone/projects/proj-copy')

        monkeypatch.setattr(shutil, 'copytree', fail)
        r = client.post('/api/projects/proj/duplicate', json={})
        _assert_error(r, 500, 'Failed to duplicate project. Your disk is full. Free up space and try again.')
        assert not (projects_dir / 'proj-copy').exists()


class TestBulkDelete:
    def test_route_rejects_empty_ids_before_the_service(self, client, projects_dir):
        r = client.post('/api/projects/bulk-delete', json={'project_ids': []})
        _assert_error(r, 400, 'No project IDs provided')

    def test_service_guard_raises_the_same_error(self, projects_dir, fresh_app_state):
        with pytest.raises(InvalidRequest) as excinfo:
            project_service.bulk_delete_projects([], fresh_app_state)
        assert excinfo.value.to_response() == ({'error': 'No project IDs provided'}, 400)


class TestImport:
    @pytest.mark.parametrize(('route', 'copy'), [('analyze', True), ('import', True), ('import', False)])
    def test_html_only_refused_before_analysis_or_registration(self, client, projects_dir, tmp_path,
                                                               monkeypatch, route, copy):
        source = tmp_path / 'html-only'
        source.mkdir()
        (source / 'index.html').write_text('<h1>Example</h1>', encoding='utf-8')
        monkeypatch.setattr(project_service, 'run_kiro_for_json', lambda *a, **kw: None)
        response = client.post(f'/api/projects/{route}', json={'path': str(source), 'copy': copy})
        _assert_error(response, 400, 'HTML-only projects are not supported. Choose a frontend project with a package.json.')
        assert list(projects_dir.iterdir()) == []
        assert not project_service.project_catalog.get('html-only')
        assert list(source.iterdir()) == [source / 'index.html']

    def test_missing_path(self, client, projects_dir):
        r = client.post('/api/projects/import', json={})
        _assert_error(r, 400, 'Source path is required')

    def test_nonexistent_path(self, client, projects_dir, tmp_path):
        r = client.post('/api/projects/import', json={'path': str(tmp_path / 'nope')})
        _assert_error(r, 404, 'Source path does not exist')

    def test_invalid_name(self, client, projects_dir, tmp_path):
        source = tmp_path / 'external'
        source.mkdir()
        r = client.post('/api/projects/import', json={'path': str(source), 'name': 'x' * 65})
        _assert_error(r, 400, 'Project name must be 64 characters or less')

    def test_link_failure(self, client, projects_dir, tmp_path, monkeypatch):
        source = tmp_path / 'external'
        source.mkdir()
        (source / 'package.json').write_text('{"scripts":{"dev":"vite"}}', encoding='utf-8')

        def fail(self, target):
            raise OSError('cannot link')

        monkeypatch.setattr(Path, 'symlink_to', fail)
        r = client.post('/api/projects/import', json={'path': str(source)})
        _assert_error(r, 500, f'Failed to import project. {APP_LOG_HINT}')

    @pytest.mark.parametrize(('exc', 'reason'), [
        (OSError('copy failed in /Users/someone/external'), APP_LOG_HINT),
        (PermissionError(errno.EACCES, 'Permission denied', '/Users/someone/projects/external'),
         "The app doesn't have permission to write the project files. Check the folder's permissions."),
    ], ids=['unexpected', 'permission'])
    def test_copy_failure(self, client, projects_dir, tmp_path, monkeypatch, caplog, exc, reason):
        source = tmp_path / 'external'
        source.mkdir()
        (source / 'package.json').write_text('{"scripts":{"dev":"vite"}}', encoding='utf-8')

        def fail(*args, **kwargs):
            raise exc

        monkeypatch.setattr(shutil, 'copytree', fail)
        r = client.post('/api/projects/import', json={'path': str(source), 'copy': True})
        _assert_error(r, 500, f'Failed to import project. {reason}')
        assert not (projects_dir / 'external').exists()
        assert not project_service.project_catalog.get('external')
        assert str(exc) in caplog.text

    def test_a_folder_that_changes_while_it_is_linked_says_so(self, client, projects_dir, tmp_path, monkeypatch, caplog):
        """Import's own refusals were written for the user: they are shown, not
        replaced by the app-log hint, and still name no path."""
        source = tmp_path / 'external'
        source.mkdir()
        (source / 'package.json').write_text('{"scripts":{"dev":"vite"}}', encoding='utf-8')
        # The identity check after the link is made fails, as it does when
        # another folder was put at the selected path in the meantime.
        monkeypatch.setattr(project_service.project_catalog, 'same_directory', lambda *a, **kw: False)
        r = client.post('/api/projects/import', json={'path': str(source)})
        _assert_error(r, 500, 'Failed to import project. The selected folder changed while it was being linked.')
        assert str(tmp_path) not in r.get_json()['error']
        assert not (projects_dir / 'external').is_symlink()
        assert not project_service.project_catalog.get('external')
        assert str(source) in caplog.text

    def test_a_folder_whose_identity_cannot_be_read_says_to_import_a_copy(self, client, projects_dir, tmp_path,
                                                                          fresh_app_state):
        # The route refuses this before the import starts; the import itself
        # refuses it too, with the same user text.
        source = tmp_path / 'external'
        source.mkdir()
        with pytest.raises(project_service.InternalError) as raised:
            project_service._import_project_locked(source, projects_dir / 'external', 'external', '', False, {},
                                                   fresh_app_state, selected_identity=None)
        assert raised.value.message == f'Failed to import project. {project_service.LINK_IDENTITY_MESSAGE}'
        assert isinstance(raised.value.__cause__, OSError) and raised.value.__cause__.errno == errno.EINVAL
        assert not (projects_dir / 'external').exists()
        assert not project_service.project_catalog.get('external')

    def test_other_html_entry_does_not_bypass_direct_import(self, client, projects_dir, tmp_path):
        # A sibling of the projects folder: a folder containing it is refused
        # earlier, for a different reason (see test_launch_and_import_api).
        site = tmp_path / 'site'
        site.mkdir()
        (site / 'about.html').write_text('<h1>About</h1>', encoding='utf-8')
        response = client.post('/api/projects/import', json={'path': str(site), 'copy': True})
        assert response.status_code == 400 and 'package.json' in response.get_json()['error']
        assert not list(projects_dir.iterdir())


class TestAnalyze:
    def test_missing_path(self, client, projects_dir):
        r = client.post('/api/projects/analyze', json={})
        _assert_error(r, 400, 'Path is required')

    def test_nonexistent_path(self, client, projects_dir, tmp_path):
        r = client.post('/api/projects/analyze', json={'path': str(tmp_path / 'nope')})
        _assert_error(r, 404, 'Path does not exist')

    def test_not_a_directory(self, client, projects_dir, tmp_path):
        f = tmp_path / 'file.txt'
        f.write_text('x')
        r = client.post('/api/projects/analyze', json={'path': str(f)})
        _assert_error(r, 400, 'Path is not a directory')

    def test_unrecognized_project(self, client, projects_dir, tmp_path):
        empty = tmp_path / 'empty'
        empty.mkdir()
        r = client.post('/api/projects/analyze', json={'path': str(empty)})
        _assert_error(r, 400, 'Not a recognized project. Choose a frontend project with a package.json.')
