# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Preview an earlier version of a project without rewinding to it.

A version is a whole-project copy under ``.history/<timestamp>/project/``
without ``node_modules`` (see ``project_files``). Previewing one starts a
second Vite dev server rooted at that copy, with the live project's
``node_modules`` linked in so nothing has to be installed. The preview is
read-only from the app's point of view: no version is cut for it, and it is
stopped when the user goes back to the current version, rewinds, or the
project is stopped. One preview per project at a time.
"""

import os
import socket
import subprocess
import tempfile
from contextlib import nullcontext
from pathlib import Path

import local_server
import project_catalog
from config import logger
from errors import (APP_LOG_HINT, Conflict, InternalError, InvalidRequest, NotFound, UserFacingError,
                    client_error_message, program_start_failure)
from platform_utils import IS_WINDOWS, find_npm_executable
from snapshot_service import (
    _is_valid_snapshot_timestamp, _read_metadata, _require_safe_path, _resolve_project_path,
    project_version_lock,
)

PREVIEW_KEY = '_version_preview'
PREVIEW_HOST = '127.0.0.1'
READY_TIMEOUT_S = 15


class PreviewDidNotStart(UserFacingError, RuntimeError):
    """The version's preview server could not be launched, or was launched but
    never served its port.

    Its message is written for the user and names no path: a program that
    could not be launched is named by its file name only, and Vite's own
    output, which usually names folders, goes to the app log.
    """


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((PREVIEW_HOST, 0))
        return s.getsockname()[1]


def _serves(process, port: int) -> bool:
    """True when ``process``'s own process group serves ``port`` at PREVIEW_HOST.

    The URL names that one address, so it is the one that must answer and
    be the group's: an answer on ::1 does not reach it, and an IPv6 listener
    (exact or wildcard) does not prove it. A port that accepts is not
    enough either: another program may answer there while the recorded
    server is alive and does not serve (it lost the port, or never bound
    it). Same rule as the project preview (``process_manager._listener_owner``).
    """
    # Deferred on purpose: process_manager -> version_preview_service cycle,
    # and tests monkeypatch process_manager._listener_owner.
    from process_manager import _listener_owner
    return _listener_owner(process, port, (PREVIEW_HOST,)) in ('child', 'unchecked')


def link_node_modules(snapshot_project: Path, live_project: Path) -> bool:
    """Make ``snapshot_project/node_modules`` resolve to the live project's.

    Uses a symlink (a directory junction on Windows, which needs no
    privilege). Returns False when the live project has no ``node_modules``.
    """
    source = live_project / 'node_modules'
    target = snapshot_project / 'node_modules'
    if not source.is_dir():
        return False
    if target.is_symlink() or target.exists():
        return True
    if IS_WINDOWS:
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(target), str(source)],
                       check=True, capture_output=True, shell=False)
    else:
        os.symlink(source, target, target_is_directory=True)
    return True


def unlink_node_modules(snapshot_project: Path) -> None:
    target = snapshot_project / 'node_modules'
    try:
        if target.is_symlink():
            target.unlink()
        elif target.is_dir():
            # A junction reports as a directory; rmdir removes only the link.
            os.rmdir(target)
    except OSError as exc:
        logger.debug('unlink_node_modules: ignoring %s', exc, exc_info=True)


def link_ignore_boundary(snapshot_project: Path) -> None:
    """Stop ignore-file lookups from climbing out of the snapshot.

    ``.history/.gitignore`` is ``*`` so snapshots stay out of the user's git.
    Tailwind v4's source scanner (oxide, via the ``ignore`` crate) walks up
    from the server's cwd reading ignore files whether or not a repository
    exists, so a Vite server rooted at ``.history/<ts>/project`` scanned zero
    files and emitted zero utilities — the old version served as raw HTML
    while the rewound copy, living at the project root, rendered fine. The
    walk stops at a ``.git`` directory, so an empty one at the snapshot root
    is the boundary. ``.git`` is in EXCLUDE_PATTERNS, so fingerprints and
    restores never see it.
    """
    marker = snapshot_project / '.git'
    try:
        marker.mkdir(exist_ok=True)
    except OSError as exc:
        logger.debug('link_ignore_boundary: ignoring %s', exc, exc_info=True)


def unlink_ignore_boundary(snapshot_project: Path) -> None:
    """Remove the marker left by link_ignore_boundary — and only that.

    rmdir refuses a non-empty directory, so a snapshot that somehow carries a
    real repository is left alone.
    """
    marker = snapshot_project / '.git'
    try:
        if marker.is_dir() and not marker.is_symlink():
            os.rmdir(marker)
    except OSError as exc:
        logger.debug('unlink_ignore_boundary: ignoring %s', exc, exc_info=True)


def _launch(snapshot_project: Path, npm_path: str) -> tuple[subprocess.Popen, int]:
    """Start Vite on a free loopback port and wait until it serves it itself.

    The host is pinned to 127.0.0.1, the address the preview URL names.
    The port is checked again just before the spawn, and the server counts
    as ready only once a listener in its own process group serves the port
    at that address (``process_manager._wait_for_preview``): another program
    that binds the port after the pick, while Vite is still starting, is
    never advertised, and neither is a server that answers only on ::1.
    stderr goes to a temp file so it can be logged on a failure without
    blocking on a pipe. A server that never serves the port, and an npm that
    is missing or cannot be run, is a ``PreviewDidNotStart`` (a RuntimeError
    whose message names no path); any other spawn failure raises its OSError.
    A server that was started is stopped on any failure.
    """
    # Deferred on purpose: process_manager imports this module at call time
    # (cycle), and tests monkeypatch process_manager.kill_process_tree and
    # the readiness helpers.
    from process_manager import _port_taken, _wait_for_preview, kill_process_tree

    port = _find_free_port()
    taken = _port_taken(port)
    if taken is not None:
        raise PreviewDidNotStart(f'The preview server did not start. {taken.message} {taken.hint}')
    with tempfile.TemporaryFile(mode='w+b') as log:
        try:
            process = subprocess.Popen(
                [npm_path, 'run', 'dev', '--', '--port', str(port), '--strictPort', '--host', PREVIEW_HOST],
                cwd=str(snapshot_project),
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=log,
                **({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if IS_WINDOWS else {'start_new_session': True}),  # type: ignore[attr-defined]  # Windows-only attr
            )
        except OSError as exc:
            # A spawn's EACCES is about npm, not the project files: name the
            # program rather than give client_error_message's write advice.
            reason = program_start_failure(exc, Path(npm_path).name, str(snapshot_project))
            if reason is None:
                raise
            raise PreviewDidNotStart(f'The preview server could not be started: {reason}') from exc
        local_server.report_group_started(process)
        try:
            failure = _wait_for_preview(process, port, READY_TIMEOUT_S, hosts=(PREVIEW_HOST,))
            if failure is None:
                return process, port
            err = ''
            try:
                log.seek(0)
                err = log.read(2000).decode('utf-8', 'replace')
            except (OSError, ValueError) as exc:  # ValueError: log already closed
                logger.debug('_launch: ignoring %s', exc, exc_info=True)
            logger.warning('[PREVIEW] The preview server did not start: %s; its output: %s',
                           failure.message, err.strip()[:2000] or '(none)')
            raise PreviewDidNotStart(f'The preview server did not start. {failure.message}')
        except BaseException:
            kill_process_tree(process)
            raise


def stop_version_preview(project_id, app_state, *, timestamp: str | None = None):
    """Stop the project's version preview (if any). Idempotent."""
    with app_state.project_lock(project_id):
        return _stop_version_preview_locked(project_id, app_state, timestamp=timestamp)


