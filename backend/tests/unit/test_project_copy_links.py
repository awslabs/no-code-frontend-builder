# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Duplicate, copy-mode import and delete never follow a link inside a project.

Regression: duplicate and copy-mode import dereferenced descendant links, so
a link in an imported repo copied whatever host file it pointed at into the
new project; deletion's permission repair chmodded link targets outside it.
A linked project *root* keeps its meaning: it is copied from, and deleting
it removes only the link.
"""

import io
import logging
import os
import stat
import zipfile
from pathlib import Path

import pytest

import export_service
import project_files
import project_service
import snapshot_service
from state import AppState

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='symlink fixtures')

SECRET = 'outside-secret'


@pytest.fixture
def env(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(export_service, 'PROJECTS_DIR', projects)
    outside = tmp_path / 'outside'
    (outside / 'dir').mkdir(parents=True)
    (outside / 'secret.txt').write_text(SECRET, encoding='utf-8')
    (outside / 'dir' / 'key.pem').write_text(SECRET, encoding='utf-8')
    os.chmod(outside / 'secret.txt', 0o644)
    os.chmod(outside / 'dir', 0o755)  # nosec B103 - fixture permissions under test
    return projects, outside


def _project_with_links(root, outside):
    (root / 'src' / 'nested').mkdir(parents=True)
    (root / 'package.json').write_text('{"name": "app"}', encoding='utf-8')
    (root / 'src' / 'App.tsx').write_text('export default () => null', encoding='utf-8')
    (root / 'src' / 'config.json').symlink_to(outside / 'secret.txt')
    (root / 'src' / 'nested' / 'keys').symlink_to(outside / 'dir', target_is_directory=True)
    (root / 'dangling').symlink_to(outside / 'gone')
    (root / 'src' / 'local-link.tsx').symlink_to(root / 'src' / 'App.tsx')
    return root


EXPECTED_SKIPPED = {'src/config.json', 'src/nested/keys', 'dangling', 'src/local-link.tsx'}


def _assert_plain_copy(target):
    for dirpath, dirnames, filenames in os.walk(target):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            assert not os.path.islink(path), path
            if os.path.isfile(path):
                with open(path, encoding='utf-8', errors='replace') as f:
                    assert SECRET not in f.read(), path
    assert (target / 'src' / 'App.tsx').read_text(encoding='utf-8') == 'export default () => null'


def _assert_outside_untouched(outside):
    assert (outside / 'secret.txt').read_text(encoding='utf-8') == SECRET
    assert (outside / 'dir' / 'key.pem').read_text(encoding='utf-8') == SECRET
    assert stat.S_IMODE(os.stat(outside / 'secret.txt').st_mode) == 0o644
    assert stat.S_IMODE(os.stat(outside / 'dir').st_mode) == 0o755


def test_duplicate_skips_descendant_links_and_reports_them(env, caplog):
    projects, outside = env
    _project_with_links(projects / 'app', outside)
    state = AppState()

    with caplog.at_level(logging.WARNING, logger='no_code_frontend_builder'):
        result = project_service.duplicate_project('app', state)

    assert result['project_id'] == 'app-copy'
    assert set(result['skipped_links']) == EXPECTED_SKIPPED
    _assert_plain_copy(projects / 'app-copy')
    _assert_outside_untouched(outside)
    assert any('skipped 4 linked entries' in r.getMessage() for r in caplog.records)


def test_copy_import_skips_descendant_links_and_reports_them(env):
    projects, outside = env
    source = _project_with_links(env[1].parent / 'external' / 'repo', outside)

    result = project_service.import_project({'path': str(source), 'copy': True}, AppState())

    assert set(result['skipped_links']) == EXPECTED_SKIPPED
    _assert_plain_copy(projects / result['project_id'])
    _assert_outside_untouched(outside)
    # The source keeps its links.
    assert (source / 'src' / 'config.json').is_symlink()


def test_linked_import_reports_nothing_skipped(env):
    projects, outside = env
    source = _project_with_links(env[1].parent / 'external' / 'repo', outside)

    result = project_service.import_project({'path': str(source), 'copy': False}, AppState())

    assert result['skipped_links'] == []
    assert (projects / result['project_id']).is_symlink()


def test_duplicating_a_linked_root_copies_the_folder_it_points_at(env):
    projects, outside = env
    source = _project_with_links(env[1].parent / 'external' / 'repo', outside)
    state = AppState()
    linked = project_service.import_project({'path': str(source), 'copy': False}, state)['project_id']
    assert (projects / linked).is_symlink()

    result = project_service.duplicate_project(linked, state)

    target = projects / result['project_id']
    assert not target.is_symlink() and target.is_dir()
    assert set(result['skipped_links']) == EXPECTED_SKIPPED
    _assert_plain_copy(target)
    _assert_outside_untouched(outside)


def test_duplicating_an_unrecorded_link_copies_nothing(env):
    """A link the app never imported is not followed, even with an entry
    registered at the folder it points at."""
    projects, outside = env
    source = _project_with_links(env[1].parent / 'external' / 'repo', outside)
    (projects / 'linked').symlink_to(source, target_is_directory=True)
    state = AppState()
    state.set_project('linked', {'id': 'linked', 'path': str(source), 'status': 'built'})
    before = sorted(p.name for p in projects.iterdir())

    assert project_service.duplicate_project('linked', state) is None

    assert sorted(p.name for p in projects.iterdir()) == before
    _assert_outside_untouched(outside)


def test_a_copy_still_snapshots_and_exports(env):
    projects, outside = env
    _project_with_links(projects / 'app', outside)
    state = AppState()
    copy_id = project_service.duplicate_project('app', state)['project_id']
    target = projects / copy_id

    version = snapshot_service.create_version(target, 'Initial build', 'build')
    assert version['version'] == 0

    result = export_service.export_project_zip(copy_id, state)
    assert isinstance(result, tuple)
    buffer, _name = result
    names = set(zipfile.ZipFile(io.BytesIO(buffer.getvalue())).namelist())
    assert {'package.json', 'src/App.tsx'} <= names
    assert not names & EXPECTED_SKIPPED


def test_delete_never_chmods_or_removes_through_links(env):
    projects, outside = env
    root = _project_with_links(projects / 'app', outside)
    os.chmod(root / 'src', 0o500)  # forces the permission repair before rmtree
    state = AppState()
    state.set_project('app', {'id': 'app', 'path': str(root), 'status': 'built'})

    assert project_service.delete_project('app', state) == {'status': 'deleted'}

    assert not root.exists()
    _assert_outside_untouched(outside)


def test_permission_repair_skips_links(env):
    projects, outside = env
    root = _project_with_links(projects / 'app', outside)

    project_service._fix_permissions(root)

    _assert_outside_untouched(outside)



def test_permission_repair_does_not_descend_a_link_the_walk_misses(env, monkeypatch):
    """os.walk treats a Windows junction as a plain folder and descends it.
    Simulated here with a real folder that ``_is_link`` reports as linked:
    neither it nor anything in it may be chmodded."""
    projects, _outside = env
    root = projects / 'app'
    junction = root / 'src' / 'junction'
    junction.mkdir(parents=True)
    (junction / 'outside.txt').write_text(SECRET, encoding='utf-8')
    os.chmod(junction / 'outside.txt', 0o644)
    os.chmod(junction, 0o755)  # nosec B103 - fixture permissions under test
    real_is_link = project_service._is_link
    monkeypatch.setattr(project_service, '_is_link', lambda path: Path(path) == junction or real_is_link(path))

    project_service._fix_permissions(root)

    assert stat.S_IMODE(os.stat(junction).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(junction / 'outside.txt').st_mode) == 0o644


def test_delete_leaves_an_outside_hard_link_alone(env):
    """A hard link shares its mode with the file outside the project, so
    permission repair must not chmod files on POSIX (it does not need to)."""
    projects, outside = env
    root = _project_with_links(projects / 'app', outside)
    os.link(outside / 'secret.txt', root / 'src' / 'hard.txt')
    (root / 'src' / 'readonly.txt').write_text('x', encoding='utf-8')
    os.chmod(root / 'src' / 'readonly.txt', 0o400)
    os.chmod(root / 'src', 0o500)  # forces the permission repair before rmtree
    state = AppState()
    state.set_project('app', {'id': 'app', 'path': str(root), 'status': 'built'})

    assert project_service.delete_project('app', state) == {'status': 'deleted'}

    assert not root.exists()
    _assert_outside_untouched(outside)


def test_remove_error_retry_does_not_chmod_a_hard_linked_file(env):
    projects, outside = env
    folder = projects / 'app' / 'src'
    folder.mkdir(parents=True)
    hard = folder / 'hard.txt'
    os.link(outside / 'secret.txt', hard)
    os.chmod(folder, 0o500)

    project_service._handle_remove_error(os.unlink, str(hard), None)

    assert not hard.exists()
    _assert_outside_untouched(outside)

def test_remove_error_retry_does_not_chmod_a_link_target(env):
    _projects, outside = env
    link = outside.parent / 'link-to-secret'
    link.symlink_to(outside / 'secret.txt')
    calls: list[str] = []

    def unlink(path):
        calls.append(path)
        os.unlink(path)

    project_service._handle_remove_error(unlink, str(link), None)

    assert calls == [str(link)]
    assert not link.is_symlink()
    _assert_outside_untouched(outside)


def test_deleting_a_linked_root_removes_only_the_link(env):
    projects, outside = env
    source = _project_with_links(env[1].parent / 'external' / 'repo', outside)
    (projects / 'linked').symlink_to(source, target_is_directory=True)
    state = AppState()
    state.set_project('linked', {'id': 'linked', 'path': str(source), 'status': 'built'})

    assert project_service.delete_project('linked', state) == {'status': 'deleted'}

    assert not (projects / 'linked').is_symlink()
    assert (source / 'src' / 'App.tsx').exists() and (source / 'src' / 'config.json').is_symlink()
    _assert_outside_untouched(outside)


def test_duplicate_route_returns_the_skipped_links(env, flask_app, monkeypatch):
    import app as app_module
    projects, outside = env
    _project_with_links(projects / 'app', outside)
    monkeypatch.setattr(app_module, 'app_state', AppState())

    with flask_app.test_client() as client:
        response = client.post('/api/projects/app/duplicate', json={'name': 'App Copy'})

    assert response.status_code == 200
    assert set(response.get_json()['skipped_links']) == EXPECTED_SKIPPED
