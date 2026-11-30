# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Screenshot saving, listing, deletion, and zip export."""

import os
import io
import stat
import time
import base64
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path

from errors import InvalidRequest, NotFound
from project_files import authorized_project_root
from validation import validate_unlinked_project_path


MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024
MAX_ENCODED_SCREENSHOT_BYTES = ((MAX_SCREENSHOT_BYTES + 2) // 3) * 4
_DATA_URL_RE = re.compile(r'^data:(image/png|image/jpeg);base64,([A-Za-z0-9+/=]+)$')
_IMAGE_SIGNATURES = {
    'image/png': (b'\x89PNG\r\n\x1a\n', '.png'),
    'image/jpeg': (b'\xff\xd8', '.jpg'),
}
_SCREENSHOT_PATTERNS = ('*.png', '*.jpg', '*.jpeg')
# Only names this service generates: no separators, no traversal.
_SCREENSHOT_NAME_RE = re.compile(r'^screenshot_(?:manual|auto)_\d{8}_\d{6}_\d{6}(?:_\d+)?(?:-annotated(?:_\d+)?)?\.(?:png|jpe?g)$')
_LINKED_SCREENSHOTS_DIR = 'Screenshots directory is a link'
# Shown for any write failure instead of the OSError text, which carries the
# absolute project path and OS detail; save_screenshots_bulk copies it into
# each failed item, so the batch response stays free of that detail too.
_SAVE_FAILED_MESSAGE = (
    'Failed to save image. Check that the project folder is writable and the '
    'disk has free space, then try again.'
)


def _screenshots_dir(project_path):
    """The project's screenshot collection directory, checked against the root.

    ``_screenshot_files`` only validates each file relative to this directory,
    so a link or junction at ``screenshots`` itself would pass that check and
    point list, ZIP export and clear at a directory outside the project. Call
    this before probing existence, globbing, or touching any file in it. A
    missing directory passes, so callers keep their missing-collection
    behaviour; a linked project root (a linked import) is allowed.

    Raises ``InvalidRequest`` when the path leaves the project root or crosses
    a link below it.
    """
    screenshots_dir = project_path / 'screenshots'
    if not validate_unlinked_project_path(screenshots_dir, project_path):
        raise InvalidRequest(_LINKED_SCREENSHOTS_DIR)
    return screenshots_dir


def _decode_screenshot(image_data):
    """Validate and decode a supported screenshot data URL."""
    match = _DATA_URL_RE.fullmatch(image_data or '')
    if not match:
        return None, None, ({'error': 'Screenshot must be a PNG or JPEG data URL'}, 400)

    content_type, encoded_image = match.groups()
    if len(encoded_image) > MAX_ENCODED_SCREENSHOT_BYTES:
        return None, None, ({'error': 'Screenshot exceeds the 10 MiB size limit'}, 413)

    try:
        image_bytes = base64.b64decode(encoded_image, validate=True)
    except (ValueError, TypeError):
        return None, None, ({'error': 'Screenshot image data is invalid'}, 400)

    if len(image_bytes) > MAX_SCREENSHOT_BYTES:
        return None, None, ({'error': 'Screenshot exceeds the 10 MiB size limit'}, 413)

    signature, extension = _IMAGE_SIGNATURES[content_type]
    if not image_bytes.startswith(signature):
        return None, None, ({'error': 'Screenshot data does not match its declared image type'}, 400)

    return image_bytes, extension, None


def _screenshot_files(screenshots_dir):
    """Screenshot files the app itself wrote, newest first.

    Only server-generated names (``_SCREENSHOT_NAME_RE``) that are regular
    files and not symlinks or junctions are returned. ``glob`` matches links
    too, and every consumer — the chmod/unlink loop in clear, the zip export
    and the per-file download — would otherwise follow a link planted in the
    project tree to a target outside it.
    """
    files = []
    for pattern in _SCREENSHOT_PATTERNS:
        for file in screenshots_dir.glob(pattern):
            if not _SCREENSHOT_NAME_RE.fullmatch(file.name):
                continue
            if not validate_unlinked_project_path(file, screenshots_dir):
                continue
            try:
                if not stat.S_ISREG(file.lstat().st_mode):
                    continue
            except OSError:
                continue
            files.append(file)
    return sorted(files, reverse=True)


def save_screenshot(project_id, request_data, app_state):
    """Save a screenshot for visual reference in chat.

    Returns ``{'screenshot': ...}``, ``None`` for a missing project, or an
    ``({'error': ...}, status)`` tuple. The tuple form is deliberate: it is
    what ``save_screenshots_bulk`` inspects to record a per-item failure
    without aborting the batch, so these sites must not raise.
    """
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)

    if project_path is None:
        return None  # caller handles 404

    image_data = request_data.get('image', '')
    description = request_data.get('description', '')

    if not image_data:
        return {'error': 'No image data provided'}, 400

    image_bytes, extension, error = _decode_screenshot(image_data)
    if error:
        return error

    # The read path (get_screenshot_file) already refuses links; the write
    # path must too, or a planted `screenshots` link redirects every capture.
    # Returned rather than raised: save_screenshots_bulk records it per item.
    try:
        screenshots_dir = _screenshots_dir(project_path)
    except InvalidRequest as error:
        return error.to_response()
    screenshots_dir.mkdir(exist_ok=True)

    source = request_data.get('source', 'auto')
    if source not in ('manual', 'auto'):
        source = 'auto'

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    filename_stem = f'screenshot_{source}_{timestamp}'

    # An annotated copy of an existing screenshot keeps the original's name
    # with an "-annotated" marker so both stay recognisable in the gallery.
    annotates = request_data.get('annotates')
    if annotates:
        if not isinstance(annotates, str) or not _SCREENSHOT_NAME_RE.fullmatch(annotates):
            return {'error': 'Invalid screenshot reference'}, 400
        if not (screenshots_dir / annotates).is_file():
            return {'error': 'Referenced screenshot not found'}, 404
        original_stem = Path(annotates).stem
        original_stem = re.sub(r'-annotated(?:_\d+)?$', '', original_stem)
        filename_stem = f'{original_stem}-annotated'

    filepath = screenshots_dir / f'{filename_stem}{extension}'
    suffix = 2
    while filepath.exists():
        filepath = screenshots_dir / f'{filename_stem}_{suffix}{extension}'
        suffix += 1
    filename = filepath.name

    # exists() is False for a dangling link, so check the final name too.
    if filepath.is_symlink():
        return {'error': 'Screenshot path is a link'}, 400
    try:
        filepath.write_bytes(image_bytes)
    except OSError:
        return {'error': _SAVE_FAILED_MESSAGE}, 500

    metadata = {
        'filename': filename,
        'timestamp': timestamp,
        'description': description,
        'path': f'screenshots/{filename}'
    }

    return {'status': 'saved', 'screenshot': metadata}


