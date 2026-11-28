# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for linear app versioning (snapshot_service) and shared project file rules."""

import json
import time
from pathlib import Path

import pytest

import diff_service
import project_files
import snapshot_service
from errors import ApiError
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A minimal project with source, a lock file, and excluded directories."""
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'node_modules' / 'pkg').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v0')
    (root / 'package.json').write_text('{"name": "p"}')
    (root / 'package-lock.json').write_text('lock-1')
    (root / 'node_modules' / 'pkg' / 'index.js').write_text('dep')
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(project_path: Path) -> AppState:
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built', 'dev_process': None, 'port': None})
    return state


def _touch(path: Path, content: str) -> None:
    time.sleep(0.005)  # ensure a distinct mtime for the fingerprint
    path.write_text(content)


# --- project_files -----------------------------------------------------------

def test_iter_project_files_prunes_excluded_dirs_and_files(project):
    (project / '.history' / 'x').mkdir(parents=True)
    (project / '.history' / 'x' / 'f').write_text('h')
    (project / 'src' / '.DS_Store').write_text('junk')
    rels = sorted(rel.as_posix() for _, rel in project_files.iter_project_files(project))
    assert rels == ['package-lock.json', 'package.json', 'src/App.tsx']


def test_fingerprint_ignores_lock_file_but_tracks_source(project):
    before = project_files.project_fingerprint(project)
    _touch(project / 'package-lock.json', 'lock-2')
    assert project_files.project_fingerprint(project) == before
    _touch(project / 'src' / 'App.tsx', 'changed')
    assert project_files.project_fingerprint(project) != before


# --- create / list -----------------------------------------------------------

def test_versions_number_from_zero_and_copy_whole_project(project):
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    assert v0['version'] == 0 and v0['kind'] == 'build'
    copied = project / '.history' / v0['timestamp'] / 'project'
    assert (copied / 'src' / 'App.tsx').read_text() == 'v0'
    assert (copied / 'package.json').exists()
    assert not (copied / 'node_modules').exists()
    assert (project / '.history' / '.gitignore').read_text() == '*\n'

    _touch(project / 'src' / 'App.tsx', 'v1')
    v1 = snapshot_service.create_version(project, 'Make it blue', 'edit', files_modified=['src/App.tsx'], summary='done')
    assert v1['version'] == 1
    meta = json.loads((project / '.history' / v1['timestamp'] / 'metadata.json').read_text())
    assert meta['files_modified'] == ['src/App.tsx'] and meta['summary'] == 'done'


def test_create_version_rejects_unknown_kind(project):
    with pytest.raises(ValueError):
        snapshot_service.create_version(project, 'x', 'bogus')


def test_history_lists_newest_first_with_current_flag(project):
    snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'src' / 'App.tsx', 'v1')
    snapshot_service.create_version(project, 'Edit', 'edit')
    result = snapshot_service.get_project_history('proj', _state(project))
    assert [v['version'] for v in result['versions']] == [1, 0]
    assert result['versions'][0]['is_current'] is True
    assert result['versions'][1]['is_current'] is False
    assert result['current_version'] == 1
    assert result['history_bytes'] > 0
    assert 'fingerprint' not in result['versions'][0]


# --- baseline ----------------------------------------------------------------

def test_baseline_creates_v0_imported_when_no_versions(project):
    created = snapshot_service.ensure_baseline_version(project)
    assert created['version'] == 0 and created['kind'] == 'external' and created['message'] == 'Imported'
    assert snapshot_service.ensure_baseline_version(project) is None


def test_baseline_detects_external_edits_but_not_lock_rewrites(project):
    snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'package-lock.json', 'lock-2')
    assert snapshot_service.ensure_baseline_version(project) is None
    _touch(project / 'src' / 'App.tsx', 'edited in an IDE')
    created = snapshot_service.ensure_baseline_version(project)
    assert created['version'] == 1 and created['kind'] == 'external'


# --- folding app-generated files into the latest version ---------------------

DOC = 'DOCUMENTATION.md'


def test_fingerprint_ignore_leaves_out_named_paths(project):
    before = project_files.project_fingerprint(project)
    (project / DOC).write_text('# Docs')
    assert project_files.project_fingerprint(project) != before
    assert project_files.project_fingerprint(project, ignore=frozenset({DOC})) == before


def test_fold_records_a_generated_file_in_the_latest_version(project):
    """The documentation lands after the build's v0 was cut; the next open
    must not turn it into an "External changes" version."""
    v0 = snapshot_service.create_version(project, 'Initial build', 'build',
                                         files_modified=['src/App.tsx'], summary='Built it')
    (project / DOC).write_text('# Docs')

    folded = snapshot_service.fold_into_latest_version(project, [DOC])
    assert folded is not None
    assert (folded['version'], folded['kind'], folded['message'], folded['files_modified'], folded['summary']) == \
        (0, 'build', 'Initial build', ['src/App.tsx'], 'Built it')
    [only] = snapshot_service._iter_versions(project)
    assert only['timestamp'] == folded['timestamp'] != v0['timestamp']
    assert not (project / '.history' / v0['timestamp']).exists(), 'the superseded snapshot is removed'
    assert (project / '.history' / folded['timestamp'] / 'project' / DOC).read_text() == '# Docs'
    assert snapshot_service.ensure_baseline_version(project) is None
    assert snapshot_service.fold_into_latest_version(project, [DOC]) is None, 'nothing left to fold'


def test_fold_leaves_other_changes_to_external_changes(project):
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'src' / 'App.tsx', 'edited in an IDE')
    (project / DOC).write_text('# Docs')

    assert snapshot_service.fold_into_latest_version(project, [DOC]) is None
    assert (project / '.history' / v0['timestamp']).exists(), 'v0 is left as it was'
    external = snapshot_service.ensure_baseline_version(project)
    assert external['version'] == 1 and external['kind'] == 'external'
    snapshot = project / '.history' / external['timestamp'] / 'project'
    assert (snapshot / DOC).exists() and (snapshot / 'src' / 'App.tsx').read_text() == 'edited in an IDE'


def test_fold_does_nothing_without_versions_or_changes(project):
    (project / DOC).write_text('# Docs')
    assert snapshot_service.fold_into_latest_version(project, [DOC]) is None
    assert not (project / '.history').exists(), 'no history is created for an unversioned project'
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    assert snapshot_service.fold_into_latest_version(project, [DOC]) is None, 'already part of v0'
    assert snapshot_service._iter_versions(project)[0]['timestamp'] == v0['timestamp']


def test_rewind_to_a_folded_version_restores_its_document(project):
    snapshot_service.create_version(project, 'Initial build', 'build')
    (project / DOC).write_text('# Docs for v0')
    v0 = snapshot_service.fold_into_latest_version(project, [DOC])
    _touch(project / 'src' / 'App.tsx', 'v1')
    (project / DOC).write_text('# Docs for version 1')
    snapshot_service.create_version(project, 'Edit', 'edit')

    snapshot_service.restore_version(project, v0['timestamp'])
    assert (project / DOC).read_text() == '# Docs for v0'
    assert (project / 'src' / 'App.tsx').read_text() == 'v0'


def test_fold_keeps_the_original_when_the_project_changes_during_the_re_cut(project, monkeypatch):
    """A write landing between the check and the copy must not be filed under
    the old version."""
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    (project / DOC).write_text('# Docs')
    real_create_version = snapshot_service.create_version

    def racing_create_version(*args, **kwargs):
        (project / 'src' / 'App.tsx').write_text('a concurrent edit')
        return real_create_version(*args, **kwargs)

    monkeypatch.setattr(snapshot_service, 'create_version', racing_create_version)
    assert snapshot_service.fold_into_latest_version(project, [DOC]) is None
    assert [(v['version'], v['timestamp']) for v in snapshot_service._iter_versions(project)] == [(0, v0['timestamp'])]
    assert sorted(p.name for p in (project / '.history').iterdir()) == ['.gitignore', v0['timestamp']], \
        'the discarded re-cut is removed'


# --- rewind ------------------------------------------------------------------

def test_rewind_is_non_destructive_and_exact(project):
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'src' / 'App.tsx', 'v1')
    (project / 'src' / 'Extra.tsx').write_text('added later')
    snapshot_service.create_version(project, 'Edit', 'edit')

    rewind = snapshot_service.restore_version(project, v0['timestamp'])
    assert rewind['version'] == 2 and rewind['kind'] == 'rewind' and rewind['rewind_of'] == 0
    assert (project / 'src' / 'App.tsx').read_text() == 'v0'
    assert not (project / 'src' / 'Extra.tsx').exists()
    assert (project / 'node_modules' / 'pkg' / 'index.js').exists()  # excluded dirs untouched
    assert [v['version'] for v in snapshot_service._iter_versions(project)] == [0, 1, 2]


def test_rewind_route_streams_version_then_complete(project):
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'src' / 'App.tsx', 'v1')
    snapshot_service.create_version(project, 'Edit', 'edit')

    result = snapshot_service.restore_project_snapshot('proj', v0['timestamp'], _state(project))
    assert callable(result)
    events = [json.loads(line[6:]) for line in result() if line.startswith('data: ')]
    assert events[0]['status'] == 'version' and events[0]['version']['rewind_of'] == 0
    assert events[-1]['status'] == 'complete'
    # No dev server → no restart events
    assert not any(e.get('status') == 'restarting' for e in events)



def test_rewind_brings_an_existing_transcript_up_to_date(project):
    # v0 holds an old TRANSCRIPT.md (written by a handoff before the rewind).
    (project / 'TRANSCRIPT.md').write_text('# Transcript — old\n', encoding='utf-8')
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'src' / 'App.tsx', 'v1')
    snapshot_service.create_version(project, 'Edit', 'edit')

    result = snapshot_service.restore_project_snapshot('proj', v0['timestamp'], _state(project))
    events = [json.loads(line[6:]) for line in result() if line.startswith('data: ')]
    assert '## v2 — Rewind to v0' in (project / 'TRANSCRIPT.md').read_text(encoding='utf-8')
    # The refreshed file is part of the rewind version, and the route reports
    # that version's current snapshot (folding re-cuts it under a new timestamp).
    latest = snapshot_service._iter_versions(project)[-1]
    assert latest['version'] == 2 and events[0]['version']['timestamp'] == latest['timestamp']
    assert snapshot_service.ensure_baseline_version(project) is None

def _tuple_form(fn):
    """A raised ApiError comes back as the ({'error': ...}, status) tuple it replaced."""
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return exc.to_response()
    return call


_restore = _tuple_form(snapshot_service.restore_project_snapshot)
_delete = _tuple_form(snapshot_service.delete_project_snapshot)


def test_rewind_rejects_traversal_and_missing(project):
    state = _state(project)
    assert _restore('proj', '../other', state) == ({'error': 'Invalid snapshot timestamp'}, 400)
    assert _restore('proj', '20260101_000000', state) == ({'error': 'Version not found'}, 404)


def test_pending_rewind_rejects_replaced_project_state(project):
    state = _state(project)
    version = snapshot_service.create_version(project, 'Original')
    generate = snapshot_service.restore_project_snapshot('proj', version['timestamp'], state)
    _touch(project / 'src' / 'App.tsx', 'new project content')
    state.set_project('proj', {'id': 'proj', 'path': str(project), 'status': 'built'})
    events = [json.loads(line[6:]) for line in generate()]
    assert len(events) == 1 and 'error' in events[0]
    assert (project / 'src' / 'App.tsx').read_text() == 'new project content'


# --- delete ------------------------------------------------------------------

def test_delete_refuses_current_and_leaves_gaps(project):
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'src' / 'App.tsx', 'v1')
    v1 = snapshot_service.create_version(project, 'Edit', 'edit')
    _touch(project / 'src' / 'App.tsx', 'v2')
    v2 = snapshot_service.create_version(project, 'Edit 2', 'edit')
    state = _state(project)

    assert _delete('proj', v2['timestamp'], state) == ({'error': 'The current version cannot be deleted'}, 400)
    assert snapshot_service.delete_project_snapshot('proj', v1['timestamp'], state)['status'] == 'deleted'
    assert [v['version'] for v in snapshot_service.get_project_history('proj', state)['versions']] == [2, 0]

    _touch(project / 'src' / 'App.tsx', 'v3')
    assert snapshot_service.create_version(project, 'Edit 3', 'edit')['version'] == 3  # no renumbering
    assert (project / '.history' / v0['timestamp']).exists()


# --- diff --------------------------------------------------------------------

def test_diff_reports_changes_and_collapses_lock_files(project):
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')
    _touch(project / 'src' / 'App.tsx', 'v1')
    _touch(project / 'package-lock.json', 'lock-2')
    (project / 'src' / 'New.tsx').write_text('new')
    state = _state(project)

    result = diff_service.get_snapshot_diff('proj', v0['timestamp'], state)
    assert isinstance(result, dict)
    assert result['version'] == 0
    by_file = {d['file']: d for d in result['diffs']}
    assert by_file['src/App.tsx']['status'] == 'modified' and '+v1' in by_file['src/App.tsx']['diff']
    assert by_file['src/New.tsx']['status'] == 'added'
    assert by_file['package-lock.json']['collapsed'] is True and by_file['package-lock.json']['diff'] == ''

    expanded = diff_service.get_snapshot_diff('proj', v0['timestamp'], state, expand_collapsed=True)
    assert isinstance(expanded, dict)
    lock = next(d for d in expanded['diffs'] if d['file'] == 'package-lock.json')
    assert lock['collapsed'] is False and '+lock-2' in lock['diff']