def _owned_snapshot(project_path: Path | None, preview: dict) -> Path | None:
    """Reconstruct the preview directory under the currently authorized root."""
    timestamp = preview.get('timestamp')
    if project_path is None or not isinstance(timestamp, str) or not _is_valid_snapshot_timestamp(timestamp):
        return None
    snapshot = project_path / '.history' / timestamp / 'project'
    if (str(snapshot) != preview.get('snapshot_project')
            or not project_catalog.same_directory(preview.get('project_identity'), project_path)):
        return None
    try:
        _require_safe_path(snapshot, project_path)
    except OSError:
        return None
    return snapshot if project_catalog.same_directory(preview.get('snapshot_identity'), snapshot) else None


def _clean_preview_markers(project_id, app_state, preview):
    snapshot = _owned_snapshot(_resolve_project_path(project_id, app_state), preview)
    if snapshot is not None:
        unlink_ignore_boundary(snapshot)
        unlink_node_modules(snapshot)


def _stop_version_preview_locked(project_id, app_state, *, timestamp: str | None = None):
    """Stop a preview while the caller holds ``project_lock(project_id)``.

    Rewind and snapshot deletion must keep that lifecycle lock through their
    filesystem changes. If a version lock is needed, acquire it only after
    the lifecycle lock; this helper never reacquires either lock.
    """
    project = app_state.get_project(project_id)
    if not project:
        return {'error': 'Project not found'}, 404
    current = project.get(PREVIEW_KEY)
    if not current:
        return {'status': 'stopped'}
    if timestamp and current['timestamp'] != timestamp:
        return {'status': 'stopped', 'note': 'a different version was being previewed'}
    # Deferred on purpose: process_manager -> version_preview_service cycle, and
    # tests monkeypatch process_manager.kill_process_tree.
    from process_manager import kill_process_tree
    kill_process_tree(current['process'])
    project.pop(PREVIEW_KEY, None)
    _clean_preview_markers(project_id, app_state, current)
    logger.info('[PREVIEW] Stopped v%s preview for %s', current['version'], project_id)
    return {'status': 'stopped'}


