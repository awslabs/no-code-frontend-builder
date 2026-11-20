# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reference images: upload, list, delete, and manifest for build-time visual guidance.

Users attach reference images (screenshots, mockups, whiteboard photos) to a
project so Kiro can see what the UI should look like when building or editing.

Images are stored under ``<project>/ncfb/references/`` with a JSON manifest at
``<project>/ncfb/references.json``. Filenames are server-generated UUIDs.
"""

import json
import re
import uuid
import base64
from datetime import datetime, UTC
from pathlib import Path

from config import logger
from errors import InvalidRequest
from screenshot_service import _decode_screenshot
from project_files import APP_STATE_DIR, app_state_dir, ensure_app_state_dir, resolve_project_path
from validation import validate_unlinked_project_path

MAX_REFERENCES = 10
MAX_DESCRIPTION_LEN = 200
_CONTROL_CHAR_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
# Names save_reference_image_to_path generates (uuid4 hex[:12] + decoded type).
_REF_NAME_RE = re.compile(r'^[0-9a-f]{12}\.(?:png|jpg)$')


# ---------------------------------------------------------------------------
# Manifest helpers
# ---------------------------------------------------------------------------

def _require_unlinked(path: Path, project_path: Path) -> Path:
    """Refuse a path reached through a symlink or junction inside the project.

    `ncfb/` may be shipped by an imported repo or written by the agent, so a
    link there would redirect reads, writes and unlink() to host files.
    """
    if not validate_unlinked_project_path(path, project_path):
        raise InvalidRequest('Reference image path is not inside the project')
    return path


def _ref_file_ok(path: Path, project_path: Path) -> bool:
    return validate_unlinked_project_path(path, project_path) and path.is_file()


def _ref_data_url(path: Path) -> str:
    """Return the image as a ``data:`` URL (empty string if unreadable)."""
    mime = 'image/jpeg' if path.suffix.lower() in ('.jpg', '.jpeg') else 'image/png'
    try:
        encoded = base64.b64encode(path.read_bytes()).decode('ascii')
    except OSError:
        return ''
    return f'data:{mime};base64,{encoded}'


def _refs_dir(project_path: Path) -> Path:
    return app_state_dir(project_path) / 'references'


def _manifest_path(project_path: Path) -> Path:
    return app_state_dir(project_path) / 'references.json'


def _load_manifest(project_path: Path) -> list[dict]:
    mp = _manifest_path(project_path)
    if not validate_unlinked_project_path(mp, project_path) or not mp.is_file():
        return []
    try:
        data = json.loads(mp.read_text(encoding='utf-8'))
        if isinstance(data, list):
            # The manifest can ship with an imported repo. Keep only entries
            # this server could have written, so a listed name never becomes
            # a path outside ncfb/references or arbitrary text in a prompt.
            return [e for e in data
                    if isinstance(e, dict)
                    and isinstance(e.get('filename'), str)
                    and _REF_NAME_RE.fullmatch(e['filename'])
                    and isinstance(e.get('description', ''), str)]
    except (json.JSONDecodeError, OSError) as e:
        logger.warning(f"[REF_IMG] Bad manifest at {mp}: {e}")
    return []


def _save_manifest(project_path: Path, entries: list[dict]) -> None:
    mp = _require_unlinked(_manifest_path(project_path), project_path)
    ensure_app_state_dir(project_path)
    mp.write_text(json.dumps(entries, indent=2) + '\n', encoding='utf-8')


def _sanitize_description(desc: str) -> str:
    cleaned = _CONTROL_CHAR_RE.sub('', desc).strip()
    return cleaned[:MAX_DESCRIPTION_LEN]


# ---------------------------------------------------------------------------
# Public API (called from routes)
# ---------------------------------------------------------------------------

def save_reference_image_to_path(project_path: Path, image_data: str, description: str):
    """Validate and persist one reference image under ``project_path``.

    Returns ``(entry, None)`` on success or ``(None, message)`` on rejection.
    Used both by the upload route and by the build stream, which receives
    images in the build request (the project does not exist before the build,
    so the naming screen cannot use the upload route).
    """
    manifest = _load_manifest(project_path)
    if len(manifest) >= MAX_REFERENCES:
        return None, f'Maximum of {MAX_REFERENCES} reference images per project'

    description = _sanitize_description(description)
    if not image_data:
        return None, 'No image data provided'
    if not description:
        return None, 'A description is required for reference images'

    image_bytes, extension, error = _decode_screenshot(image_data)
    if error:
        message = error[0].get('error', 'Invalid image') if isinstance(error, tuple) else 'Invalid image'
        return None, message

    refs = _refs_dir(project_path)
    filename = f"{uuid.uuid4().hex[:12]}{extension}"
    target = refs / filename
    if not (validate_unlinked_project_path(target, project_path)
            and validate_unlinked_project_path(_manifest_path(project_path), project_path)):
        return None, 'Reference image path is not inside the project'
    refs.mkdir(parents=True, exist_ok=True)
    target.write_bytes(image_bytes)

    entry = {
        'filename': filename,
        'description': description,
        'added_at': datetime.now(UTC).isoformat(),
    }
    manifest.append(entry)
    _save_manifest(project_path, manifest)
    return entry, None


def upload_reference_image(project_id: str, request_data: dict, app_state) -> dict | None:
    """Save a reference image for visual guidance during builds and edits.

    Raises ``InvalidRequest`` when ``save_reference_image_to_path`` rejects the
    upload; returns ``None`` for a missing project.
    """
    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)

    if not project_path.exists():
        return None  # 404

    entry, message = save_reference_image_to_path(
        project_path, request_data.get('image', ''), request_data.get('description', ''))
    if message:
        raise InvalidRequest(message)

    # The description is user text and may name people or places; log its
    # length only, never its content.
    logger.info(f"[REF_IMG] Saved {entry['filename']} for {project_id} "
                f"(description: {len(entry['description'])} chars)")
    return {'reference': entry, 'count': len(_load_manifest(project_path))}


def list_reference_images(project_id: str, app_state) -> dict | tuple | None:
    """List all reference images for a project."""
    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)

    if not project_path.exists():
        return None  # 404

    manifest = _load_manifest(project_path)

    # Prune entries whose files no longer exist
    refs = _refs_dir(project_path)
    valid = [e for e in manifest if _ref_file_ok(refs / e['filename'], project_path)]
    if len(valid) != len(manifest):
        _save_manifest(project_path, valid)

    # Inline each image as a data URL so the renderer can show the thumbnail
    # and enlarge dialog for persisted images, not only freshly-added ones.
    enriched = [{**e, 'image': _ref_data_url(refs / e['filename'])} for e in valid]
    return {'references': enriched, 'count': len(valid), 'max': MAX_REFERENCES}


def delete_reference_image(project_id: str, filename: str, app_state) -> dict | None:
    """Delete a single reference image by filename.

    Raises ``InvalidRequest`` for a name that is not a bare, contained
    filename; returns ``None`` for a missing project.
    """
    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)

    if not project_path.exists():
        return None  # 404

    # Validate filename: must be a bare filename, no path separators
    if '/' in filename or '\\' in filename or '..' in filename:
        raise InvalidRequest('Invalid filename')

    # Resolving both sides (the old check) passes when `ncfb/references` is
    # itself a link, because both resolve inside the link target. Refuse any
    # link on the way to the file instead, then unlink only a regular file.
    filepath = _refs_dir(project_path) / filename
    if not validate_unlinked_project_path(filepath, project_path):
        raise InvalidRequest('Invalid filename')
    if filepath.is_file():
        filepath.unlink()

    # Update manifest
    manifest = _load_manifest(project_path)
    manifest = [e for e in manifest if e.get('filename') != filename]
    _save_manifest(project_path, manifest)

    logger.info(f"[REF_IMG] Deleted {filename} from {project_id}")
    return {'status': 'deleted', 'count': len(manifest)}


# ---------------------------------------------------------------------------
# Prompt integration (called from kiro_integration.py)
# ---------------------------------------------------------------------------

def get_reference_image_context(project_path: Path, *, for_build: bool = False) -> str:
    """Return a prompt section describing the project's reference images.

    If the project has no reference images, returns an empty string. Each
    entry names the file and the note the user attached to it.

    ``for_build`` frames the section for the initial build, which inserts it
    into the project requirements: each note is then the user's instruction
    for its image (it may ask for a whole page), Kiro must open every image
    before writing code, and conflicts with the written requirements are
    resolved in the image's favour and reported. Only images attached to that
    build request can be present, because the project is new.

    Otherwise the section is framed for chat edits, where it is prefixed to
    every message: the images are standing references, and a note is not acted
    on unless the user's message asks for it, so an instruction like "give it
    a landing page" is not carried out again on every later edit.
    """
    manifest = _load_manifest(project_path)
    refs = _refs_dir(project_path)
    valid = [e for e in manifest if _ref_file_ok(refs / e['filename'], project_path)]

    if not valid:
        return ''

    if for_build:
        lines = [
            '\n[REFERENCE IMAGES]',
            'The user attached these images to this request. Each note is the user\'s own '
            'instruction for its image: follow it. A note can ask for a whole page or element '
            '(for example "give it a landing page that looks like this"), so treat it as part of '
            'the requirements, not as a caption.',
            '',
        ]
    else:
        lines = [
            '\n[REFERENCE IMAGES]',
            'The user attached these images earlier as design references for this project. '
            'Each note says what the user wanted from that image when they attached it.',
            '',
        ]
    for i, entry in enumerate(valid, 1):
        rel_path = f'{APP_STATE_DIR}/references/{entry["filename"]}'
        lines.append(f'{i}. Note: "{entry["description"]}" — file: {rel_path}')

    lines.append('')
    if for_build:
        lines += [
            'Before writing any code, open every image with your file-reading tool in Image '
            'mode. Do not work from the notes alone.',
            'For the pages and elements an image shows, match its layout, spacing, typography, '
            'imagery and colour as closely as the selected component library allows. Keep the '
            'selected component library and the light/dark colour-scheme rules above.',
            'Where an image conflicts with the written requirements or the project settings (for '
            'example a light, colourful page against a dark theme or other brand colours), follow '
            'the image for what it shows and the requirements for everything else. In your final '
            'summary, list each conflict and how you resolved it.',
        ]
    else:
        lines.append(
            'Open the images that relate to this change with your file-reading tool in Image mode, '
            'and keep your changes consistent with them. Do not act on a note on its own: change '
            'the app only as the user\'s message asks.'
        )
    lines.append('')
    return '\n'.join(lines)
