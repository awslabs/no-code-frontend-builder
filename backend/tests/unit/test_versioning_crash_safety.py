# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Crash-safety for the version store: a failure mid-operation must leave
either the old state or the complete new state — never a half-version, a
lost version, or a half-empty project."""

import shutil
import errno
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import snapshot_service as svc


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v-one')
    (root / 'package.json').write_text('{}')
    return root


def _versions(root):
    return svc._iter_versions(root)


def test_failed_cut_leaves_no_half_version(project, monkeypatch):
    svc.create_version(project, 'base', 'build')

    def exploding_copy(src, dest):
        (dest / 'src').mkdir(parents=True)
        (dest / 'src' / 'App.tsx').write_text('partial')
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(svc, '_copy_project', exploding_copy)
    with pytest.raises(OSError):
        svc.create_version(project, 'doomed', 'edit')

    versions = _versions(project)
    assert [v['message'] for v in versions] == ['base']
    # no stage or orphan dirs visible in history
    leftovers = [d.name for d in (project / '.history').iterdir()
                 if d.is_dir() and not svc._is_valid_snapshot_timestamp(d.name)]
    assert leftovers == [], leftovers


@pytest.mark.parametrize('winerror', [5, 32, 33])
def test_windows_snapshot_publication_retries_without_recopying(project, monkeypatch, winerror):
    real_rename = Path.rename
    real_copy = svc._copy_project
    publications = []
    copies = []
    sleeps: list[float] = []
    monkeypatch.setattr(svc, 'IS_WINDOWS', True)
    monkeypatch.setattr(svc.time, 'sleep', sleeps.append)

    def tracked_copy(source, destination):
        copies.append(destination)
        return real_copy(source, destination)

    def busy_rename(source, destination):
        publications.append((source, destination))
        assert _versions(project) == []
        if len(publications) < 3:
            error = PermissionError(errno.EACCES, 'Temporary Windows handle')
            monkeypatch.setattr(error, 'winerror', winerror, raising=False)
            raise error
        return real_rename(source, destination)

    monkeypatch.setattr(svc, '_copy_project', tracked_copy)
    monkeypatch.setattr(Path, 'rename', busy_rename)
    version = svc.create_version(project, 'initial', 'build')

    assert len(copies) == 1
    assert len(set(publications)) == 1
    assert len(publications) == 3
    assert sleeps == list(svc._SNAPSHOT_RENAME_DELAYS[:2])
    assert [v['version'] for v in _versions(project)] == [0]
    assert version['timestamp'] == publications[-1][1].name
    assert not list((project / '.history').glob('.stage-*'))


def test_persistent_windows_rename_denial_keeps_previous_version(project, monkeypatch):
    original = svc.create_version(project, 'original', 'build')
    (project / 'src' / 'App.tsx').write_text('new source')
    attempts = []
    sleeps: list[float] = []
    records = []
    monkeypatch.setattr(svc, 'IS_WINDOWS', True)
    monkeypatch.setattr(svc.time, 'sleep', sleeps.append)
    monkeypatch.setattr(svc, '_record_project_version', lambda *args: records.append(args))
    error = PermissionError(errno.EACCES, 'Persistent denial')
    monkeypatch.setattr(error, 'winerror', 5, raising=False)

    def denied(source, destination):
        attempts.append((source, destination))
        raise error

    monkeypatch.setattr(Path, 'rename', denied)
    with pytest.raises(PermissionError) as caught:
        svc.create_version(project, 'cannot publish')

    assert caught.value is error
    assert len(attempts) == len(svc._SNAPSHOT_RENAME_DELAYS) + 1
    assert len(set(attempts)) == 1
    assert sleeps == list(svc._SNAPSHOT_RENAME_DELAYS)
    assert records == []
    assert _versions(project) == [original]
    assert (project / 'src' / 'App.tsx').read_text() == 'new source'
    assert not list((project / '.history').glob('.stage-*'))


@pytest.mark.parametrize('windows,winerror', [(False, 5), (True, None), (True, 183)])
def test_other_rename_errors_are_not_retried(project, monkeypatch, windows, winerror):
    attempts = []
    sleeps: list[float] = []
    monkeypatch.setattr(svc, 'IS_WINDOWS', windows)
    monkeypatch.setattr(svc.time, 'sleep', sleeps.append)
    error = OSError(errno.EACCES, 'Not a transient Windows rename')
    if winerror is not None:
        monkeypatch.setattr(error, 'winerror', winerror, raising=False)

    def denied(source, destination):
        attempts.append((source, destination))
        raise error

    monkeypatch.setattr(Path, 'rename', denied)
    with pytest.raises(OSError) as caught:
        svc.create_version(project, 'cannot publish')

    assert caught.value is error
    assert len(attempts) == 1
    assert sleeps == []
    assert _versions(project) == []
    assert not list((project / '.history').glob('.stage-*'))


def test_coalesce_crash_window_keeps_a_version(project, monkeypatch):
    first = svc.create_or_coalesce_text_edit_version(project, 'src/App.tsx')
    (project / 'src' / 'App.tsx').write_text('v-two')

    # Simulate a crash AFTER the replacement is cut but BEFORE the superseded
    # snapshot is deleted: both snapshots exist with the same version number.
    real_rmtree = shutil.rmtree
    monkeypatch.setattr(svc.shutil, 'rmtree', lambda *a, **k: None)
    second = svc.create_or_coalesce_text_edit_version(project, 'src/App.tsx')
    monkeypatch.setattr(svc.shutil, 'rmtree', real_rmtree)

    assert second['version'] == first['version']
    dirs = [d for d in (project / '.history').iterdir()
            if d.is_dir() and svc._is_valid_snapshot_timestamp(d.name)]
    assert len(dirs) == 2  # crash left both on disk

    versions = _versions(project)
    assert len(versions) == 1  # deduped: the newer snapshot wins
    assert versions[0]['timestamp'] == second['timestamp']
    restored = (project / '.history' / versions[0]['timestamp'] / 'project' / 'src' / 'App.tsx').read_text()
    assert restored == 'v-two'


def test_rewind_failure_recovers_pre_rewind_state(project, monkeypatch):
    v0 = svc.create_version(project, 'v0', 'build')
    (project / 'src' / 'App.tsx').write_text('current-state')

    tripped = {'done': False}
    real_copy = svc._copy_project

    def flaky_copy(src, dest):
        # The first copy INTO the live project (snapshot -> project) dies
        # mid-way; snapshot cuts (dest under .history) and the recovery copy
        # succeed.
        if dest == project and not tripped['done']:
            tripped['done'] = True
            (project / 'src').mkdir(exist_ok=True)
            (project / 'src' / 'App.tsx').write_text('half-restored')
            raise OSError(28, 'No space left on device')
        return real_copy(src, dest)

    # capture pre-rewind state with the REAL copier, then make restores flaky
    monkeypatch.setattr(svc, '_copy_project', flaky_copy)
    # ensure_baseline_version cut happens inside restore_version via create_version,
    # which stages with _copy_project too — let those succeed (dest != project).

    with pytest.raises(OSError):
        svc.restore_version(project, v0['timestamp'])

    # live project recovered to its pre-rewind content, not half-restored
    assert (project / 'src' / 'App.tsx').read_text() == 'current-state'


def test_duplicate_versions_dedupe_prefers_newer_timestamp(project):
    svc.create_version(project, 'one', 'build')
    (project / 'src' / 'App.tsx').write_text('later')
    meta2 = svc.create_version(project, 'two', 'edit', _reuse_version=0)
    versions = _versions(project)
    assert len(versions) == 1
    assert versions[0]['message'] == 'two'
    assert versions[0]['timestamp'] == meta2['timestamp']


@pytest.mark.parametrize('error_number', [errno.EACCES, errno.EIO, errno.ENOSPC])
def test_copy_error_discards_snapshot_and_aborts_rewind(project, monkeypatch, error_number):
    original = svc.create_version(project, 'original', 'build')
    (project / 'src' / 'App.tsx').write_text('unsaved current work')
    real_copy = svc.shutil.copy2

    def unreadable(src, dest, *args, **kwargs):
        if src == project / 'src' / 'App.tsx':
            raise OSError(error_number, 'simulated read failure')
        return real_copy(src, dest, *args, **kwargs)

    monkeypatch.setattr(svc.shutil, 'copy2', unreadable)
    with pytest.raises(OSError):
        svc.create_version(project, 'failed')
    with pytest.raises(OSError):
        svc.restore_version(project, original['timestamp'])

    assert [v['message'] for v in _versions(project)] == ['original']
    assert (project / 'src' / 'App.tsx').read_text() == 'unsaved current work'
    assert not list((project / '.history').glob('.stage-*'))


def test_unreadable_directory_is_not_silently_omitted(project, monkeypatch):
    real_scandir = os.scandir

    def unreadable(path):
        if not isinstance(path, int) and Path(path) == project / 'src':
            raise PermissionError(errno.EACCES, 'unreadable directory')
        return real_scandir(path)

    monkeypatch.setattr(os, 'scandir', unreadable)
    with pytest.raises(PermissionError):
        svc.create_version(project, 'must fail')
    assert _versions(project) == []


def test_incomplete_existing_snapshot_is_not_reused_or_restored(project):
    incomplete = svc.create_version(project, 'incomplete')
    source = project / '.history' / incomplete['timestamp'] / 'project'
    (source / 'src' / 'App.tsx').unlink()
    repaired = svc.ensure_baseline_version(project)
    assert repaired['version'] == 1
    with pytest.raises(OSError, match='incomplete'):
        svc.restore_version(project, incomplete['timestamp'])
    assert (project / 'src' / 'App.tsx').read_text() == 'v-one'


@pytest.mark.parametrize('directory_link', [True, False])
def test_restore_rejects_external_destination_links_before_clearing(project, directory_link):
    original = svc.create_version(project, 'original')
    outside = project.parent / 'outside'
    outside.mkdir()
    (outside / 'App.tsx').write_text('unrelated file')
    if directory_link:
        shutil.rmtree(project / 'src')
        (project / 'src').symlink_to(outside, target_is_directory=True)
    else:
        (project / 'src' / 'App.tsx').unlink()
        (project / 'src' / 'App.tsx').symlink_to(outside / 'App.tsx')

    with pytest.raises(OSError, match='linked'):
        svc.restore_version(project, original['timestamp'])
    assert (outside / 'App.tsx').read_text() == 'unrelated file'
    assert (project / 'package.json').read_text() == '{}'
    assert len(_versions(project)) == 1


def test_snapshot_rejects_external_source_link(project):
    outside = project.parent / 'private.txt'
    outside.write_text('private')
    (project / 'src' / 'linked.txt').symlink_to(outside)
    with pytest.raises(OSError, match='Linked'):
        svc.create_version(project, 'must fail')
    assert _versions(project) == []


def test_history_directory_cannot_redirect_writes(project):
    outside = project.parent / 'outside'
    outside.mkdir()
    (project / '.history').symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError, match='linked'):
        svc.create_version(project, 'must fail')
    assert list(outside.iterdir()) == []


def test_concurrent_versions_hold_lock_until_commit(project, monkeypatch):
    svc.create_version(project, 'base')
    entered = threading.Event()
    release = threading.Event()
    second_started = threading.Event()
    second_copied = threading.Event()
    real_copy = svc._copy_project
    copies = 0

    def controlled_copy(src, dest):
        nonlocal copies
        copies += 1
        if copies == 1:
            entered.set()
            assert release.wait(5)
        else:
            second_copied.set()
        return real_copy(src, dest)

    def second_cut():
        second_started.set()
        return svc.create_version(project, 'second')

    monkeypatch.setattr(svc, '_copy_project', controlled_copy)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(svc.create_version, project, 'first')
        try:
            assert entered.wait(5)
            second = pool.submit(second_cut)
            assert second_started.wait(5)
            assert not second_copied.wait(0.1)
        finally:
            release.set()
        results = [first.result(timeout=5), second.result(timeout=5)]
    assert [result['version'] for result in results] == [1, 2]
    assert len(_versions(project)) == 3
    assert len(list((project / '.history').glob('*/metadata.json'))) == 3


def test_linked_project_alias_uses_same_version_lock(project):
    alias = project.parent / 'alias'
    alias.symlink_to(project, target_is_directory=True)
    assert svc.project_version_lock(alias) is svc.project_version_lock(project)
    assert svc.create_version(alias, 'linked project')['version'] == 0


def test_changed_source_during_copy_is_not_committed(project, monkeypatch):
    real_copy = svc._copy_project

    def changing_copy(src, dest):
        real_copy(src, dest)
        (project / 'src' / 'App.tsx').write_text('changed concurrently')

    monkeypatch.setattr(svc, '_copy_project', changing_copy)
    with pytest.raises(OSError, match='changed'):
        svc.create_version(project, 'must fail')
    assert _versions(project) == []


def test_persistent_unlink_failure_does_not_prevent_recovery_copy(project, monkeypatch):
    original = svc.create_version(project, 'original')
    (project / 'src' / 'App.tsx').write_text('current source')
    (project / 'package.json').write_text('{"current": true}')
    svc.create_version(project, 'current')
    real_unlink = Path.unlink

    def cannot_unlink_source(path, *args, **kwargs):
        if path == project / 'src' / 'App.tsx':
            raise PermissionError(errno.EACCES, 'file cannot be unlinked')
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', cannot_unlink_source)
    with pytest.raises(PermissionError):
        svc.restore_version(project, original['timestamp'])
    assert (project / 'src' / 'App.tsx').read_text() == 'current source'
    assert (project / 'package.json').read_text() == '{"current": true}'


DOC = 'DOCUMENTATION.md'


def _fail_metadata_writes(monkeypatch):
    real_write = svc.write_text_atomic

    def full_disk(path, text, *, root):
        if path.name == 'metadata.json':
            raise OSError(errno.ENOSPC, 'No space left on device', str(path))
        real_write(path, text, root=root)  # the fold marker
    monkeypatch.setattr(svc, 'write_text_atomic', full_disk)


def _marker(project, version):
    return project / '.history' / version['timestamp'] / svc._FOLD_MARKER


def test_failed_fold_metadata_write_removes_an_added_file(project, monkeypatch):
    """The fold copies the file into the latest snapshot, then rewrites the
    stored fingerprint. If that write fails, the added file is removed again,
    so the snapshot still matches its fingerprint and can be restored."""
    v0 = svc.create_version(project, 'base', 'build')
    (project / DOC).write_text('# Docs')
    _fail_metadata_writes(monkeypatch)

    with pytest.raises(OSError):
        svc.fold_into_latest_version(project, [DOC])

    snapshot = project / '.history' / v0['timestamp'] / 'project'
    assert _versions(project) == [v0]
    assert not (snapshot / DOC).exists()
    assert svc.project_fingerprint(snapshot, strict=True) == v0['fingerprint']
    assert sorted(p.name for p in (project / '.history').iterdir()) == ['.gitignore', v0['timestamp']], \
        'the staging dir is removed'
    assert not _marker(project, v0).exists(), 'put back whole: nothing is left to settle'
    (project / 'src' / 'App.tsx').write_text('edited')
    svc.create_version(project, 'edit', 'edit')
    svc.restore_version(project, v0['timestamp'])
    assert (project / 'src' / 'App.tsx').read_text() == 'v-one'


def test_failed_fold_metadata_write_puts_back_a_replaced_file(project, monkeypatch):
    (project / DOC).write_text('# Docs, as cut')
    v0 = svc.create_version(project, 'base', 'build')
    (project / DOC).write_text('# Docs, refreshed')  # a different size, so a different fingerprint
    _fail_metadata_writes(monkeypatch)

    with pytest.raises(OSError):
        svc.fold_into_latest_version(project, [DOC])

    snapshot = project / '.history' / v0['timestamp'] / 'project'
    assert (snapshot / DOC).read_text() == '# Docs, as cut'
    assert svc.project_fingerprint(snapshot, strict=True) == v0['fingerprint']
    assert _versions(project) == [v0]
    assert not _marker(project, v0).exists()


# ---------------------------------------------------------------------------
# 4.0.8: a fold that a crash interrupts leaves its version restorable
# ---------------------------------------------------------------------------

TRANSCRIPT = 'TRANSCRIPT.md'

_CRASHING_FOLD = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import snapshot_service as svc

project, crash_point = Path(sys.argv[2]), sys.argv[3]
real_write, real_retry = svc.write_text_atomic, svc._with_sharing_retry
moves = []

def write(path, text, *, root):
    if crash_point == 'before-metadata' and path.name == 'metadata.json':
        os._exit(17)
    real_write(path, text, root=root)

def retry(rename):
    real_retry(rename)
    moves.append(rename)
    if crash_point == 'after-first-move':
        os._exit(17)

svc.write_text_atomic, svc._with_sharing_retry = write, retry
svc.fold_into_latest_version(project, ['DOCUMENTATION.md', 'TRANSCRIPT.md'])
"""


