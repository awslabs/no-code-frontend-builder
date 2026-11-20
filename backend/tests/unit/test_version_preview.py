# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Version preview: a read-only dev server on a snapshot copy."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

import project_files
import snapshot_service
import version_preview_service as vps
from errors import ApiError
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v1')
    (root / 'node_modules' / '.bin').mkdir(parents=True)
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(project_path: Path) -> AppState:
    st = AppState()
    st.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built'})
    return st


class FakeProc:
    def __init__(self):
        self.killed = False
        self.stderr = None
    def poll(self):
        return None if not self.killed else 0


def _tuple_form(fn):
    """A raised ApiError comes back as the ({'error': ...}, status) tuple it replaced."""
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return exc.to_response()
    return call


_start = _tuple_form(vps.start_version_preview)


def test_rejects_bad_timestamp_and_missing_version(project):
    st = _state(project)
    assert _start('proj', '../../etc', st) == ({'error': 'Invalid snapshot timestamp'}, 400)
    assert _start('proj', '20260101_000000_000000', st) == ({'error': 'Version not found'}, 404)
    assert _start('nope', '20260101_000000_000000', st) == ({'error': 'Project not found'}, 404)


def test_start_links_node_modules_and_records_state(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    assert not (snap / 'node_modules').exists()

    fake = FakeProc()
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(fake, 5555)) as launch:
        result = vps.start_version_preview('proj', v0['timestamp'], st)

    assert result == {'port': 5555, 'url': 'http://127.0.0.1:5555', 'version': 0, 'timestamp': v0['timestamp']}
    assert (snap / 'node_modules').is_symlink() or (snap / 'node_modules').is_dir()
    assert launch.call_args[0][0] == snap
    assert st.get_project('proj')[vps.PREVIEW_KEY]['port'] == 5555


def test_stop_kills_and_unlinks(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    fake = FakeProc()
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(fake, 5555)):
        vps.start_version_preview('proj', v0['timestamp'], st)

    killed: list = []
    with patch('process_manager.kill_process_tree', side_effect=lambda p: killed.append(p)):
        assert vps.stop_version_preview('proj', st, timestamp=v0['timestamp']) == {'status': 'stopped'}
    assert killed == [fake]
    assert not (snap / 'node_modules').exists()
    entry = st.get_project('proj')
    assert entry is not None and vps.PREVIEW_KEY not in entry
    # idempotent
    assert vps.stop_version_preview('proj', st) == {'status': 'stopped'}


