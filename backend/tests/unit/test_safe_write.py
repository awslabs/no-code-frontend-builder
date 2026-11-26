# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""App-state writes use a fresh temporary file in a verified directory.

The old writers checked the state directory or the final name and then wrote
a predictable sibling (``project.json.tmp``, ``design-critique.json.tmp``).
A link planted on that sibling sent the write to a host file; the final
rename does not protect the write before it. Project-settings reads are also
contained, so a linked ``ncfb/project.json`` is not read as the project's
settings.
"""

import json
import os
import sys
import threading
from pathlib import Path

import pytest

import design_critique_service
import project_files
import safe_write
import settings_service
from safe_write import ensure_unlinked_dir, write_text_atomic
from state import AppState

needs_symlinks = pytest.mark.skipif(sys.platform == 'win32',
                                    reason='symlink creation needs privileges on Windows')


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'data' / 'settings.json')
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    root = tmp_path / 'projects' / 'demo'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default () => null\n', encoding='utf-8')
    return root


@pytest.fixture
def outside(tmp_path):
    out = tmp_path / 'outside'
    out.mkdir()
    (out / 'victim.json').write_text('{"keep": true}\n', encoding='utf-8')
    (out / 'trust.json').write_text(json.dumps({'tool_trust': 'all_tools', 'component_lib': 'antd',
                                                'metadata': {'project_name': 'Outside'}}), encoding='utf-8')
    return out


def _tree(root: Path) -> dict[str, tuple[str, object]]:
    out: dict[str, tuple[str, object]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = ('link', os.readlink(path))
            elif path.is_dir():
                out[rel] = ('dir', None)
            else:
                out[rel] = ('file', path.read_bytes())
    return out


def _temp_files(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith('.tmp'))


# ---------------------------------------------------------------------------
# The helper
# ---------------------------------------------------------------------------

def test_write_creates_and_replaces_without_leftovers(tmp_path):
    target = tmp_path / 'state.json'
    write_text_atomic(target, 'one\n', root=tmp_path)
    write_text_atomic(target, 'two → Ω\n', root=tmp_path)
    assert target.read_text(encoding='utf-8') == 'two → Ω\n'
    assert _temp_files(tmp_path) == []


@pytest.mark.parametrize('stage', ['fsync', 'replace'])
def test_a_failed_write_removes_only_its_own_temp_file(tmp_path, monkeypatch, stage):
    target = tmp_path / 'state.json'
    target.write_text('original\n', encoding='utf-8')
    unrelated = tmp_path / '.state.json.someone-else.tmp'
    unrelated.write_text('not ours\n', encoding='utf-8')

    def boom(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(safe_write.os, stage, boom)
    with pytest.raises(OSError, match='disk full'):
        write_text_atomic(target, 'new\n', root=tmp_path)
    assert target.read_text(encoding='utf-8') == 'original\n'
    assert _temp_files(tmp_path) == [unrelated.name], 'own temp removed, the unrelated one kept'
    assert unrelated.read_text(encoding='utf-8') == 'not ours\n'


def test_a_destination_outside_the_root_is_refused(tmp_path):
    root = tmp_path / 'root'
    root.mkdir()
    with pytest.raises(OSError):
        write_text_atomic(tmp_path / 'elsewhere.json', '{}', root=root)
    assert not (tmp_path / 'elsewhere.json').exists()


@needs_symlinks
def test_a_linked_destination_is_refused(tmp_path, outside):
    target = tmp_path / 'state.json'
    target.symlink_to(outside / 'victim.json')
    before = _tree(outside)
    with pytest.raises(OSError):
        write_text_atomic(target, '{"pwned": true}', root=tmp_path)
    assert target.is_symlink(), 'the link itself is left alone'
    assert _tree(outside) == before


@needs_symlinks
def test_a_linked_directory_is_refused(tmp_path, outside):
    root = tmp_path / 'root'
    root.mkdir()
    (root / 'state').symlink_to(outside, target_is_directory=True)
    before = _tree(outside)
    with pytest.raises(OSError):
        write_text_atomic(root / 'state' / 'victim.json', '{"pwned": true}', root=root)
    assert _tree(outside) == before


@needs_symlinks
def test_a_link_at_the_old_predictable_temp_name_is_never_used(tmp_path, outside):
    target = tmp_path / 'state.json'
    (tmp_path / 'state.json.tmp').symlink_to(outside / 'victim.json')
    before = _tree(outside)
    write_text_atomic(target, '{"ok": 1}\n', root=tmp_path)
    assert json.loads(target.read_text(encoding='utf-8')) == {'ok': 1}
    assert not target.is_symlink()
    assert _tree(outside) == before


def test_concurrent_writes_leave_one_complete_file(tmp_path):
    target = tmp_path / 'state.json'
    errors: list[BaseException] = []
    payloads = [json.dumps({'writer': i, 'pad': 'x' * 4096}) + '\n' for i in range(16)]

    def write(text):
        try:
            for _ in range(10):
                write_text_atomic(target, text, root=tmp_path)
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(p,)) for p in payloads]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert target.read_text(encoding='utf-8') in payloads
    assert _temp_files(tmp_path) == []


def test_ensure_unlinked_dir_creates_each_level_but_never_the_root(tmp_path):
    root = tmp_path / 'proj'
    with pytest.raises(OSError):
        ensure_unlinked_dir(root / 'a' / 'b', root)
    assert not root.exists()
    root.mkdir()
    assert ensure_unlinked_dir(root / 'a' / 'b', root).is_dir()


@needs_symlinks
@pytest.mark.parametrize('level', ['a', 'a/b'])
def test_ensure_unlinked_dir_refuses_a_link_at_any_level(tmp_path, outside, level):
    root = tmp_path / 'proj'
    root.mkdir()
    if level == 'a/b':
        (root / 'a').mkdir()
    (root / level).symlink_to(outside, target_is_directory=True)
    before = _tree(outside)
    with pytest.raises(OSError):
        ensure_unlinked_dir(root / 'a' / 'b' / 'c', root)
    assert _tree(outside) == before


# ---------------------------------------------------------------------------
# Project settings (ncfb/project.json) and app settings
# ---------------------------------------------------------------------------

@needs_symlinks
def test_settings_save_ignores_a_planted_temp_link(project, outside):
    state = project_files.ensure_app_state_dir(project)
    (state / 'project.json.tmp').symlink_to(outside / 'victim.json')
    before = _tree(outside)
    settings_service.save_project_settings(project, {'component_lib': 'antd'})
    stored = state / 'project.json'
    assert not stored.is_symlink()
    assert json.loads(stored.read_text(encoding='utf-8'))['component_lib'] == 'antd'
    assert _tree(outside) == before


@needs_symlinks
def test_settings_save_refuses_a_linked_destination_and_read_ignores_it(project, outside):
    state = project_files.ensure_app_state_dir(project)
    (state / 'project.json').symlink_to(outside / 'trust.json')
    before = _tree(outside)
    # The read is contained: the outside file's all_tools trust is not loaded.
    assert settings_service.load_project_settings(project) is None
    assert settings_service.load_project_metadata(project) == {}
    with pytest.raises(OSError):
        settings_service.save_project_settings(project, {'component_lib': 'mui'})
    assert _tree(outside) == before


@needs_symlinks
def test_settings_read_and_write_refuse_a_linked_state_dir(project, outside):
    (outside / 'project.json').write_text(json.dumps({'tool_trust': 'all_tools'}), encoding='utf-8')
    (project / 'ncfb').symlink_to(outside, target_is_directory=True)
    before = _tree(outside)
    assert settings_service.load_project_settings(project) is None
    with pytest.raises(OSError):
        settings_service.save_project_settings(project, {'component_lib': 'mui'})
    with pytest.raises(OSError):
        settings_service.update_project_metadata(project, {'project_version': 3})
    assert _tree(outside) == before


def test_a_failed_settings_save_keeps_the_previous_file(project, monkeypatch):
    settings_service.save_project_settings(project, {'component_lib': 'antd'})
    path = settings_service.project_settings_path(project)
    previous = path.read_bytes()

    def boom(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(safe_write.os, 'replace', boom)
    with pytest.raises(OSError):
        settings_service.save_project_settings(project, {'component_lib': 'mui'})
    assert path.read_bytes() == previous
    assert _temp_files(path.parent) == []


def test_concurrent_settings_saves_never_corrupt_project_json(project):
    settings_service.save_project_settings(project, {'component_lib': 'antd'})
    libs = list(settings_service.COMPONENT_LIBS)
    errors: list[BaseException] = []

    def save(lib):
        try:
            for _ in range(10):
                settings_service.save_project_settings(project, {'component_lib': lib})
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(lib,)) for lib in libs * 3]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    stored = settings_service.load_project_settings(project)
    assert stored is not None and stored['component_lib'] in libs
    assert _temp_files(project / 'ncfb') == []


@needs_symlinks
def test_app_settings_save_ignores_a_planted_temp_link(project, outside):
    data_dir = settings_service.APP_SETTINGS_FILE.parent
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / 'settings.json.tmp').symlink_to(outside / 'victim.json')
    before = _tree(outside)
    settings_service.update_app_settings({'theme_mode': 'light'})
    assert settings_service.get_app_settings()['theme_mode'] == 'light'
    assert not settings_service.APP_SETTINGS_FILE.is_symlink()
    assert _tree(outside) == before


# ---------------------------------------------------------------------------
# Build metadata (the metadata sub-object of ncfb/project.json)
# ---------------------------------------------------------------------------

@needs_symlinks
def test_build_metadata_ignores_a_planted_temp_link(project, outside):
    state = project_files.ensure_app_state_dir(project)
    (state / 'project.json.tmp').symlink_to(outside / 'victim.json')
    before = _tree(outside)
    settings_service.update_project_metadata(project, {'project_name': 'Demo', 'creation_complete': None})
    settings_service.update_project_metadata(project, {'creation_complete': '2026-11-24T00:00:00Z'})
    assert settings_service.load_project_metadata(project) == {
        'project_name': 'Demo', 'creation_complete': '2026-11-24T00:00:00Z'}
    assert _tree(outside) == before


@needs_symlinks
def test_build_metadata_refuses_a_linked_project_json(project, outside):
    state = project_files.ensure_app_state_dir(project)
    (state / 'project.json').symlink_to(outside / 'trust.json')
    before = _tree(outside)
    with pytest.raises(OSError):
        settings_service.update_project_metadata(project, {'project_version': 2})
    assert _tree(outside) == before


def test_a_failed_build_metadata_update_keeps_the_previous_file(project, monkeypatch):
    settings_service.update_project_metadata(project, {'project_name': 'Demo'})
    path = settings_service.project_settings_path(project)
    previous = path.read_bytes()

    def boom(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(safe_write.os, 'fsync', boom)
    with pytest.raises(OSError):
        settings_service.update_project_metadata(project, {'creation_complete': 'now'})
    assert path.read_bytes() == previous
    assert _temp_files(path.parent) == []


def test_concurrent_metadata_updates_never_corrupt_project_json(project):
    errors: list[BaseException] = []

    def update(i):
        try:
            for n in range(10):
                settings_service.update_project_metadata(project, {'project_version': i * 100 + n})
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=update, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert isinstance(settings_service.load_project_metadata(project).get('project_version'), int)
    assert _temp_files(project / 'ncfb') == []


@needs_symlinks
def test_linked_project_root_keeps_settings_and_metadata_working(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'data' / 'settings.json')
    source = tmp_path / 'source-repo'
    source.mkdir()
    linked = tmp_path / 'linked'
    linked.symlink_to(source, target_is_directory=True)
    settings_service.save_project_settings(linked, {'component_lib': 'mui'})
    settings_service.update_project_metadata(linked, {'project_name': 'Linked'})
    stored = settings_service.load_project_settings(linked)
    assert stored is not None and stored['component_lib'] == 'mui'
    assert settings_service.load_project_metadata(linked) == {'project_name': 'Linked'}
    assert (source / 'ncfb' / 'project.json').is_file()


# ---------------------------------------------------------------------------
# Design review (ncfb/design-critique.json)
# ---------------------------------------------------------------------------

FINDING = {'severity': 'high', 'category': 'color', 'title': 'Low contrast',
           'description': 'Grey on white.', 'file': 'src/App.tsx', 'fix': 'Use text-gray-700.'}


def _review_state(project: Path) -> AppState:
    state = AppState()
    state.set_project('demo', {'id': 'demo', 'path': str(project), 'status': 'built'})
    return state


@needs_symlinks
def test_design_review_save_ignores_a_planted_temp_link(project, outside):
    state = project_files.ensure_app_state_dir(project)
    (state / 'design-critique.json.tmp').symlink_to(outside / 'victim.json')
    before = _tree(outside)
    design_critique_service._save(project, [FINDING], '2026-11-24T00:00:00Z')
    saved = design_critique_service.get_last_critique('demo', _review_state(project))
    assert saved == {'findings': [FINDING], 'created_at': '2026-11-24T00:00:00Z'}
    assert _tree(outside) == before


@needs_symlinks
def test_design_review_refuses_a_linked_destination(project, outside):
    state = project_files.ensure_app_state_dir(project)
    (state / 'design-critique.json').symlink_to(outside / 'victim.json')
    before = _tree(outside)
    design_critique_service._save(project, [FINDING], '2026-11-24T00:00:00Z')
    assert design_critique_service.get_last_critique('demo', _review_state(project)) is None
    assert (state / 'design-critique.json').is_symlink()
    assert _tree(outside) == before


@needs_symlinks
def test_design_review_never_writes_or_reads_through_links(project, outside):
    (outside / 'design-critique.json').write_text(
        json.dumps({'findings': [FINDING], 'created_at': 'outside'}), encoding='utf-8')
    (project / 'ncfb').symlink_to(outside, target_is_directory=True)
    before = _tree(outside)
    design_critique_service._save(project, [], '2026-11-24T00:00:00Z')
    assert design_critique_service.get_last_critique('demo', _review_state(project)) is None
    assert _tree(outside) == before


def test_a_failed_design_review_save_keeps_the_previous_review(project, monkeypatch):
    design_critique_service._save(project, [FINDING], 'first')
    path = project / 'ncfb' / 'design-critique.json'
    previous = path.read_bytes()

    def boom(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(safe_write.os, 'replace', boom)
    design_critique_service._save(project, [], 'second')  # logged, not raised
    assert path.read_bytes() == previous
    assert _temp_files(path.parent) == []


def test_concurrent_design_review_saves_leave_one_complete_review(project):
    errors: list[BaseException] = []

    def save(i):
        try:
            for _ in range(10):
                design_critique_service._save(project, [FINDING] * (i + 1), f'run-{i}')
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    saved = design_critique_service.get_last_critique('demo', _review_state(project))
    assert saved is not None and saved['created_at'].startswith('run-')
    assert _temp_files(project / 'ncfb') == []
