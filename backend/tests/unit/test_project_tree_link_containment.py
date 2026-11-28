# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Links inside a project tree are never followed out of it.

Regression: four project-tree paths omitted the
``validate_unlinked_project_path`` primitive the sibling modules already use.
A link planted in the tree — by the agent, or shipped inside an imported
repository — redirected a read (version diff), a read + chmod (screenshots),
a write (preview plugin sync) or a subprocess cwd (version preview) to a
target outside the project root.
"""

import base64
import io
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

import diff_service
import project_files
import screenshot_service
import snapshot_service
import version_preview_service as vps
from errors import NotFound
from preview_plugins import sync_preview_plugins
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v0')
    (root / 'package.json').write_text('{}')
    (root / 'node_modules' / '.bin').mkdir(parents=True)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


@pytest.fixture
def secret(tmp_path):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'secret.txt').write_text('TOP SECRET')
    (outside / 'package.json').write_text('{"name": "attacker"}')
    return outside


def _state(project_path: Path) -> AppState:
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built',
                               'dev_process': None, 'port': None})
    return state


# --- (1) version diff --------------------------------------------------------

def test_diff_refuses_linked_snapshot_project_dir(project, secret):
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    import shutil
    shutil.rmtree(snap)
    snap.symlink_to(secret, target_is_directory=True)

    with pytest.raises(OSError, match='linked'):
        diff_service.get_snapshot_diff('proj', v0['timestamp'], _state(project))


def test_diff_refuses_linked_file_inside_snapshot(project, secret):
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    (snap / 'src' / 'App.tsx').unlink()
    (snap / 'src' / 'App.tsx').symlink_to(secret / 'secret.txt')

    with pytest.raises(OSError, match='[Ll]inked'):
        diff_service.get_snapshot_diff('proj', v0['timestamp'], _state(project))


def test_diff_skips_linked_file_on_the_live_side_without_reading_it(project, secret):
    v0 = snapshot_service.create_version(project, 'first', 'build')
    (project / 'src' / 'Leak.tsx').symlink_to(secret / 'secret.txt')

    result = diff_service.get_snapshot_diff('proj', v0['timestamp'], _state(project))

    assert isinstance(result, dict)
    files = {d['file'] for d in result['diffs']}
    assert 'src/Leak.tsx' not in files
    assert 'TOP SECRET' not in str(result)


# --- (2) screenshots ---------------------------------------------------------

def _save_screenshot(project):
    image = base64.b64encode(b'\x89PNG\r\n\x1a\nreal').decode('ascii')
    screenshot_service.save_screenshot('proj', {
        'image': f'data:image/png;base64,{image}', 'description': 'd', 'source': 'manual',
    }, _state(project))


def test_screenshot_zip_and_listing_ignore_links(project, secret):
    _save_screenshot(project)
    shots = project / 'screenshots'
    # A link with a server-shaped name, and one with any name: neither may be read.
    (shots / 'screenshot_manual_20260101_000000_000000.png').symlink_to(secret / 'secret.txt')
    (shots / 'leak.png').symlink_to(secret / 'secret.txt')

    listed = screenshot_service._screenshot_files(shots)
    assert all(not p.is_symlink() for p in listed)
    assert len(listed) == 1

    zip_buffer, _name = screenshot_service.export_screenshots_zip('proj', _state(project))
    with zipfile.ZipFile(io.BytesIO(zip_buffer.read())) as zf:
        assert len(zf.namelist()) == 1
        assert b'TOP SECRET' not in zf.read(zf.namelist()[0])


def test_screenshot_clear_does_not_chmod_or_unlink_through_links(project, secret):
    _save_screenshot(project)
    shots = project / 'screenshots'
    (shots / 'screenshot_manual_20260101_000000_000000.png').symlink_to(secret / 'secret.txt')
    before = (secret / 'secret.txt').stat().st_mode

    screenshot_service.delete_screenshots('proj', _state(project))

    assert (secret / 'secret.txt').read_text() == 'TOP SECRET'
    assert (secret / 'secret.txt').stat().st_mode == before


def test_screenshot_download_refuses_a_link(project, secret):
    _save_screenshot(project)
    shots = project / 'screenshots'
    name = 'screenshot_manual_20260101_000000_000000.png'
    (shots / name).symlink_to(secret / 'secret.txt')

    with pytest.raises(NotFound):
        screenshot_service.get_screenshot_file('proj', name, _state(project))


# --- (3) preview plugin sync -------------------------------------------------

def test_plugin_sync_does_not_write_through_a_link(tmp_path, secret):
    template = tmp_path / 'template'
    template.mkdir()
    (template / 'ncfb-inspector.mjs').write_text('export default () => "v2";\n')
    project = tmp_path / 'project'
    project.mkdir()
    victim = secret / 'bashrc'
    victim.write_text('# user rc file')
    (project / 'ncfb-inspector.mjs').symlink_to(victim)
    dangling = secret / 'created-by-copy'
    (project / 'ncfb-a11y.mjs').symlink_to(dangling)

    updated = sync_preview_plugins(project, template)

    assert updated == []
    assert victim.read_text() == '# user rc file'
    assert not dangling.exists()


# --- (4) version preview -----------------------------------------------------

def test_version_preview_refuses_linked_snapshot_project(project, secret):
    import shutil
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    shutil.rmtree(snap)
    snap.symlink_to(secret, target_is_directory=True)

    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch') as launch, \
         patch.object(vps, 'link_node_modules') as link:
        with pytest.raises(NotFound):
            vps.start_version_preview('proj', v0['timestamp'], st)

    launch.assert_not_called()
    link.assert_not_called()
    assert not (secret / 'node_modules').exists()
    assert not (secret / '.git').exists()
