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
import time
from pathlib import Path

from config import logger
from errors import Conflict, InternalError, InvalidRequest, NotFound
from platform_utils import IS_WINDOWS, find_npm_executable
from snapshot_service import (
    _is_valid_snapshot_timestamp, _read_metadata, _require_safe_path, _resolve_project_path,
    project_version_lock,
)

PREVIEW_KEY = '_version_preview'
PREVIEW_HOST = '127.0.0.1'
READY_TIMEOUT_S = 15


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('', 0))
        return s.getsockname()[1]


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((PREVIEW_HOST, port)) == 0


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
    """Start Vite on a free loopback port and wait until it answers.

    The host is pinned to 127.0.0.1: Vite's default hostname may bind IPv6
    only on Node 17+, which the IPv4 readiness probe below would never see.
    stderr goes to a temp file so a failure can be reported without blocking
    on a pipe.
    """
    port = _find_free_port()
    with tempfile.TemporaryFile(mode='w+b') as log:
        process = subprocess.Popen(
            [npm_path, 'run', 'dev', '--', '--port', str(port), '--strictPort', '--host', PREVIEW_HOST],
            cwd=str(snapshot_project),
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=log,
            **({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if IS_WINDOWS else {'start_new_session': True}),  # type: ignore[attr-defined]  # Windows-only attr
        )
        try:
            deadline = time.monotonic() + READY_TIMEOUT_S
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                if _port_open(port):
                    return process, port
                time.sleep(0.25)
            err = ''
            try:
                log.seek(0)
                err = log.read(2000).decode('utf-8', 'replace')
            except (OSError, ValueError) as exc:  # ValueError: log already closed
                logger.debug('_launch: ignoring %s', exc, exc_info=True)
            raise RuntimeError(f'The preview server did not start. {err.strip()[:300]}'.strip())
        except BaseException:
            # Deferred on purpose: process_manager imports this module at call
            # time (cycle), and tests monkeypatch process_manager.kill_process_tree.
            from process_manager import kill_process_tree
            kill_process_tree(process)
            raise


def stop_version_preview(project_id, app_state, *, timestamp: str | None = None):
    """Stop the project's version preview (if any). Idempotent."""
    with app_state.project_lock(project_id):
        return _stop_version_preview_locked(project_id, app_state, timestamp=timestamp)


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
    unlink_ignore_boundary(Path(current['snapshot_project']))
    unlink_node_modules(Path(current['snapshot_project']))
    project.pop(PREVIEW_KEY, None)
    logger.info('[PREVIEW] Stopped v%s preview for %s', current['version'], project_id)
    return {'status': 'stopped'}


def start_version_preview(project_id, timestamp, app_state):
    """Start (or reuse) a read-only dev server for one version."""
    with app_state.project_lock(project_id):
        with project_version_lock(_resolve_project_path(project_id, app_state)):
            return _start_version_preview_locked(project_id, timestamp, app_state)


def _start_version_preview_locked(project_id, timestamp, app_state):
    """Start with lifecycle and version locks held through publication.

    Failures raise ``ApiError`` subclasses; the locks are released as the
    ``with`` blocks in ``start_version_preview`` unwind.
    """
    if not _is_valid_snapshot_timestamp(timestamp):
        raise InvalidRequest('Invalid snapshot timestamp')
    project = app_state.get_project(project_id)
    if not project:
        raise NotFound('Project not found')
    project_path = _resolve_project_path(project_id, app_state)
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
    if meta is None or not snapshot_project.is_dir():
        raise NotFound('Version not found')

    current = project.get(PREVIEW_KEY)
    if current:
        if current['timestamp'] == timestamp and current['process'].poll() is None and _port_open(current['port']):
            return {'port': current['port'], 'url': f"http://{PREVIEW_HOST}:{current['port']}",
                    'version': current['version'], 'timestamp': timestamp}
        _stop_version_preview_locked(project_id, app_state)

    npm_path = find_npm_executable()
    if not npm_path:
        raise InternalError('npm was not found. Install Node.js to preview versions.')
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
        unlink_ignore_boundary(snapshot_project)
        unlink_node_modules(snapshot_project)
        raise InternalError(str(exc)) from exc

    project[PREVIEW_KEY] = {
        'timestamp': timestamp, 'version': meta['version'], 'port': port,
        'process': process, 'snapshot_project': str(snapshot_project),
    }
    logger.info('[PREVIEW] v%s of %s on port %s', meta['version'], project_id, port)
    return {'port': port, 'url': f'http://{PREVIEW_HOST}:{port}', 'version': meta['version'], 'timestamp': timestamp}