def start_version_preview(project_id, timestamp, app_state):
    """Start (or reuse) a read-only dev server for one version."""
    with app_state.project_lock(project_id):
        project_path = _resolve_project_path(project_id, app_state)
        with project_version_lock(project_path) if project_path is not None else nullcontext():
            return _start_version_preview_locked(project_id, project_path, timestamp, app_state)


def _start_version_preview_locked(project_id, project_path, timestamp, app_state):
    """Start with lifecycle and version locks held through publication.

    Failures raise ``ApiError`` subclasses; the locks are released as the
    ``with`` blocks in ``start_version_preview`` unwind.
    """
    if not _is_valid_snapshot_timestamp(timestamp):
        raise InvalidRequest('Invalid snapshot timestamp')
    project = app_state.get_project(project_id)
    current = project.get(PREVIEW_KEY) if project else None
    if current and current['timestamp'] == timestamp and _owned_snapshot(project_path, current) is None:
        # The port belongs to the old snapshot, even if the server still answers.
        _stop_version_preview_locked(project_id, app_state)
        raise NotFound('Project not found' if project_path is None else 'Version not found')
    if not project or project_path is None:
        raise NotFound('Project not found')
    snapshot_dir = project_path / '.history' / timestamp
    snapshot_project = snapshot_dir / 'project'
    # A link at either path would redirect everything below — the
    # node_modules link, the .git marker, the plugin refresh and, worst,
    # the `npm run dev` cwd — to a directory outside the project, running
    # whatever package.json lives there. restore_version validates the same
    # two paths; mirror it before any read, write or spawn.
    try:
        _require_safe_path(snapshot_dir / 'metadata.json', project_path)
        _require_safe_path(snapshot_project, project_path)
    except OSError as exc:
        raise NotFound('Version not found') from exc
    meta = _read_metadata(snapshot_dir)
    if meta is None:
        raise NotFound('Version not found')
    project_identity = project_catalog.directory_identity(project_path)
    snapshot_identity = project_catalog.directory_identity(snapshot_project)
    if snapshot_identity is None or project_identity is None:
        raise NotFound('Version not found')
    preview = {
        'timestamp': timestamp, 'snapshot_project': str(snapshot_project),
        'project_identity': project_identity, 'snapshot_identity': snapshot_identity,
    }

    if current:
        # Reuse only while the recorded server is alive and still the one
        # serving its port at the URL's address; otherwise stop it and
        # launch afresh.
        if (current['timestamp'] == timestamp and current['process'].poll() is None
                and _serves(current['process'], current['port'])):
            if _owned_snapshot(_resolve_project_path(project_id, app_state), current) is None:
                _stop_version_preview_locked(project_id, app_state)
                raise NotFound('Version not found')
            return {'port': current['port'], 'url': f"http://{PREVIEW_HOST}:{current['port']}",
                    'version': current['version'], 'timestamp': timestamp}
        _stop_version_preview_locked(project_id, app_state)

    npm_path = find_npm_executable()
    if not npm_path:
        raise InternalError('npm was not found. Install Node.js to preview versions.')
    # Stopping an earlier preview may have taken time; keep the original pins.
    if _owned_snapshot(_resolve_project_path(project_id, app_state), preview) is None:
        raise NotFound('Version not found')
    try:
        if not link_node_modules(snapshot_project, project_path):
            raise Conflict('The project has no installed dependencies yet; open the current version first.')
        link_ignore_boundary(snapshot_project)

        # The snapshot carries whatever plugins it had when it was cut.
        # Deferred on purpose: tests monkeypatch preview_plugins.sync_preview_plugins.
        try:
            from preview_plugins import sync_preview_plugins
            sync_preview_plugins(snapshot_project)
        except OSError as exc:
            logger.debug('start_version_preview: plugin refresh ignored %s', exc, exc_info=True)

        process, port = _launch(snapshot_project, npm_path)
    except (RuntimeError, OSError) as exc:
        _clean_preview_markers(project_id, app_state, preview)
        logger.error('[PREVIEW] Could not preview a version of %s: %s', project_id, exc, exc_info=True)
        raise InternalError(client_error_message(
            exc, f'The preview of this version could not be started. {APP_LOG_HINT}')) from exc

    project[PREVIEW_KEY] = {
        **preview, 'version': meta['version'], 'port': port, 'process': process,
    }
    logger.info('[PREVIEW] v%s of %s on port %s', meta['version'], project_id, port)
    return {'port': port, 'url': f'http://{PREVIEW_HOST}:{port}', 'version': meta['version'], 'timestamp': timestamp}
