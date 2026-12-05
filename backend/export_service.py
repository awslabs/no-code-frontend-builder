# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Project zip export, code viewing, file listing, open-in-Kiro."""

import base64 as _base64
import io
import re as _re
import zipfile
import subprocess

from config import PROJECTS_DIR, logger
from errors import APP_LOG_HINT, InternalError, InvalidRequest, PayloadTooLarge
from validation import validate_project_id, validate_unlinked_project_path
from platform_utils import get_subprocess_kwargs
from project_files import authorized_project_root, iter_project_files
import kiro_ide


LAUNCH_FAILED_MESSAGE = (
    'Kiro IDE could not be started. Try again, or open the project folder '
    'from Kiro IDE (File > Open Folder).'
)


def export_project_zip(project_id, app_state):
    """Export the entire project as a ZIP file — returns (zip_buffer, filename) or raises ApiError."""
    project = app_state.get_project(project_id)
    # An id that is not a plain folder name is refused before any lookup
    # (defence in depth behind the route guard).
    if not project and not validate_project_id(project_id):
        raise InvalidRequest('Invalid project path')
    # The project's authorized root: a linked import's adopted folder, never
    # whatever a stale link points at now.
    actual_path = authorized_project_root(project_id, project, projects_dir=PROJECTS_DIR)
    if actual_path is None:
        return None  # caller handles 404

    try:
        zip_buffer = io.BytesIO()

        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            for file_path, rel in iter_project_files(actual_path):
                # The walk skips symlinked directories and linked files, but
                # on Windows it descends into a directory junction, and the
                # files under one are not links themselves: refuse a link
                # anywhere below the project root.
                if not validate_unlinked_project_path(file_path, actual_path):
                    continue
                try:
                    zip_file.write(file_path, str(rel))
                except (PermissionError, OSError):
                    continue

        zip_buffer.seek(0)
        return zip_buffer, f"{project_id}.zip"

    # The archive is built in memory, so the write-permission and disk-full
    # texts of client_error_message would mislead: the client gets fixed
    # text and the exception, which can name local paths, is logged.
    except Exception as e:
        logger.error('[EXPORT] ZIP export of %s failed: %s', project_id, e, exc_info=True)
        raise InternalError(f'Could not create the ZIP file. {APP_LOG_HINT}') from e


def open_in_kiro(project_id, app_state):
    """Open the project in Kiro IDE using the launcher detected at startup.

    Uses the project's registered path (linked imports live outside
    PROJECTS_DIR), falling back to the matching folder listed directly under
    PROJECTS_DIR for legacy projects; anything else is a 404 (see
    ``project_files.authorized_project_root``). The launcher is a fixed,
    detected program and the resolved, absolute project path is its only
    argument (see ``kiro_ide.launch_command``).

    Still returns error tuples: the 409 body carries an ``installed`` flag
    alongside ``error``, which ``ApiError`` cannot render, and the renderer
    reads that flag. The 500 stays a tuple with them so the function has one
    error convention.
    """

    project = app_state.get_project(project_id)
    # This module's PROJECTS_DIR, so a patched value applies here too.
    project_path = authorized_project_root(project_id, project, projects_dir=PROJECTS_DIR)
    if project_path is None:
        return None  # caller handles 404

    abs_path = str(project_path.resolve())
    try:
        cmd = kiro_ide.launch_command(abs_path)
    except kiro_ide.UnsupportedLaunchPath:
        # Kiro IDE is installed; only this folder's path cannot be handed to
        # its batch-file launcher. Nothing has been started. The fixed
        # message is returned, not the exception text.
        return {'error': kiro_ide.BATCH_PATH_MESSAGE, 'installed': True}, 409
    if cmd is None:
        return {'error': kiro_ide.NOT_INSTALLED_MESSAGE, 'installed': False}, 409

    try:
        subprocess.Popen(cmd, shell=False, **get_subprocess_kwargs(detached=True))
        return {'status': 'ok', 'path': abs_path}
    except FileNotFoundError:
        return {'error': kiro_ide.NOT_INSTALLED_MESSAGE, 'installed': False}, 409
    except (OSError, subprocess.SubprocessError):
        # The exception text names the launcher and project paths and OS
        # detail; the client gets a fixed, actionable message instead.
        return {'error': LAUNCH_FAILED_MESSAGE}, 500


# ---------------------------------------------------------------------------
# Deck / document exports written by the renderer (PPTX, PDF)
# ---------------------------------------------------------------------------

EXPORTS_DIR_NAME = 'exports'
MAX_EXPORT_BYTES = 50 * 1024 * 1024
_EXPORT_NAME_RE = _re.compile(r'^[A-Za-z0-9][A-Za-z0-9._ -]{0,120}\.(?:pptx|pdf)$')
_EXPORT_MAGIC = {'pptx': b'PK\x03\x04', 'pdf': b'%PDF'}


def save_export(project_id, request_data, app_state):
    """Store a renderer-built export under ``<project>/exports/``.

    Body: ``{"filename": "My App-v7.pptx", "data": "<base64>"}``. The name is
    restricted to a safe charset and a known extension, the payload is size
    capped and must start with the expected file signature, and an existing
    file gets a numeric suffix rather than being overwritten. Rejections
    raise ``ApiError`` subclasses; a missing project returns ``None``.
    """
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None
    if not isinstance(request_data, dict):
        raise InvalidRequest('Invalid body')
    filename = request_data.get('filename', '')
    data = request_data.get('data', '')
    if not isinstance(filename, str) or not _EXPORT_NAME_RE.fullmatch(filename) or '..' in filename:
        raise InvalidRequest('Invalid export filename')
    if not isinstance(data, str) or len(data) > ((MAX_EXPORT_BYTES + 2) // 3) * 4:
        raise PayloadTooLarge('Export too large')
    try:
        payload = _base64.b64decode(data, validate=True)
    except (ValueError, TypeError) as e:
        raise InvalidRequest('Invalid base64 payload') from e
    ext = filename.rsplit('.', 1)[1].lower()
    if not payload.startswith(_EXPORT_MAGIC[ext]):
        raise InvalidRequest(f'Payload is not a {ext.upper()} file')

    exports_dir = project_path / EXPORTS_DIR_NAME
    if not validate_unlinked_project_path(exports_dir, project_path):
        raise InvalidRequest('Invalid export directory')
    exports_dir.mkdir(exist_ok=True)
    target = exports_dir / filename
    stem, suffix = target.stem, target.suffix
    n = 2
    while True:
        if not validate_unlinked_project_path(target, project_path):
            raise InvalidRequest('Invalid export destination')
        try:
            # Exclusive creation also refuses dangling links and concurrent saves.
            with target.open('xb') as output:
                output.write(payload)
            break
        except FileExistsError:
            target = exports_dir / f'{stem}_{n}{suffix}'
            n += 1
    logger.info(f'[EXPORT] {project_path.name}: wrote {target.name} ({len(payload)} bytes)')
    return {'status': 'saved', 'filename': target.name, 'path': str(target.resolve()), 'bytes': len(payload)}