def test_switching_versions_stops_the_previous_preview(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    (project / 'src' / 'App.tsx').write_text('v2')
    v1 = snapshot_service.create_version(project, 'second', 'edit')
    procs = [FakeProc(), FakeProc()]
    killed: list = []
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', side_effect=[(procs[0], 5001), (procs[1], 5002)]), \
         patch('process_manager.kill_process_tree', side_effect=lambda p: killed.append(p)):
        vps.start_version_preview('proj', v0['timestamp'], st)
        result = vps.start_version_preview('proj', v1['timestamp'], st)
    assert result['port'] == 5002 and result['version'] == 1
    assert killed == [procs[0]]
    assert not (project / '.history' / v0['timestamp'] / 'project' / 'node_modules').exists()


def test_history_size_ignores_linked_node_modules(project):
    v0 = snapshot_service.create_version(project, 'first', 'build')
    (project / 'node_modules' / 'big.js').write_bytes(b'x' * 100_000)
    before = snapshot_service._dir_size(project / '.history')
    snap = project / '.history' / v0['timestamp'] / 'project'
    assert vps.link_node_modules(snap, project)
    assert snapshot_service._dir_size(project / '.history') == before
    vps.unlink_node_modules(snap)


def test_launch_uses_argument_list_without_shell(project, monkeypatch):
    calls = {}
    class P(FakeProc):
        pass
    def fake_popen(args, **kwargs):
        calls['args'] = args
        calls['kwargs'] = kwargs
        return P()
    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    monkeypatch.setattr(vps, '_port_open', lambda port: True)
    proc, port = vps._launch(project, '/usr/bin/npm')
    assert calls['args'][:4] == ['/usr/bin/npm', 'run', 'dev', '--']
    assert '--strictPort' in calls['args'] and calls['args'][-2:] == ['--host', '127.0.0.1']
    assert calls['kwargs']['shell'] is False and calls['kwargs']['cwd'] == str(project)


@pytest.mark.parametrize('failure', ['spawn', 'probe', 'exited'])
def test_launch_failure_closes_log_and_kills_spawned_process(project, monkeypatch, failure):
    logs = []
    proc = FakeProc()
    killed: list = []

    def popen(*args, **kwargs):
        logs.append(kwargs['stderr'])
        if failure == 'spawn':
            raise OSError('spawn failed')
        if failure == 'exited':
            proc.killed = True
        return proc

    def probe(port):
        raise OSError('probe failed')

    monkeypatch.setattr(vps.subprocess, 'Popen', popen)
    monkeypatch.setattr(vps, '_port_open', probe)
    monkeypatch.setattr('process_manager.kill_process_tree', killed.append)
    with pytest.raises((OSError, RuntimeError)):
        vps._launch(project, '/usr/bin/npm')
    assert logs[0].closed
    assert killed == ([] if failure == 'spawn' else [proc])


# ---------------------------------------------------------------------------
# Ignore boundary
#
# .history/.gitignore is '*' so snapshots stay out of the user's git. Tailwind
# v4's scanner walks UP from its cwd reading ignore files, .git repo or not, so
# a preview server rooted at .history/<ts>/project scans zero source files and
# emits zero utilities — the page serves as raw HTML. The ignore crate stops
# climbing at a .git directory, so an empty one at the snapshot root is the
# boundary. It is in EXCLUDE_PATTERNS, so fingerprints and restores never see it.
# ---------------------------------------------------------------------------

def test_start_places_an_ignore_boundary_at_the_snapshot_root(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    assert (project / '.history' / '.gitignore').read_text().strip() == '*', 'precondition: the ancestor ignore exists'
    assert not (snap / '.git').exists()

    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(FakeProc(), 5555)):
        vps.start_version_preview('proj', v0['timestamp'], st)

    assert (snap / '.git').is_dir()


def test_stop_removes_the_ignore_boundary(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', return_value=(FakeProc(), 5555)):
        vps.start_version_preview('proj', v0['timestamp'], st)
    with patch('process_manager.kill_process_tree'):
        vps.stop_version_preview('proj', st, timestamp=v0['timestamp'])
    assert not (snap / '.git').exists()


def test_failed_launch_removes_the_ignore_boundary(project):
    st = _state(project)
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    with patch.object(vps, 'find_npm_executable', return_value='/usr/bin/npm'), \
         patch.object(vps, '_launch', side_effect=RuntimeError('boom')), \
         pytest.raises(ApiError):
        vps.start_version_preview('proj', v0['timestamp'], st)
    assert not (snap / '.git').exists()
    assert not (snap / 'node_modules').exists()


def test_ignore_boundary_does_not_disturb_the_snapshot_fingerprint(project):
    # restore_version compares the snapshot against the fingerprint taken when
    # it was cut; a stray file inside the snapshot would make it look edited.
    v0 = snapshot_service.create_version(project, 'first', 'build')
    snap = project / '.history' / v0['timestamp'] / 'project'
    before = project_files.project_fingerprint(snap)
    vps.link_ignore_boundary(snap)
    assert project_files.project_fingerprint(snap) == before
    vps.unlink_ignore_boundary(snap)


def test_unlink_ignore_boundary_never_removes_a_real_repo(tmp_path):
    # Only the empty marker we created may be removed. A snapshot that somehow
    # carries a populated .git is the user's data.
    snap = tmp_path / 'snap'
    (snap / '.git').mkdir(parents=True)
    (snap / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
    vps.unlink_ignore_boundary(snap)
    assert (snap / '.git' / 'HEAD').exists()


def _oxide_scanner_dir() -> Path | None:
    """A node_modules holding @tailwindcss/oxide, if one is reachable.

    The template's node_modules is not installed in CI, and the mechanism under
    test is the real Tailwind scanner, so this test skips rather than fakes it.
    """
    import os
    env = os.environ.get('NCFB_TEST_OXIDE_NODE_MODULES')
    candidates = [Path(env)] if env else []
    tpl = Path(__file__).resolve().parents[3] / 'template' / 'frontend-template' / 'node_modules'
    candidates.append(tpl)
    for c in candidates:
        if (c / '@tailwindcss' / 'oxide' / 'package.json').is_file():
            return c
    return None


@pytest.mark.skipif(_oxide_scanner_dir() is None, reason='@tailwindcss/oxide not installed')
def test_tailwind_scanner_finds_snapshot_sources_only_behind_the_boundary(tmp_path):
    # The real mechanism: with the ancestor '*' ignore and no boundary, oxide
    # scans nothing; with the boundary it finds the source files.
    import json
    import shutil
    node_modules = _oxide_scanner_dir()
    node = shutil.which('node')
    if not node:
        pytest.skip('node not on PATH')
    hist = tmp_path / '.history'
    snap = hist / '20260101_000000_000000' / 'project'
    (snap / 'src').mkdir(parents=True)
    (hist / '.gitignore').write_text('*\n')
    (snap / 'src' / 'App.tsx').write_text('export default () => <div className="grid-cols-3 flex" />\n')
    (snap / 'index.html').write_text('<div id="root"></div>\n')
    script = (
        "const {Scanner}=require(process.argv[1]+'/@tailwindcss/oxide');"
        "const s=new Scanner({sources:[{base:process.argv[2],pattern:'**/*',negated:false}]});"
        "const c=s.scan();console.log(JSON.stringify({files:s.files.length,candidates:c.length}))"
    )

    def scan() -> dict:
        out = subprocess.run([node, '-e', script, str(node_modules), str(snap)],
                             capture_output=True, text=True, timeout=60, check=True, cwd=str(snap))
        return json.loads(out.stdout.strip().splitlines()[-1])

    assert scan() == {'files': 0, 'candidates': 0}, 'precondition: the ancestor ignore hides everything'
    vps.link_ignore_boundary(snap)
    result = scan()
    assert result['files'] >= 2 and result['candidates'] >= 2, result