def list_screenshots(project_id, app_state):
    """List all screenshots for a project"""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)

    if project_path is None:
        return None  # caller handles 404

    screenshots_dir = _screenshots_dir(project_path)
    screenshots = []

    if screenshots_dir.exists():
        for file in _screenshot_files(screenshots_dir):
            # Extract timestamp: strip prefix (screenshot_[source_]) and suffix (.png)
            name = file.stem.replace('screenshot_', '')
            if name.startswith('manual_'):
                name = name[7:]
            elif name.startswith('auto_'):
                name = name[5:]
            screenshots.append({
                'filename': file.name,
                'path': f'screenshots/{file.name}',
                # Every capture is user-initiated — a single shot or Capture all.
                # Files tagged _auto_ were written by Capture all in earlier
                # builds; they are the same thing and are reported as such.
                'source': 'manual',
                'timestamp': name
            })

    # `manualCount` is kept as the field name the UI badge reads; it now counts
    # every capture, so the badge agrees with the ZIP and survives a reload.
    return {'screenshots': screenshots, 'count': len(screenshots), 'manualCount': len(screenshots)}


def delete_screenshots(project_id, app_state):
    """Delete all screenshots for a project."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)

    if project_path is None:
        return None  # caller handles 404

    screenshots_dir = _screenshots_dir(project_path)
    deleted = 0
    failed = []

    if screenshots_dir.exists():
        for file in _screenshot_files(screenshots_dir):
            success = False
            for attempt in range(3):
                try:
                    if not os.access(str(file), os.W_OK):
                        os.chmod(str(file), stat.S_IRWXU)
                    file.unlink()
                    success = True
                    break
                except PermissionError:
                    time.sleep(0.3 * (attempt + 1))
                except OSError:
                    time.sleep(0.2)
            if success:
                deleted += 1
            else:
                failed.append(file.name)

    result = {'status': 'ok', 'deleted': deleted}
    if failed:
        result['failed'] = failed
        result['message'] = f'{len(failed)} file(s) could not be deleted (may be locked by another process)'
    return result


def export_screenshots_zip(project_id, app_state):
    """Export all screenshots as a ZIP file — returns (zip_buffer, filename) or raises NotFound."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)

    if project_path is None:
        return None  # caller handles 404

    screenshots_dir = _screenshots_dir(project_path)

    if not screenshots_dir.exists():
        raise NotFound('No screenshots found')

    # Every capture ships: single shots and Capture-all pages alike, including
    # _auto_-tagged files from earlier builds' bulk captures.
    files = list(_screenshot_files(screenshots_dir))
    if not files:
        raise NotFound('No screenshots found')

    zip_buffer = io.BytesIO()

    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
        for i, file_path in enumerate(files, 1):
            arcname = f'screen-{i}.png'
            zip_file.write(file_path, arcname)

    zip_buffer.seek(0)

    return zip_buffer, f'{project_id}-mockups.zip'


