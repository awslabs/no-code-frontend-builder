# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Linked imported projects: deletion must not touch the external tree, and
exports must accept the registered external path."""

import os
import stat

import pytest

import export_service
import project_service
from errors import InvalidRequest
from state import AppState
from validation import validate_project_id


def _external_project(tmp_path):
    ext = tmp_path / 'external' / 'my-app'
    (ext / 'src').mkdir(parents=True)
    (ext / 'src' / 'App.tsx').write_text('export default () => null')
    (ext / 'package.json').write_text('{"name": "my-app"}')
    os.chmod(ext, 0o755)  # nosec B103 - test fixture mirroring a real external project dir's perms; the guard under test is path containment, not permissions
    os.chmod(ext / 'src' / 'App.tsx', 0o644)
    return ext


def _state(project_id, path):
    state = AppState()
    state.set_project(project_id, {'id': project_id, 'path': str(path), 'status': 'built'})
    return state


def test_delete_linked_import_removes_only_the_link(tmp_path, monkeypatch):
    ext = _external_project(tmp_path)
    projects = tmp_path / 'projects'
    projects.mkdir()
    link = projects / 'linked'
    link.symlink_to(ext)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)

    result = project_service.delete_project('linked', _state('linked', ext))

    assert result == {'status': 'deleted'}
    assert not link.is_symlink() and not link.exists()
    assert ext.exists() and (ext / 'src' / 'App.tsx').exists()
    # the external tree's permissions were not rewritten to 0700
    assert stat.S_IMODE(os.stat(ext).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(ext / 'src' / 'App.tsx').st_mode) == 0o644


def test_bulk_delete_linked_import_removes_only_the_link(tmp_path, monkeypatch):
    ext = _external_project(tmp_path)
    projects = tmp_path / 'projects'
    projects.mkdir()
    (projects / 'linked').symlink_to(ext)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)

    result = project_service.bulk_delete_projects(['linked'], _state('linked', ext))

    assert 'linked' in result.get('deleted', [])
    assert not (projects / 'linked').exists()
    assert ext.exists() and (ext / 'package.json').exists()


def test_export_zip_accepts_registered_external_path(tmp_path, monkeypatch):
    ext = _external_project(tmp_path)
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(export_service, 'PROJECTS_DIR', projects)

    result = export_service.export_project_zip('linked', _state('linked', ext))

    assert isinstance(result, tuple) and result[1] == 'linked.zip'


def test_export_zip_still_blocks_unregistered_escape(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    (projects / 'inner').mkdir(parents=True)
    (tmp_path / 'outside.txt').write_text('secret')
    monkeypatch.setattr(export_service, 'PROJECTS_DIR', projects)

    with pytest.raises(InvalidRequest) as excinfo:
        export_service.export_project_zip('..', AppState())

    assert excinfo.value.to_response() == ({'error': 'Invalid project path'}, 400)


def test_validate_project_id():
    assert validate_project_id('my-project-2')
    assert validate_project_id('legacy.name')
    for bad in ('..', 'a/../b', '.hidden', 'a/b', 'a\\b', '', '.', 'x' * 200):
        assert not validate_project_id(bad), bad


# --- Deletion sink containment (defence in depth behind the route guard) ----

def test_delete_project_refuses_absolute_id_without_touching_target(tmp_path, monkeypatch):
    """PROJECTS_DIR / '/abs/path' is '/abs/path' (pathlib drops the base), so
    the sink must refuse before chmod-walking or rmtree'ing it."""
    projects = tmp_path / 'projects'
    projects.mkdir()
    victim = tmp_path / 'victim'
    (victim / 'docs').mkdir(parents=True)
    (victim / 'docs' / 'keep.txt').write_text('precious')
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    state = _state(str(victim), victim)

    with pytest.raises(InvalidRequest):
        project_service.delete_project(str(victim), state)

    assert (victim / 'docs' / 'keep.txt').read_text() == 'precious'
    # No side effect ran: the registry entry is still there.
    assert state.get_project(str(victim)) is not None


@pytest.mark.parametrize('hostile', ['..', '.', '../sibling', 'a/b'])
def test_delete_project_refuses_traversing_ids(tmp_path, monkeypatch, hostile):
    projects = tmp_path / 'projects'
    projects.mkdir()
    sibling = tmp_path / 'sibling'
    sibling.mkdir()
    (sibling / 'file').write_text('x')
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)

    with pytest.raises(InvalidRequest):
        project_service.delete_project(hostile, AppState())

    assert projects.exists() and sibling.exists() and (sibling / 'file').exists()


def test_bulk_delete_reports_refused_ids_without_deleting(tmp_path, monkeypatch):
    """The per-item error boundary must surface the refusal, not swallow it,
    and the legitimate sibling in the same request must still be deleted."""
    projects = tmp_path / 'projects'
    legit = projects / 'legit'
    legit.mkdir(parents=True)
    (legit / 'f').write_text('x')
    victim = tmp_path / 'victim'
    victim.mkdir()
    (victim / 'f').write_text('x')
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    state = _state('legit', legit)

    result = project_service.bulk_delete_projects(['legit', str(victim), '..'], state)

    assert result['deleted'] == ['legit']
    assert {e['id'] for e in result['errors']} == {str(victim), '..'}
    assert not legit.exists()
    assert (victim / 'f').exists()
    assert projects.exists()


# --- Per-id cost of deleting ids that do not exist ---------------------------

def test_unknown_id_is_rejected_before_sleep_or_lock_allocation(tmp_path, monkeypatch):
    """Regression: every id, existing or not, paid an
    unconditional 0.5 s sleep and left a lock behind in two maps, so a long
    junk list pinned a worker thread and leaked memory."""
    import snapshot_service
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    slept = []
    monkeypatch.setattr(project_service.time, 'sleep', lambda s: slept.append(s))
    state = AppState()
    version_locks_before = len(snapshot_service._VERSION_LOCKS)

    result = project_service.bulk_delete_projects([f'junk-{i}' for i in range(50)], state)

    assert result['deleted'] == []
    assert len(result['errors']) == 50
    assert slept == []
    assert state._project_locks == {}
    assert len(snapshot_service._VERSION_LOCKS) == version_locks_before


def test_delete_still_settles_after_stopping_a_running_server(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    proj = projects / 'running'
    proj.mkdir(parents=True)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    slept = []
    monkeypatch.setattr(project_service.time, 'sleep', lambda s: slept.append(s))
    monkeypatch.setattr(project_service, '_stop_project_dev_server_locked', lambda *_: {'status': 'stopped'})
    state = AppState()
    state.set_project('running', {'id': 'running', 'path': str(proj), 'port': 5173, 'dev_process': None})

    project_service.delete_project('running', state)

    assert slept == [0.5]
    assert not proj.exists()


def test_delete_does_not_sleep_when_no_server_was_running(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    proj = projects / 'idle'
    proj.mkdir(parents=True)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    slept = []
    monkeypatch.setattr(project_service.time, 'sleep', lambda s: slept.append(s))
    state = AppState()
    state.set_project('idle', {'id': 'idle', 'path': str(proj), 'port': None, 'dev_process': None})

    project_service.delete_project('idle', state)

    assert slept == []
    assert not proj.exists()
