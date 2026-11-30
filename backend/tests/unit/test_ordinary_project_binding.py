# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json

import pytest

import project_catalog
import project_files
import project_service
from errors import Conflict, InternalError
from state import AppState


@pytest.mark.parametrize('registered', [False, True], ids=['cold', 'warm'])
@pytest.mark.parametrize('record_type', ['ordinary', 'linked'])
def test_ordinary_slot_must_match_its_catalog_record(tmp_path, monkeypatch, registered, record_type):
    slot = tmp_path / 'shop'
    slot.mkdir()
    project = {'id': 'shop', 'path': str(slot)} if registered else None
    identity = project_catalog.directory_identity(slot)
    assert identity is not None
    project_catalog.create('shop', tool_trust='files_and_shell', dir_identity=identity)
    assert project_files.authorized_project_root('shop', project, projects_dir=tmp_path) == slot
    if record_type == 'ordinary':
        monkeypatch.setattr(project_catalog, 'same_directory', lambda *_: False)
    else:
        project_catalog.update('shop', link=project_catalog.linked_import_evidence(str(slot), identity))
    assert project_files.authorized_project_root('shop', project, projects_dir=tmp_path) is None


def test_refused_ordinary_slot_is_not_deleted_or_forgotten(tmp_path, monkeypatch):
    slot = tmp_path / 'shop'
    slot.mkdir()
    state = AppState()
    state.set_project('shop', {'id': 'shop', 'path': str(slot), 'status': 'built'})
    record = project_catalog.create('shop', tool_trust='files_and_shell')
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(project_service, 'authorized_project_root', lambda *args, **kwargs: None)
    with pytest.raises(Conflict):
        project_service.delete_project('shop', state)
    assert slot.is_dir()
    assert state.get_project('shop') is not None
    assert project_catalog.get('shop') == record


@pytest.mark.parametrize('corruption', ['invalid-json', 'invalid-pin', 'invalid-link'])
def test_existing_invalid_catalog_record_is_not_a_legacy_folder(tmp_path, corruption):
    slot = tmp_path / 'shop'
    slot.mkdir()
    record = project_catalog.create('shop', tool_trust='files_and_shell')
    if corruption == 'invalid-pin':
        record['dir_identity'] = [1, 0]
    elif corruption == 'invalid-link':
        record['link'] = {}
    payload = 'not json' if corruption == 'invalid-json' else json.dumps(record)
    (project_catalog.CATALOG_DIR / 'shop.json').write_text(payload, encoding='utf-8')
    assert project_files.authorized_project_root('shop', projects_dir=tmp_path) is None


@pytest.fixture
def imported(tmp_path, monkeypatch):
    managed = tmp_path / 'projects'
    managed.mkdir()
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'package.json').write_text('{"scripts":{"dev":"vite"}}', encoding='utf-8')
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', managed)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', managed)
    state = AppState()
    result = project_service.import_project({'path': str(source), 'name': 'shop'}, state)
    return managed, source, state, result['project_id']


def test_failed_link_removal_preserves_recovery_entry(imported, monkeypatch):
    managed, source, state, project_id = imported
    record = project_catalog.get(project_id)

    def fail_removal(_):
        raise PermissionError('test failure')

    monkeypatch.setattr(project_service, '_remove_link_entry', fail_removal)
    assert project_service.delete_project(project_id, state)[1] == 207
    assert state.get_project(project_id) is not None and project_catalog.get(project_id) == record
    assert (managed / project_id).resolve() == source
    assert [p['id'] for p in project_service.list_projects(AppState())] == [project_id]


def test_failed_rename_binding_preserves_source(imported, monkeypatch):
    managed, source, state, project_id = imported
    record = project_catalog.get(project_id)

    def fail_binding(*args, **kwargs):
        raise PermissionError('test failure')

    monkeypatch.setattr(project_catalog, 'move', fail_binding)
    with pytest.raises(InternalError):
        project_service.rename_project(project_id, 'Shop Two', state)
    assert project_catalog.get(project_id) == record
    assert (managed / project_id).resolve() == source
    assert not (managed / 'shop-two').exists()


@pytest.mark.parametrize('mode', ['copy', 'duplicate'])
def test_new_ordinary_project_needs_a_directory_pin(imported, monkeypatch, mode):
    managed, source, state, original = imported
    real_identity = project_catalog.directory_identity
    monkeypatch.setattr(project_catalog, 'directory_identity',
                        lambda path: None if path == managed / 'copy' else real_identity(path))
    with pytest.raises(InternalError):
        if mode == 'copy':
            project_service.import_project({'path': str(source), 'name': 'copy', 'copy': True}, state)
        else:
            project_service.duplicate_project(original, state, 'copy')
    assert not (managed / 'copy').exists()
    assert state.get_project('copy') is None and project_catalog.get('copy') is None


def test_warm_link_with_no_slot_or_record_is_not_ordinary(imported):
    managed, source, state, project_id = imported
    (managed / project_id).unlink()
    project_catalog.remove(project_id)
    assert project_files.authorized_project_root(project_id, state.get_project(project_id)) is None
    assert source.is_dir()
