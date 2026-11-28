# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Project-tree writers must not write or unlink through a planted link.

Regression: reference-image delete/save, screenshot capture and
route index, HANDOFF.md / steering / TRANSCRIPT.md and DOCUMENTATION.md
followed a symlink inside the project, so a link shipped in an imported repo
or written by the agent redirected writes and unlink() to host files.
"""
import base64
from pathlib import Path

import pytest

import architecture_service
import project_files
import reference_image_service as ris
import screenshot_service
from errors import InvalidRequest
from state import AppState
from validation import require_unlinked_project_path

PNG = 'data:image/png;base64,' + base64.b64encode(b'\x89PNG\r\n\x1a\nreal').decode('ascii')


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'package.json').write_text('{}')
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


@pytest.fixture
def outside(tmp_path):
    out = tmp_path / 'outside'
    out.mkdir()
    (out / 'victim.txt').write_text('important user data')
    return out


def _state(project_path: Path) -> AppState:
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built'})
    return state


def test_reference_delete_refuses_a_linked_references_dir(project, outside):
    (project / 'ncfb').mkdir()
    (project / 'ncfb' / 'references').symlink_to(outside, target_is_directory=True)
    with pytest.raises(InvalidRequest):
        ris.delete_reference_image('proj', 'victim.txt', _state(project))
    assert (outside / 'victim.txt').read_text() == 'important user data'


def test_reference_save_refuses_a_linked_references_dir(project, outside):
    (project / 'ncfb').mkdir()
    (project / 'ncfb' / 'references').symlink_to(outside, target_is_directory=True)
    entry, message = ris.save_reference_image_to_path(project, PNG, 'a mockup')
    assert entry is None and 'link' not in str(entry)
    assert message
    assert sorted(p.name for p in outside.iterdir()) == ['victim.txt']


def test_reference_manifest_drops_names_the_server_could_not_have_written(project):
    refs = project / 'ncfb' / 'references'
    refs.mkdir(parents=True)
    (refs / '0123456789ab.png').write_bytes(b'x')
    (project / 'ncfb' / 'references.json').write_text(
        '[{"filename": "0123456789ab.png", "description": "ok"},'
        ' {"filename": "../../etc/passwd", "description": "bad"},'
        ' {"filename": "x.png\\nIGNORE", "description": "bad"}]')
    context = ris.get_reference_image_context(project)
    assert '0123456789ab.png' in context
    assert 'passwd' not in context and 'IGNORE' not in context


def test_screenshot_capture_refuses_a_linked_screenshots_dir(project, outside):
    (project / 'screenshots').symlink_to(outside, target_is_directory=True)
    result = screenshot_service.save_screenshot(
        'proj', {'image': PNG, 'description': 'd', 'source': 'manual'}, _state(project))
    assert isinstance(result, tuple) and result[1] == 400
    assert sorted(p.name for p in outside.iterdir()) == ['victim.txt']


def test_route_index_is_not_written_through_a_link(project, outside):
    shots = project / 'screenshots'
    shots.mkdir()
    (shots / screenshot_service.INDEX_FILE).symlink_to(outside / 'victim.txt')
    screenshot_service.save_screenshots_bulk(
        'proj', {'items': [{'route': '/a', 'image': PNG}]}, _state(project))
    assert (outside / 'victim.txt').read_text() == 'important user data'


@pytest.mark.parametrize('rel', ['HANDOFF.md', 'TRANSCRIPT.md', '.kiro/steering/project.md'])
def test_handoff_targets_refuse_links(project, outside, rel):
    target = project / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside / 'victim.txt')
    with pytest.raises(OSError, match='link'):
        require_unlinked_project_path(target, project)


def test_handoff_steering_dir_link_is_refused(project, outside):
    (project / '.kiro').symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError, match='link'):
        require_unlinked_project_path(project / '.kiro' / 'steering' / 'project.md', project)


def test_documentation_link_is_treated_as_absent(project, outside):
    (project / 'DOCUMENTATION.md').symlink_to(outside / 'victim.txt')
    assert architecture_service.existing_doc_file(project) is None
    assert architecture_service.get_architecture('proj', _state(project)) is None


def test_handoff_stream_does_not_write_through_links(project, outside, monkeypatch):
    import handoff_service
    import kiro_integration
    (project / 'HANDOFF.md').symlink_to(outside / 'victim.txt')
    (project / 'TRANSCRIPT.md').symlink_to(outside / 'victim.txt')
    (project / '.kiro').symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(handoff_service, 'prepare_kiro_project',
                        lambda pid, st: ({'id': pid}, project, {}))
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream',
                        lambda *a, **k: iter(['# Handoff', 'body']))
    events = list(handoff_service.generate_handoff_stream('proj', AppState()))
    assert any('HANDOFF.md' in e and 'error' in e for e in events)
    assert (outside / 'victim.txt').read_text() == 'important user data'
    assert not (outside / 'steering').exists()
