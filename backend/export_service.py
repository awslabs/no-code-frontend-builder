# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Project zip export, code viewing, file listing, open-in-Kiro."""

import base64 as _base64
import io
import re as _re
import zipfile
import subprocess

from config import PROJECTS_DIR, logger
from errors import InternalError, InvalidRequest, PayloadTooLarge
from validation import validate_path_within_directory, validate_unlinked_project_path
from platform_utils import get_subprocess_kwargs
from project_files import authorized_project_root, iter_project_files, resolve_project_path
import kiro_ide


def export_project_zip(project_id, app_state):
    """Export the entire project as a ZIP file — returns (zip_buffer, filename) or raises ApiError."""
    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)

    if not project_path.exists():
        return None  # caller handles 404

    if project_path.is_symlink():
        actual_path = project_path.resolve()
    else:
        actual_path = project_path
        # Containment applies only when the path was derived from the URL id.
        # Registered paths (linked imports live outside PROJECTS_DIR) are
        # trusted — they were validated at import time.
        if not project and not validate_path_within_directory(project_path, PROJECTS_DIR):
            raise InvalidRequest('Invalid project path')

    try:
        zip_buffer = io.BytesIO()

        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            for file_path, rel in iter_project_files(actual_path):
                try:
                    zip_file.write(file_path, str(rel))
                except (PermissionError, OSError):
                    continue

        zip_buffer.seek(0)
        return zip_buffer, f"{project_id}.zip"

    except Exception as e:
        raise InternalError(f'Failed to create ZIP: {str(e)}') from e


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
    except kiro_ide.UnsupportedLaunchPath as e:
        # Kiro IDE is installed; only this folder's path cannot be handed to
        # its batch-file launcher. Nothing has been started.
        return {'error': str(e), 'installed': True}, 409
    if cmd is None:
        return {'error': kiro_ide.NOT_INSTALLED_MESSAGE, 'installed': False}, 409

    try:
        subprocess.Popen(cmd, shell=False, **get_subprocess_kwargs(detached=True))
        return {'status': 'ok', 'path': abs_path}
    except FileNotFoundError:
        return {'error': kiro_ide.NOT_INSTALLED_MESSAGE, 'installed': False}, 409
    except (OSError, subprocess.SubprocessError) as e:
        return {'error': str(e)}, 500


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
    project_path = resolve_project_path(project_id, project=project)
    if not project_path.exists():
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