def _crash_a_fold(tmp_path, project, crash_point):
    """Run a fold in a child process that dies (no handlers, no cleanup) at ``crash_point``."""
    env = {**os.environ, 'HOME': str(tmp_path / 'home'),
           'NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR': str(tmp_path / 'projects')}
    (tmp_path / 'home').mkdir(exist_ok=True)
    backend = Path(svc.__file__).resolve().parent
    result = subprocess.run([sys.executable, '-c', _CRASHING_FOLD, str(backend), str(project), crash_point],
                            env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert result.returncode == 17, result.stderr


@pytest.mark.parametrize('crash_point', ['after-first-move', 'before-metadata'])
def test_a_fold_interrupted_by_a_crash_leaves_its_version_restorable(tmp_path, project, crash_point):
    """4.0.7 accepted a crash between moving the files in and storing the new
    fingerprint as a limitation: that version then refused to restore
    ("Snapshot is incomplete or has changed")."""
    (project / DOC).write_text('# Docs, as cut')
    (project / TRANSCRIPT).write_text('# Transcript, as cut')
    v0 = svc.create_version(project, 'base', 'build')
    (project / DOC).write_text('# Docs, refreshed after the build')
    (project / TRANSCRIPT).write_text('# Transcript, refreshed after the build')

    _crash_a_fold(tmp_path, project, crash_point)

    assert _marker(project, v0).exists()
    snapshot = project / '.history' / v0['timestamp'] / 'project'
    assert svc.project_fingerprint(snapshot, strict=True) != v0['fingerprint'], 'the stored fingerprint is stale'

    # The next project open settles the fold before comparing.
    opened = svc.ensure_baseline_version(project)

    assert not _marker(project, v0).exists()
    settled = _versions(project)[0]
    assert settled['timestamp'] == v0['timestamp']
    assert settled['fingerprint'] == svc.project_fingerprint(snapshot, strict=True)
    if crash_point == 'before-metadata':
        assert opened is None, 'every file was moved in: the version holds the live project'
        assert len(_versions(project)) == 1
    else:
        # One document was moved in before the crash; the live project's
        # other one is recorded by the open, as 4.0.7 did with any change.
        assert opened is not None and opened['message'] == 'External changes'

    (project / 'src' / 'App.tsx').write_text('edited later')
    svc.restore_version(project, v0['timestamp'])
    assert (project / 'src' / 'App.tsx').read_text() == 'v-one'
    assert (project / DOC).read_text() == '# Docs, refreshed after the build'
    expected_transcript = ('# Transcript, refreshed after the build' if crash_point == 'before-metadata'
                           else '# Transcript, as cut')
    assert (project / TRANSCRIPT).read_text() == expected_transcript


def test_restoring_a_version_settles_its_interrupted_fold_first(tmp_path, project):
    """A later version may be cut before any open settles the fold, so the
    interrupted version is no longer the latest one."""
    (project / DOC).write_text('# Docs, as cut')
    v0 = svc.create_version(project, 'base', 'build')
    (project / DOC).write_text('# Docs, refreshed after the build')
    _crash_a_fold(tmp_path, project, 'before-metadata')
    (project / 'src' / 'App.tsx').write_text('v-two')
    svc.create_version(project, 'second', 'edit')

    svc.restore_version(project, v0['timestamp'])

    assert not _marker(project, v0).exists()
    assert (project / 'src' / 'App.tsx').read_text() == 'v-one'
    assert (project / DOC).read_text() == '# Docs, refreshed after the build'


def test_an_interrupted_fold_does_not_excuse_other_damage(tmp_path, project):
    """Only the folded files may differ from the stored fingerprint: a
    snapshot whose other files changed is still refused, and nothing more is
    folded into it."""
    (project / DOC).write_text('# Docs, as cut')
    v0 = svc.create_version(project, 'base', 'build')
    (project / DOC).write_text('# Docs, refreshed after the build')
    _crash_a_fold(tmp_path, project, 'before-metadata')
    (project / '.history' / v0['timestamp'] / 'project' / 'src' / 'App.tsx').write_text('damaged')

    with pytest.raises(OSError, match='incomplete or has changed'):
        svc.restore_version(project, v0['timestamp'])
    assert svc.fold_into_latest_version(project, [DOC]) is None
    assert _marker(project, v0).exists()
    assert svc.ensure_baseline_version(project)['message'] == 'External changes'


def test_a_completed_fold_leaves_no_marker(project):
    v0 = svc.create_version(project, 'base', 'build')
    (project / DOC).write_text('# Docs')

    folded = svc.fold_into_latest_version(project, [DOC])

    assert folded['timestamp'] == v0['timestamp']
    assert not _marker(project, v0).exists()
    assert svc.ensure_baseline_version(project) is None


def test_a_read_only_generated_file_is_still_recorded(project):
    """The flushed copy is written through the handle that created it: 4.0.8's
    first version reopened it for writing, which a read-only file's copy
    (copy2 keeps the mode) refused."""
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        pytest.skip('root can write read-only files')
    v0 = svc.create_version(project, 'base', 'build')
    (project / DOC).write_text('# Docs')
    (project / DOC).chmod(0o444)
    try:
        folded = svc.fold_into_latest_version(project, [DOC])
        snapshot_copy = project / '.history' / v0['timestamp'] / 'project' / DOC
        assert folded is not None and snapshot_copy.read_text() == '# Docs'
        assert svc.ensure_baseline_version(project) is None
    finally:
        (project / DOC).chmod(0o644)
        for copy in (project / '.history').rglob(DOC):
            copy.chmod(0o644)


def test_the_moves_are_flushed_before_the_fingerprint_that_describes_them(project, monkeypatch):
    """Power lost after the marker is removed must not find the old files
    under the new fingerprint: every folder a move changed is flushed before
    metadata.json is written."""
    v0 = svc.create_version(project, 'base', 'build')
    (project / 'docs').mkdir()
    (project / 'docs' / 'ARCHITECTURE.md').write_text('# Architecture')
    events = []
    real_fsync_dir, real_write = svc._fsync_dir, svc.write_text_atomic
    def fsync_dir(path):
        events.append(('fsync', path))
        real_fsync_dir(path)

    def write(path, text, *, root):
        events.append(('write', path.name))
        real_write(path, text, root=root)

    monkeypatch.setattr(svc, '_fsync_dir', fsync_dir)
    monkeypatch.setattr(svc, 'write_text_atomic', write)

    svc.fold_into_latest_version(project, ['docs/ARCHITECTURE.md'])

    source = project / '.history' / v0['timestamp'] / 'project'
    metadata_at = events.index(('write', 'metadata.json'))
    flushed = {path for kind, path in events[:metadata_at] if kind == 'fsync'}
    assert {source / 'docs', source} <= flushed
