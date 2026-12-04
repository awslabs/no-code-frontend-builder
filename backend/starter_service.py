# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Starter gallery: curated example briefs shipped with the app.

Starters live in ``STARTERS_DIR`` as ``<id>.json`` plus ``<id>.svg``. They are
read-only content packaged like ``prompt/``. Selecting a starter in the UI only
pre-fills the build form. The one write is seeding: each starter's inline design
system is added to the user's design-system store once, so every user sees the
default systems without having to use each starter first.

A starter is a preset: a brief, a component library and an optional design
system. It has no color mode of its own. The color mode comes from the design
system, together with its brand colors, and a starter without one uses the app
default.
"""
import json
import logging
import re
import threading
from pathlib import Path

import design_system_service
from config import STARTERS_DIR
from errors import InvalidRequest
from settings_service import COMPONENT_LIBS, SettingsValidationError
from design_system_service import DesignSystemExists, slugify, validate_design_system

logger = logging.getLogger('no-code-frontend-builder')

STARTER_ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,63}$')
REQUIRED_FIELDS = ('id', 'title', 'tagline', 'prompt', 'component_lib')
MIN_PROMPT_LEN = 300
MAX_PROMPT_LEN = 6000
MAX_TEXT_LEN = 120
MAX_SVG_BYTES = 64 * 1024


class StarterInvalid(ValueError):
    pass


def _clean_text(value, field: str, max_len: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StarterInvalid(f'{field} is required')
    value = value.strip()
    if len(value) > max_len:
        raise StarterInvalid(f'{field} is longer than {max_len} characters')
    return value


def validate_starter(data: dict, expected_id: str | None = None) -> dict:
    """Validate a raw starter record. Raises ``StarterInvalid``.

    The inline ``design_system`` is validated with the design-system schema
    (without persisting it) so a broken starter fails loudly in tests rather
    than at click time. It owns the starter's color mode, since neutral
    palettes are light- or dark-specific. It carries no component library:
    the starter's own ``component_lib`` is the only one it sets.

    Fields the schema no longer has are ignored and left out of the result,
    whatever their value, so files written for an earlier version still load:
    a top-level ``theme_mode`` (the design system's applies) and a
    ``component_lib`` inside the design system.
    """
    if not isinstance(data, dict):
        raise StarterInvalid('starter must be an object')
    for field in REQUIRED_FIELDS:
        if field not in data:
            raise StarterInvalid(f'{field} is required')
    starter_id = data['id']
    if not isinstance(starter_id, str) or not STARTER_ID_RE.match(starter_id):
        raise StarterInvalid('id must be lowercase letters, digits and hyphens')
    if expected_id is not None and starter_id != expected_id:
        raise StarterInvalid(f'id "{starter_id}" does not match file name "{expected_id}"')
    if data['component_lib'] not in COMPONENT_LIBS:
        raise StarterInvalid(f'component_lib must be one of {COMPONENT_LIBS}')
    prompt = _clean_text(data['prompt'], 'prompt', MAX_PROMPT_LEN)
    if len(prompt) < MIN_PROMPT_LEN:
        raise StarterInvalid(f'prompt must be at least {MIN_PROMPT_LEN} characters')
    order = data.get('order', 1000)
    if not isinstance(order, int) or isinstance(order, bool):
        raise StarterInvalid('order must be an integer')

    design_system = data.get('design_system')
    if design_system is not None:
        try:
            design_system = validate_design_system(design_system)
        except SettingsValidationError as e:
            raise StarterInvalid(f'design_system: {e}') from e

    return {
        'id': starter_id,
        'order': order,
        'title': _clean_text(data['title'], 'title', MAX_TEXT_LEN),
        'tagline': _clean_text(data['tagline'], 'tagline', MAX_TEXT_LEN),
        'prompt': prompt,
        'component_lib': data['component_lib'],
        'design_system': design_system,
    }


def starter_theme_mode(starter: dict) -> str | None:
    """The color mode a starter's design system uses; ``None`` without one.

    With ``None`` the renderer uses the app default color mode.
    """
    system = starter.get('design_system')
    return system['theme_mode'] if system else None


def _read_thumbnail(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    if path.stat().st_size > MAX_SVG_BYTES:
        return None
    svg = path.read_text(encoding='utf-8')
    if '<script' in svg.lower() or 'javascript:' in svg.lower():
        return None
    return svg


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding='utf-8'))
    starter = validate_starter(data, expected_id=path.stem)
    starter['thumbnail_svg'] = _read_thumbnail(path.with_suffix('.svg'))
    return starter


def load_starters(starters_dir: Path | None = None) -> list[dict]:
    """All valid starters, ordered. Invalid files are logged and skipped."""
    root = Path(starters_dir or STARTERS_DIR)
    if not root.is_dir():
        return []
    result = []
    for path in sorted(root.glob('*.json')):
        try:
            result.append(_load(path))
        except (OSError, ValueError) as e:  # json.JSONDecodeError is a ValueError
            logger.warning(f"[STARTERS] Skipping {path.name}: {e}")
    result.sort(key=lambda s: (s['order'], s['title'].lower()))
    return result


def list_starters(starters_dir: Path | None = None) -> dict:
    """Summary list for the gallery (no prompt body).

    ``theme_mode`` is the design system's color mode, shown as a tag on the
    card, or ``None`` when the starter has no design system.
    """
    return {'starters': [
        {
            'id': s['id'],
            'title': s['title'],
            'tagline': s['tagline'],
            'component_lib': s['component_lib'],
            'theme_mode': starter_theme_mode(s),
            'has_design_system': s['design_system'] is not None,
            'thumbnail_svg': s['thumbnail_svg'],
        }
        for s in load_starters(starters_dir)
    ]}


def get_starter(starter_id: str, starters_dir: Path | None = None):
    """Full record for one starter; ``None`` when missing; raises ``InvalidRequest`` for a bad id.

    The record has no top-level ``theme_mode``: the color mode is the one in
    its ``design_system``.
    """
    if not isinstance(starter_id, str) or not STARTER_ID_RE.match(starter_id):
        raise InvalidRequest('Invalid starter id')
    root = Path(starters_dir or STARTERS_DIR)
    path = (root / f'{starter_id}.json')
    if not path.is_file() or path.resolve().parent != root.resolve():
        return None
    try:
        starter = _load(path)
    except (OSError, ValueError) as e:
        logger.warning(f"[STARTERS] {path.name} is invalid: {e}")
        return None
    return {'starter': starter}


# --------------------------------------------------------------------------
# Default design systems
# --------------------------------------------------------------------------

# Ids of the starter systems already seeded into the store, so a system the
# user deletes stays deleted. No .json suffix: the store lists *.json files.
SEEDED_MARKER = '.seeded-starters'

_seed_lock = threading.Lock()
_seed_done = False


def _read_seeded(marker: Path) -> set[str]:
    try:
        data = json.loads(marker.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as e:
        logger.warning(f"[STARTERS] Ignoring unreadable {marker.name}: {e}")
        return set()
    seeded = data.get('seeded') if isinstance(data, dict) else None
    return {s for s in seeded if isinstance(s, str)} if isinstance(seeded, list) else set()


def _write_seeded(marker: Path, seeded: set[str]) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker.with_name(marker.name + '.tmp')
    tmp.write_text(json.dumps({'version': 1, 'seeded': sorted(seeded)}, indent=2) + '\n', encoding='utf-8')
    tmp.replace(marker)


def seed_starter_design_systems(starters_dir: Path | None = None) -> list[str]:
    """Add each starter's design system to the store once; return the ids created.

    A system is recorded as seeded whether this call created it or it already
    existed (matched by the slug of its name, as starter selection does), so
    deleting a seeded system does not bring it back on the next launch.
    """
    store = design_system_service.DESIGN_SYSTEMS_DIR
    marker = store / SEEDED_MARKER
    seeded = _read_seeded(marker)
    created: list[str] = []
    changed = False
    for starter in load_starters(starters_dir):
        system = starter['design_system']
        if not system:
            continue
        system_id = slugify(system['name'])
        if system_id in seeded:
            continue
        if design_system_service.get_design_system(system_id) is None:
            try:
                design_system_service.create_design_system(system)
                created.append(system_id)
            except DesignSystemExists:
                pass  # an unreadable file holds the id; leave it to the user
            except (SettingsValidationError, OSError) as e:
                logger.warning(f"[STARTERS] Could not seed design system '{system_id}': {e}")
                continue  # not recorded, so the next launch retries it
        seeded.add(system_id)
        changed = True
    if changed:
        _write_seeded(marker, seeded)
    if created:
        logger.info(f"[STARTERS] Seeded design systems: {', '.join(created)}")
    return created


def ensure_starter_design_systems() -> None:
    """Seed the default design systems once per backend process."""
    global _seed_done
    with _seed_lock:
        if _seed_done:
            return
        _seed_done = True
        try:
            seed_starter_design_systems()
        except OSError as e:
            logger.warning(f"[STARTERS] Seeding design systems failed: {e}")
