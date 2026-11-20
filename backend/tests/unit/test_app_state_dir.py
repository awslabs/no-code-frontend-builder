# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ``ncfb/`` app-state directory: settings, reference images and the saved
design critique all live under ``<project>/ncfb``."""

import json
import os
import sys

import pytest

import design_critique_service
import project_files
import reference_image_service
import settings_service
from project_files import APP_STATE_DIR, SELF_IGNORE, app_state_dir, ensure_app_state_dir, iter_project_files

_PNG = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    root = tmp_path / 'projects' / 'demo'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default () => null\n')
    return root


def test_app_state_dir_is_not_hidden_and_named_ncfb(project):
    assert APP_STATE_DIR == 'ncfb'
    assert not APP_STATE_DIR.startswith('.')
    assert app_state_dir(project) == project / 'ncfb'
    # Asking for the path creates nothing.
    assert not (project / 'ncfb').exists()


def test_ensure_creates_dir_with_self_ignore(project):
    state = ensure_app_state_dir(project)
    assert state.is_dir()
    assert (state / '.gitignore').read_text() == SELF_IGNORE
    # Idempotent, and a user edit to the ignore file is kept.
    (state / '.gitignore').write_text('custom\n')
    ensure_app_state_dir(project)
    assert (state / '.gitignore').read_text() == 'custom\n'


@pytest.mark.skipif(sys.platform == 'win32', reason='symlink creation needs privileges on Windows')
def test_ensure_refuses_linked_state_dir(project, tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (project / 'ncfb').symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        ensure_app_state_dir(project)
    assert not (outside / '.gitignore').exists()


def test_project_settings_live_in_ncfb(project):
    assert settings_service.project_settings_path(project) == project / 'ncfb' / 'project.json'
    assert settings_service.load_project_settings(project) is None

    settings_service.save_project_settings(project, {'component_lib': 'antd', 'theme_mode': 'dark'})
    stored = json.loads((project / 'ncfb' / 'project.json').read_text())
    assert stored['component_lib'] == 'antd' and stored['theme_mode'] == 'dark'
    assert (project / 'ncfb' / '.gitignore').read_text() == SELF_IGNORE

    loaded = settings_service.load_project_settings(project)
    assert loaded is not None and loaded['component_lib'] == 'antd'


def test_reference_images_live_in_ncfb_and_name_it_in_the_prompt(project):
    entry, err = reference_image_service.save_reference_image_to_path(
        project, 'data:image/png;base64,' + _PNG, 'header mockup')
    assert err is None
    assert (project / 'ncfb' / 'references' / entry['filename']).is_file()
    assert json.loads((project / 'ncfb' / 'references.json').read_text())[0]['filename'] == entry['filename']
    assert (project / 'ncfb' / '.gitignore').read_text() == SELF_IGNORE
    context = reference_image_service.get_reference_image_context(project)
    assert f'"header mockup" — file: ncfb/references/{entry["filename"]}' in context


def test_design_critique_saves_under_ncfb(project):
    design_critique_service._save(project, [], '2026-10-12T00:00:00Z')
    saved = project / 'ncfb' / 'design-critique.json'
    assert json.loads(saved.read_text()) == {'findings': [], 'created_at': '2026-10-12T00:00:00Z'}
    assert (project / 'ncfb' / '.gitignore').read_text() == SELF_IGNORE


def test_app_state_never_counts_as_project_source(project):
    ensure_app_state_dir(project)
    (project / 'ncfb' / 'project.json').write_text('{}')
    rels = {str(rel).replace(os.sep, '/') for _abs, rel in iter_project_files(project)}
    assert rels == {'src/App.tsx'}
    assert project_files.APP_STATE_DIR in project_files.EXCLUDE_PATTERNS
