# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""project.json's build metadata stays current after the build:
``project_version`` follows every version cut, and ``project_name`` follows
renames and duplicates. Projects without metadata are never backfilled."""

import json
import time
from pathlib import Path

import pytest

import project_files
import project_service
import settings_service
import snapshot_service
from state import AppState


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', tmp_path)
    return tmp_path


_SETTINGS = {'schema_version': 2, 'component_lib': 'mui', 'tool_trust': 'files_and_shell'}


def _write_settings(root: Path) -> None:
    # Raw JSON on purpose: create_project_settings validates against the real
    # app settings, which can shell out to kiro-cli.
    project_files.ensure_app_state_dir(root)
    (root / 'ncfb' / 'project.json').write_text(json.dumps(_SETTINGS), encoding='utf-8')


def _make_project(root: Path, *, metadata: dict | None = None) -> Path:
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v0', encoding='utf-8')
    (root / 'package.json').write_text('{"name": "p"}', encoding='utf-8')
    if metadata is not None:
        _write_settings(root)
        settings_service.update_project_metadata(root, metadata)
    return root


def _project_json(project: Path) -> dict:
    return json.loads((project / 'ncfb' / 'project.json').read_text(encoding='utf-8'))


def _edit(project: Path, content: str) -> None:
    time.sleep(0.005)  # a distinct mtime, so the fingerprint sees the change
    (project / 'src' / 'App.tsx').write_text(content, encoding='utf-8')


def _built_metadata(name: str) -> dict:
    return {'project_name': name, 'ncfb_version': '4.0.0', 'project_version': 0,
            'model_used': 'some-model', 'created_started': 't0', 'creation_complete': 't1'}


# --- project_version ----------------------------------------------------------

def test_project_version_follows_every_version_cut(projects_dir):
    project = _make_project(projects_dir / 'app', metadata=_built_metadata('App'))
    settings_before = {k: v for k, v in _project_json(project).items() if k != 'metadata'}

    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    assert _project_json(project)['metadata']['project_version'] == 0

    _edit(project, 'v1')
    snapshot_service.create_version(project, 'Chat edit', 'edit')
    assert _project_json(project)['metadata']['project_version'] == 1

    rewind = snapshot_service.restore_version(project, v0['timestamp'])
    assert rewind['version'] == 2
    data = _project_json(project)
    assert data['metadata']['project_version'] == 2
    # The rest of the metadata and every settings key survive.
    assert data['metadata']['project_name'] == 'App' and data['metadata']['model_used'] == 'some-model'
    assert {k: v for k, v in data.items() if k != 'metadata'} == settings_before


def test_coalesced_text_edits_keep_the_version_number(projects_dir):
    project = _make_project(projects_dir / 'app', metadata=_built_metadata('App'))
    snapshot_service.create_version(project, 'Initial build', 'build')

    _edit(project, 'first')
    first = snapshot_service.create_or_coalesce_text_edit_version(project, 'src/App.tsx')
    _edit(project, 'second')
    second = snapshot_service.create_or_coalesce_text_edit_version(project, 'src/App.tsx')

    assert first['version'] == second['version'] == 1
    assert _project_json(project)['metadata']['project_version'] == 1


def test_projects_without_metadata_are_not_backfilled_on_a_version_cut(projects_dir):
    bare = _make_project(projects_dir / 'bare')
    snapshot_service.create_version(bare, 'Imported', 'external')
    assert not (bare / 'ncfb' / 'project.json').exists()

    settings_only = _make_project(projects_dir / 'settings-only')
    _write_settings(settings_only)
    snapshot_service.create_version(settings_only, 'Imported', 'external')
    assert _project_json(settings_only) == _SETTINGS


def test_a_failed_metadata_write_does_not_fail_the_version(projects_dir, monkeypatch):
    project = _make_project(projects_dir / 'app', metadata=_built_metadata('App'))

    def fail(*_args, **_kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(snapshot_service, 'update_project_metadata', fail)

    version = snapshot_service.create_version(project, 'Initial build', 'build')

    assert version['version'] == 0
    assert (project / '.history' / version['timestamp'] / 'metadata.json').is_file()


# --- project_name -------------------------------------------------------------

def test_rename_records_the_typed_name(projects_dir):
    _make_project(projects_dir / 'saas-test', metadata=_built_metadata('SaaS Test'))
    settings_before = {k: v for k, v in _project_json(projects_dir / 'saas-test').items() if k != 'metadata'}

    result = project_service.rename_project('saas-test', '  Pawse Admin ', AppState())

    assert result == {'status': 'ok', 'project_id': 'pawse-admin', 'renamed': True}
    data = _project_json(projects_dir / 'pawse-admin')
    assert data['metadata']['project_name'] == 'Pawse Admin'
    assert data['metadata']['created_started'] == 't0'
    assert {k: v for k, v in data.items() if k != 'metadata'} == settings_before


def test_rename_to_the_same_folder_still_records_the_typed_name(projects_dir):
    _make_project(projects_dir / 'saas-test', metadata=_built_metadata('saas-test'))

    result = project_service.rename_project('saas-test', 'SaaS Test', AppState())

    assert result == {'status': 'ok', 'project_id': 'saas-test', 'renamed': False}
    assert _project_json(projects_dir / 'saas-test')['metadata']['project_name'] == 'SaaS Test'


def test_rename_does_not_backfill_metadata(projects_dir):
    old = _make_project(projects_dir / 'old')
    _write_settings(old)

    project_service.rename_project('old', 'Older', AppState())

    assert _project_json(projects_dir / 'older') == _SETTINGS


def test_duplicate_gets_its_own_name_and_leaves_the_source_alone(projects_dir):
    _make_project(projects_dir / 'saas-test', metadata=_built_metadata('SaaS Test'))
    state = AppState()

    named = project_service.duplicate_project('saas-test', state, new_name=' SaaS Copy ')
    unnamed = project_service.duplicate_project('saas-test', state)
    clash = project_service.duplicate_project('saas-test', state, new_name='SaaS Copy')

    assert (named['project_id'], unnamed['project_id'], clash['project_id']) == (
        'saas-copy', 'saas-test-copy', 'saas-copy-1')
    names = {pid: _project_json(projects_dir / pid)['metadata']['project_name']
             for pid in ('saas-test', 'saas-copy', 'saas-test-copy', 'saas-copy-1')}
    assert names == {'saas-test': 'SaaS Test', 'saas-copy': 'SaaS Copy',
                     'saas-test-copy': 'saas-test-copy', 'saas-copy-1': 'saas-copy-1'}
    # The copy keeps the source's build details.
    assert _project_json(projects_dir / 'saas-copy')['metadata']['model_used'] == 'some-model'


def test_copy_import_gets_its_own_name_and_a_linked_import_is_left_alone(tmp_path, monkeypatch):
    source = _make_project(tmp_path / 'external' / 'shop', metadata=_built_metadata('Shop'))
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    source_before = (source / 'ncfb' / 'project.json').read_bytes()

    copied = project_service.import_project({'path': str(source), 'name': 'Shop Copy', 'copy': True}, AppState())
    unnamed = project_service.import_project({'path': str(source), 'copy': True}, AppState())
    linked = project_service.import_project({'path': str(source), 'name': 'Shop Link', 'copy': False}, AppState())

    assert _project_json(projects / copied['project_id'])['metadata']['project_name'] == 'Shop Copy'
    assert _project_json(projects / unnamed['project_id'])['metadata']['project_name'] == unnamed['project_id'] == 'shop'
    assert (projects / linked['project_id']).is_symlink()
    assert (source / 'ncfb' / 'project.json').read_bytes() == source_before