MAX_BULK_ITEMS = 50
_ROUTE_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{0,199}$")
INDEX_FILE = 'index.json'


def _read_route_index(project_path: Path) -> dict:
    index_file = project_path / 'screenshots' / INDEX_FILE
    if not validate_unlinked_project_path(index_file, project_path):
        return {}
    try:
        data = json.loads(index_file.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def route_thumbnails(project_path: Path) -> dict:
    """``{route: filename}`` for the latest bulk capture, dropping stale entries."""
    screenshots_dir = project_path / 'screenshots'
    index = _read_route_index(project_path)
    return {
        route: name for route, name in index.items()
        if isinstance(name, str) and _SCREENSHOT_NAME_RE.fullmatch(name)
        and validate_unlinked_project_path(screenshots_dir / name, project_path)
        and (screenshots_dir / name).is_file()
    }


def save_screenshots_bulk(project_id, request_data, app_state):
    """Save one screenshot per route from a bulk capture and record ``route → file``.

    Body: ``{"items": [{"route": "/orders", "image": "data:image/png;base64,..."}]}``.
    Routes must be absolute paths; each image goes through the same validation
    as a single screenshot. The route index (``screenshots/index.json``) is what
    the flow map and deck export use to find thumbnails.
    """
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None

    items = request_data.get('items') if isinstance(request_data, dict) else None
    if not isinstance(items, list) or not items or len(items) > MAX_BULK_ITEMS:
        raise InvalidRequest(f'items must be a list of 1–{MAX_BULK_ITEMS} entries')

    saved = []
    failures = []
    index = None
    for item in items:
        route = item.get('route') if isinstance(item, dict) else None
        if not isinstance(route, str) or not _ROUTE_RE.fullmatch(route) or '//' in route:
            raise InvalidRequest(f'Invalid route: {route!r}')
        # Tagged like a single capture: Capture all is a user action and its
        # pages belong in Export Screenshots alongside the hand-taken ones.
        result = save_screenshot(project_id, {'image': item.get('image', ''), 'source': 'manual',
                                              'description': f'Capture of {route}'}, app_state)
        if isinstance(result, tuple):
            failures.append({'route': route, 'error': result[0].get('error', 'save failed')})
            continue
        if result is None:
            return None
        if index is None:
            index = _read_route_index(project_path)
        index[route] = result['screenshot']['filename']
        saved.append({'route': route, 'filename': result['screenshot']['filename']})

    if index is not None:
        index_file = project_path / 'screenshots' / INDEX_FILE
        if validate_unlinked_project_path(index_file, project_path):
            index_file.write_text(json.dumps(index, indent=2), encoding='utf-8')
    return {'status': 'saved', 'saved': saved, 'failures': failures}


def get_screenshot_file(project_id, filename: str, app_state):
    """Absolute path of one screenshot for ``send_file`` — server-generated names only."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None
    if not isinstance(filename, str) or not _SCREENSHOT_NAME_RE.fullmatch(filename):
        raise InvalidRequest('Invalid screenshot name')
    target = project_path / 'screenshots' / filename
    if not validate_unlinked_project_path(target, project_path) or target.is_symlink():
        raise NotFound('Screenshot not found')
    if not target.is_file():
        raise NotFound('Screenshot not found')
    return target
