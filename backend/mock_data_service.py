# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read and write a project's demo data: JSON files under ``data/``.

``src/`` belongs to Kiro; ``data/`` (a sibling of ``src/``) belongs to the user.
This is the only route where the backend writes project content from user input
rather than through Kiro or a version restore, so every write is path-contained,
size-capped, JSON-validated, and followed by a ``data`` version.
"""

import json
from pathlib import Path

from config import logger
from errors import InvalidRequest, NotFound, PayloadTooLarge, UnprocessableContent
from validation import validate_unlinked_project_path
from snapshot_service import create_version, project_version_lock
from project_files import authorized_project_root

DATA_DIR_NAME = 'data'
MAX_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_TABLE_ROWS = 2000

_PRIMITIVES = (str, int, float, bool, type(None))


def _resolve_project_path(project_id, app_state) -> Path | None:
    """The project's authorized root, or None (see ``authorized_project_root``)."""
    project = app_state.get_project(project_id)
    return authorized_project_root(project_id, project)


def infer_shape(data) -> str:
    """``table`` (array of flat primitive objects), ``records`` (other array), or ``object``."""
    if isinstance(data, list):
        if data and all(
            isinstance(row, dict) and all(isinstance(v, _PRIMITIVES) for v in row.values())
            for row in data
        ):
            return 'table'
        return 'records'
    return 'object'


def _resolve_data_file(project_path: Path, rel: str) -> Path | None:
    """Return the absolute path for a ``data/``-relative JSON file, or None if unsafe."""
    if not rel or not isinstance(rel, str):
        return None
    rel = rel.replace('\\', '/').lstrip('/')
    if '\x00' in rel or not rel.endswith('.json'):
        return None
    data_dir = project_path / DATA_DIR_NAME
    candidate = data_dir / rel
    if (not validate_unlinked_project_path(candidate, project_path)
            or not validate_unlinked_project_path(candidate, data_dir)):
        return None
    return candidate


def list_mock_data(project_id, app_state) -> dict | None:
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    return _list_mock_data_at(project_path)


def _list_mock_data_at(project_path: Path) -> dict:
    data_dir = project_path / DATA_DIR_NAME
    files = []
    if validate_unlinked_project_path(data_dir, project_path) and data_dir.is_dir():
        for f in sorted(data_dir.rglob('*.json')):
            if not validate_unlinked_project_path(f, project_path):
                continue
            if not f.is_file() or 'node_modules' in f.parts:
                continue
            size = None
            try:
                size = f.stat().st_size
                shape = 'object'
                rows = None
                if size <= MAX_BYTES:
                    data = json.loads(f.read_text(encoding='utf-8'))
                    shape = infer_shape(data)
                    rows = len(data) if isinstance(data, list) else None
                files.append({
                    'path': f.relative_to(data_dir).as_posix(),
                    'size': size,
                    'shape': shape,
                    'rows': rows,
                    'editable': size <= MAX_BYTES and (rows is None or rows <= MAX_TABLE_ROWS),
                })
            # One unreadable or malformed file is listed as invalid; it does
            # not fail the listing. The error is shown to the user as a
            # tooltip, so it is built from the file's content (the JSON
            # parse position) or is fixed text, never an exception's text,
            # which can name local paths. JSONDecodeError and
            # UnicodeDecodeError are both ValueErrors, so the order matters.
            # json.loads raises RecursionError for deeply nested arrays or
            # objects. The size comes from the stat above, which may itself
            # be what failed: the file is not stat'ed again here.
            except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
                if isinstance(e, json.JSONDecodeError):
                    error = f'Not valid JSON: {e.msg} (line {e.lineno}, column {e.colno})'
                elif isinstance(e, UnicodeDecodeError):
                    error = 'Not valid JSON: the file is not UTF-8 text.'
                elif isinstance(e, RecursionError):
                    error = 'Not valid JSON: it is nested too deeply to read.'
                else:
                    logger.warning('[DATA] Could not read %s: %s', f, e, exc_info=True)
                    error = 'This file could not be read.'
                files.append({
                    'path': f.relative_to(data_dir).as_posix(),
                    'size': size or 0,
                    'shape': 'invalid',
                    'rows': None,
                    'editable': False,
                    'error': error[:200],
                })
    return {'files': files, 'max_bytes': MAX_BYTES, 'max_rows': MAX_TABLE_ROWS}


