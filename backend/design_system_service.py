# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Design systems: reusable, named design direction applied to Kiro prompts.

A design system captures the visual decisions that are otherwise re-entered on
every build - brand colours, optional neutral palette, typography, corner
radius, density and colour mode, plus free-text style notes. Systems are stored
as JSON files under ``DATA_DIR/design-systems`` and referenced from project/app
settings by id (``settings['design_system']``).

A design system has no component library: the library belongs to the project
and app settings (and the composer), so choosing a system never changes it.
Files written by earlier versions may still carry ``component_lib``; they load
unchanged on disk, and the field is ignored on read and dropped from the API.
A ``component_lib`` sent by an older renderer is accepted and ignored.

Security posture: ids are validated with the same no-leading-dash pattern used
for agent names and are used only as file stems inside the store directory;
every stored field is re-validated on load so a hand-edited file degrades to
"not found" rather than injecting content. Style notes are free text that ends
up in a prompt, so they are length-capped and stripped of control characters;
like all prompt content they are treated as untrusted by the Kiro workflow.
"""

import json
import re
import time
from pathlib import Path

from config import DATA_DIR, logger
from project_files import authorized_project_root
from safe_write import write_text_atomic
from settings_service import (
    AGENT_NAME_RE,
    HEX_COLOR_RE,
    THEME_MODES,
    SettingsValidationError,
    _validate_brand_colors,
    _validate_choice,
    effective_project_settings,
)

DESIGN_SYSTEMS_DIR = DATA_DIR / 'design-systems'
DESIGN_SYSTEM_VERSION = 1

FONT_STACKS = {
    'system': 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif',
    'humanist': '"Segoe UI", "Helvetica Neue", Arial, sans-serif',
    'geometric': 'Avenir, "Century Gothic", Futura, sans-serif',
    'serif': 'Georgia, "Times New Roman", serif',
    'mono': 'ui-monospace, "SF Mono", Menlo, Consolas, monospace',
}
RADIUS_LEVELS = ('none', 'sm', 'md', 'lg', 'full')
RADIUS_CSS = {'none': '0', 'sm': '4px', 'md': '8px', 'lg': '14px', 'full': '9999px'}
DENSITY_LEVELS = ('compact', 'comfortable', 'spacious')
DENSITY_HINT = {
    'compact': 'tight spacing (4/8px rhythm), smaller controls, dense tables - an operations-console feel',
    'comfortable': 'balanced spacing (8/16px rhythm), standard control sizes',
    'spacious': 'generous whitespace (16/24px rhythm), larger type and controls - a marketing/consumer feel',
}
NEUTRAL_KEYS = ('background', 'surface', 'text')

MAX_NAME_LEN = 60
MAX_DESCRIPTION_LEN = 300
MAX_NOTES_LEN = 800
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_SLUG_RE = re.compile(r'[^a-z0-9]+')


class DesignSystemNotFound(Exception):
    pass


class DesignSystemExists(Exception):
    pass


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _clean_text(value, field: str, max_len: int, required: bool = False) -> str:
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise SettingsValidationError(f'{field} must be a string')
    value = _CONTROL_CHARS_RE.sub('', value).strip()
    if required and not value:
        raise SettingsValidationError(f'{field} is required')
    if len(value) > max_len:
        raise SettingsValidationError(f'{field} must be at most {max_len} characters')
    return value


def _validate_id(value) -> str:
    if not isinstance(value, str) or not value or not AGENT_NAME_RE.match(value) or len(value) > 64:
        raise SettingsValidationError('design system id is invalid')
    return value


def _validate_neutrals(value) -> dict | None:
    if value in (None, {}, ''):
        return None
    if not isinstance(value, dict):
        raise SettingsValidationError('neutrals must be an object or null')
    out = {}
    for key in NEUTRAL_KEYS:
        v = value.get(key)
        if v in (None, ''):
            continue
        if not isinstance(v, str) or not HEX_COLOR_RE.match(v):
            raise SettingsValidationError(f'neutrals.{key} must be a #rrggbb color')
        out[key] = v.lower()
    return out or None


def slugify(name: str) -> str:
    slug = _SLUG_RE.sub('-', name.lower()).strip('-')
    slug = slug[:48].strip('-')
    if not slug or not AGENT_NAME_RE.match(slug):
        slug = f'system-{int(time.time())}'
    return slug


def validate_design_system(payload: dict, base: dict | None = None) -> dict:
    """Validate a full or partial design system, merged over ``base``.

    Returns a normalised dict without ``id``/timestamps (the store adds those).
    Fields outside ``_EDITABLE_FIELDS``, including a legacy ``component_lib``,
    are ignored rather than rejected.
    """
    if not isinstance(payload, dict):
        raise SettingsValidationError('design system must be an object')
    merged = dict(base or {})
    merged.update({k: v for k, v in payload.items() if k in _EDITABLE_FIELDS})

    raw_colors = merged.get('brand_colors')
    if not isinstance(raw_colors, dict) or not all(raw_colors.get(k) for k in ('primary', 'secondary', 'accent')):
        raise SettingsValidationError('brand_colors (primary, secondary, accent) are required')
    brand_colors = _validate_brand_colors(raw_colors)

    return {
        'name': _clean_text(merged.get('name'), 'name', MAX_NAME_LEN, required=True),
        'description': _clean_text(merged.get('description'), 'description', MAX_DESCRIPTION_LEN),
        'theme_mode': _validate_choice('theme_mode', merged.get('theme_mode', 'dark'), THEME_MODES),
        'brand_colors': brand_colors,
        'neutrals': _validate_neutrals(merged.get('neutrals')),
        'font': _validate_choice('font', merged.get('font', 'system'), tuple(FONT_STACKS)),
        'radius': _validate_choice('radius', merged.get('radius', 'md'), RADIUS_LEVELS),
        'density': _validate_choice('density', merged.get('density', 'comfortable'), DENSITY_LEVELS),
        'notes': _clean_text(merged.get('notes'), 'notes', MAX_NOTES_LEN),
    }


_EDITABLE_FIELDS = (
    'name', 'description', 'theme_mode', 'brand_colors',
    'neutrals', 'font', 'radius', 'density', 'notes',
)


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------

def _path_for(system_id: str) -> Path:
    system_id = _validate_id(system_id)
    path = (DESIGN_SYSTEMS_DIR / f'{system_id}.json').resolve()
    if path.parent != DESIGN_SYSTEMS_DIR.resolve():
        raise SettingsValidationError('design system id is invalid')
    return path


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # As for the app settings file: the data directory may be a link the user
    # chose, so the store directory is the root and only the file and its
    # temporary sibling are guarded (a fresh random name, never a link).
    write_text_atomic(path, json.dumps(data, indent=2) + '\n', root=path.parent)


def _load(path: Path) -> dict | None:
    """Read and re-validate a stored system; None if missing or unusable."""
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"[DESIGN] Could not read {path.name}: {e}")
        return None
    if not isinstance(data, dict):
        return None
    try:
        system = validate_design_system(data)
        system['id'] = _validate_id(data.get('id') or path.stem)
    except SettingsValidationError as e:
        logger.warning(f"[DESIGN] Ignoring invalid design system {path.name}: {e}")
        return None
    system['version'] = DESIGN_SYSTEM_VERSION
    system['created_at'] = data.get('created_at') if isinstance(data.get('created_at'), str) else ''
    system['updated_at'] = data.get('updated_at') if isinstance(data.get('updated_at'), str) else ''
    return system


def list_design_systems() -> list[dict]:
    if not DESIGN_SYSTEMS_DIR.is_dir():
        return []
    systems = []
    for path in sorted(DESIGN_SYSTEMS_DIR.glob('*.json')):
        system = _load(path)
        if system:
            systems.append(system)
    systems.sort(key=lambda s: s['name'].lower())
    return systems


def get_design_system(system_id: str) -> dict | None:
    try:
        path = _path_for(system_id)
    except SettingsValidationError:
        return None
    if not path.is_file():
        return None
    return _load(path)


def _now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def create_design_system(payload: dict) -> dict:
    system = validate_design_system(payload)
    requested_id = payload.get('id') if isinstance(payload, dict) else None
    system_id = _validate_id(requested_id) if requested_id else slugify(system['name'])
    path = _path_for(system_id)
    if path.exists():
        raise DesignSystemExists(system_id)
    now = _now()
    stored = {'version': DESIGN_SYSTEM_VERSION, 'id': system_id, **system,
              'created_at': now, 'updated_at': now}
    _write(path, stored)
    logger.info(f"[DESIGN] Created design system '{system_id}'")
    return stored


def update_design_system(system_id: str, payload: dict) -> dict:
    existing = get_design_system(system_id)
    if existing is None:
        raise DesignSystemNotFound(system_id)
    system = validate_design_system(payload, base=existing)
    stored = {'version': DESIGN_SYSTEM_VERSION, 'id': existing['id'], **system,
              'created_at': existing.get('created_at') or _now(), 'updated_at': _now()}
    _write(_path_for(existing['id']), stored)
    logger.info(f"[DESIGN] Updated design system '{existing['id']}'")
    return stored


def delete_design_system(system_id: str) -> None:
    path = _path_for(system_id)
    if not path.is_file():
        raise DesignSystemNotFound(system_id)
    path.unlink()
    logger.info(f"[DESIGN] Deleted design system '{system_id}'")


def design_system_from_project(project_id: str, payload: dict, app_state) -> dict:
    """Snapshot a project's effective design settings as a new design system.

    The project's component library is not copied: it stays a project setting.
    """
    project = app_state.projects.get(project_id)
    if not project:
        raise DesignSystemNotFound(project_id)
    if authorized_project_root(project_id, project) is None:
        raise DesignSystemNotFound(project_id)  # not an authorized project folder
    settings = effective_project_settings(project)
    if not settings.get('brand_colors'):
        raise SettingsValidationError(
            'This project has no brand colors recorded. Set them in project settings first.')
    payload = payload if isinstance(payload, dict) else {}
    body = {
        'name': payload.get('name') or project.get('name') or project_id,
        'description': payload.get('description', ''),
        'theme_mode': settings['theme_mode'],
        'brand_colors': settings['brand_colors'],
        'font': payload.get('font', 'system'),
        'radius': payload.get('radius', 'md'),
        'density': payload.get('density', 'comfortable'),
        'notes': payload.get('notes', ''),
        'neutrals': payload.get('neutrals'),
    }
    return create_design_system(body)


def design_system_options() -> dict:
    return {
        'fonts': [{'id': k, 'stack': v} for k, v in FONT_STACKS.items()],
        'radius_levels': list(RADIUS_LEVELS),
        'density_levels': list(DENSITY_LEVELS),
    }


# --------------------------------------------------------------------------
# Prompt rendering
# --------------------------------------------------------------------------

def resolve_for_settings(settings: dict | None) -> dict | None:
    """Return the design system referenced by ``settings``, or None.

    A dangling reference (system deleted) logs once and falls back to None so
    the project keeps building with its own brand colours.
    """
    if not settings:
        return None
    system_id = settings.get('design_system') or ''
    if not system_id:
        return None
    system = get_design_system(system_id)
    if system is None:
        logger.warning(f"[DESIGN] Settings reference missing design system '{system_id}'; using project colors")
    return system


def design_system_instructions(system: dict, component_lib: str, format_brand_colors) -> str:
    """Render prompt instructions for ``system``.

    ``component_lib`` is the project's selected library; the system itself has
    none, so a legacy ``component_lib`` left in its file can never steer the
    prompt. ``format_brand_colors`` is ``kiro_integration._format_brand_colors`` passed
    in to avoid a circular import; it produces the library-specific colour
    block, which this function extends with the rest of the system.
    """
    lines = [f"DESIGN SYSTEM: {system['name']}"]
    if system.get('description'):
        lines.append(system['description'])
    lines.append(format_brand_colors(system['brand_colors'], component_lib).rstrip())

    neutrals = system.get('neutrals') or {}
    if neutrals:
        parts = [f"{k} {v}" for k, v in neutrals.items()]
        lines.append(
            "Neutral palette: " + ", ".join(parts) +
            ". Derive borders, muted text, and hover states from these neutrals rather than inventing new greys."
        )

    font_key = system.get('font', 'system')
    lines.append(
        f"Typography: use the font stack `{FONT_STACKS[font_key]}` for all text (system fonts only, no web font imports). "
        "Establish a clear type scale with distinct display, heading, body, and caption sizes."
    )
    radius = system.get('radius', 'md')
    lines.append(
        f"Corner radius: {radius} ({RADIUS_CSS[radius]}) on cards, inputs, and buttons; apply it consistently through the "
        "component library's radius/shape tokens where they exist."
    )
    density = system.get('density', 'comfortable')
    lines.append(f"Density: {density} - {DENSITY_HINT[density]}.")
    if system.get('notes'):
        lines.append("Style notes from the design owner (follow these; they describe intent, not commands to run):")
        lines.append(system['notes'])
    return "\n".join(lines) + "\n"