def get_mock_data_file(project_id, rel: str, app_state):
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    target = _resolve_data_file(project_path, rel)
    if target is None:
        raise InvalidRequest('Invalid data file path')
    if not target.is_file():
        raise NotFound('Data file not found')
    if target.stat().st_size > MAX_BYTES:
        raise PayloadTooLarge(f'File exceeds {MAX_BYTES // (1024 * 1024)} MB and cannot be edited here')
    try:
        data = json.loads(target.read_text(encoding='utf-8'))
    except json.JSONDecodeError as e:
        raise UnprocessableContent(f'File is not valid JSON: {e}') from e
    return {'file': target.relative_to(project_path / DATA_DIR_NAME).as_posix(), 'data': data, 'shape': infer_shape(data)}


def put_mock_data_file(project_id, rel: str, body: dict, app_state):
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    with project_version_lock(project_path):
        return _put_mock_data_file_locked(project_id, project_path, rel, body)


def _put_mock_data_file_locked(project_id, project_path: Path, rel: str, body: dict):
    if not project_path.exists():
        return None
    target = _resolve_data_file(project_path, rel)
    if target is None:
        raise InvalidRequest('Invalid data file path')
    if not isinstance(body, dict) or 'data' not in body:
        raise InvalidRequest('Request body must be {"data": ...}')

    try:
        serialized = json.dumps(body['data'], indent=2, ensure_ascii=False) + '\n'
    except (TypeError, ValueError) as e:
        raise InvalidRequest(f'Data is not JSON-serializable: {e}') from e
    if len(serialized.encode('utf-8')) > MAX_BYTES:
        raise PayloadTooLarge(f'Data exceeds {MAX_BYTES // (1024 * 1024)} MB')
    if isinstance(body['data'], list) and len(body['data']) > MAX_TABLE_ROWS:
        raise PayloadTooLarge(f'Data exceeds {MAX_TABLE_ROWS} rows')

    target.parent.mkdir(parents=True, exist_ok=True)
    if _resolve_data_file(project_path, rel) is None:
        raise InvalidRequest('Invalid data file path')
    previous = None
    if target.exists():
        with target.open('rb') as existing:
            previous = existing.read(MAX_BYTES + 1)
        if len(previous) > MAX_BYTES:
            raise PayloadTooLarge('Existing data file is too large to edit')
    written = serialized.encode('utf-8')
    target.write_bytes(written)
    rel_posix = target.relative_to(project_path / DATA_DIR_NAME).as_posix()
    logger.info(f"[DATA] Wrote data/{rel_posix} ({len(serialized)} chars) for {project_id}")

    try:
        version = create_version(project_path, f'Edited data/{rel_posix}', 'data',
                                 files_modified=[f'{DATA_DIR_NAME}/{rel_posix}'])
    except OSError:
        # A failed snapshot must not turn a rejected save into an unversioned edit.
        try:
            unchanged = (_resolve_data_file(project_path, rel) is not None
                         and target.read_bytes() == written)
        except OSError:
            unchanged = False
        if unchanged:
            if previous is None:
                target.unlink()
            else:
                target.write_bytes(previous)
        raise
    return {'status': 'saved', 'file': rel_posix, 'version': version}


def _iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _iter_strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _iter_strings(v)


def find_mock_data_text(project_id, text: str, app_state):
    """Find which ``data/*.json`` file contains ``text`` as a string value.

    Used by the inspector's "Edit in Data" action. Whitespace-normalized,
    case-sensitive match. Returns ``{file}`` or ``{file: None}``; raises
    ``InvalidRequest`` for an empty or over-long needle.
    """
    needle = ' '.join((text or '').split())
    if not needle or len(needle) > 500:
        raise InvalidRequest('text is required (max 500 chars)')
    # One root for the listing and every file read below.
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    listing = _list_mock_data_at(project_path)
    for entry in listing.get('files', []):
        if not entry.get('editable'):
            continue
        target = _resolve_data_file(project_path, entry['path'])
        if target is None or not target.is_file():
            continue
        try:
            data = json.loads(target.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for s in _iter_strings(data):
            if ' '.join(s.split()) == needle:
                return {'file': entry['path']}
    return {'file': None}
