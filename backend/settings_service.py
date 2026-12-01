# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Application defaults and per-project settings for Kiro-powered operations.

Two layers, both stored as plain JSON on the local filesystem:

- App defaults live in ``DATA_DIR/settings.json``. New projects inherit them
  except for ``generation_engine``, an app-only choice for first generation.
- Project settings live in ``<project>/ncfb/project.json``. They are written
  once at creation from the effective defaults and then edited per project,
  so later changes to the app defaults never silently alter an existing
  project (the same rule this codebase already applies to the user's kiro-cli
  model default).

The tool-trust preset and the selected agent are the exception: the
project folder travels with an import, so its ``project.json`` cannot grant
trust. Both come from the app-owned ``project_catalog`` record, which only
the settings API and the build request write; a project without a record
gets ``files_and_shell`` and no agent. ``project.json`` keeps a copy of them
as data. A settings save writes the record only when it chooses one of them,
and binds the choice to the directory whose settings the user was shown
(see ``update_project_settings``).

Project settings are read and written only in the project's authorized root
(``project_files.authorized_project_root``): a linked import whose link was
repointed, removed or replaced is neither read nor initialized, and its
settings routes answer "Project not found" until it is removed and imported
again.

Every field maps to a ``kiro-cli chat`` flag or to existing generation
inputs. Nothing here touches ``~/.kiro`` settings: the user's own kiro-cli
configuration is never read or written, only overridden per invocation via
command-line flags.
"""

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from config import DATA_DIR, logger
from errors import Conflict, InternalError, InvalidRequest
from project_files import app_state_dir, authorized_project_root, ensure_app_state_dir, resolve_project_path
from safe_write import write_text_atomic
from validation import validate_unlinked_project_path
import project_catalog

APP_SETTINGS_FILE = DATA_DIR / 'settings.json'
PROJECT_SETTINGS_FILE = 'project.json'
SETTINGS_VERSION = 2

EFFORT_LEVELS = ('', 'low', 'medium', 'high', 'xhigh', 'max')
COMPONENT_LIBS = ('cloudscape', 'shadcn', 'mui', 'chakra', 'antd')
THEME_MODES = ('dark', 'light')
# The builder window's own appearance; independent of a project's theme_mode.
BUILDER_THEMES = ('dark', 'light', 'system')

# Tool-trust preset ids. ``files_and_shell`` (the default) limits Kiro to the
# built-in tools a frontend build needs. ``all_tools`` additionally pre-approves
# the user's MCP servers (each by name) and the web tools through the project
# agent's ``allowedTools``, so it emits no ``--trust-tools`` flag (maps to
# ``None``). The historical ``all`` id is gone on purpose: a stored ``all`` no
# longer validates and ``_coerce_stored`` reads it as the default, so renaming
# cannot silently grant a saved project MCP/web trust. Names match kiro-cli 2.x
# built-ins; in ``--no-interactive`` mode an untrusted tool call is refused
# rather than prompted for (meta tools such as todo_list stay auto-trusted).
TOOL_TRUST_FILES_AND_SHELL = 'files_and_shell'
TOOL_TRUST_ALL = 'all_tools'
TOOL_TRUST_PRESETS = {
    TOOL_TRUST_FILES_AND_SHELL: ('read', 'write', 'shell', 'glob', 'grep', 'code'),
    TOOL_TRUST_ALL: None,
}
# Internal preset used by Ask mode only: Kiro can look but never write or run
# anything. It is deliberately absent from ``TOOL_TRUST_PRESETS`` so it cannot
# be chosen through the settings API; ``kiro_chat_args`` applies it when the
# caller passes ``read_only=True``.
READ_ONLY_TOOLS = ('read', 'glob', 'grep')

MAX_REFLECTION_ITERATIONS = 5
HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
# Same shape as kiro_cli._MODEL_NAME_RE: must start alphanumeric so a
# value can never be parsed as a flag.
AGENT_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
# kiro-cli session ids are UUIDs ("f83ccb29-790e-4213-a796-9e19e394b795").
# Hex and hyphens only, starting with hex, so an id can never read as a flag.
KIRO_SESSION_ID_RE = re.compile(r'^[0-9A-Fa-f][0-9A-Fa-f-]{7,63}$')

PROJECT_DEFAULTS: dict[str, Any] = {
    'schema_version': SETTINGS_VERSION,
    'model': '',
    'effort': '',
    'agent': '',
    'tool_trust': TOOL_TRUST_FILES_AND_SHELL,
    'reflection': {'enabled': True, 'max_iterations': 3},
    'component_lib': 'cloudscape',
    'theme_mode': 'dark',
    'builder_theme': 'system',
    'brand_colors': {'primary': '#8b5cf6', 'secondary': '#ec4899', 'accent': '#06b6d4'},
    'design_system': '',
}
BUILTIN_DEFAULTS = {**PROJECT_DEFAULTS, 'generation_engine': 'v2'}


class SettingsValidationError(ValueError):
    """Raised when a settings payload contains an invalid value."""


# =============================================================================
# Validation
# =============================================================================

def _validate_model(value) -> str:
    # Deferred on purpose: kiro_cli imports kiro_chat_args and the defaults
    # from this module at call time, so a module-level import closes the cycle.
    from kiro_cli import validate_model_choice
    if value is None:
        return ''
    if not isinstance(value, str):
        raise SettingsValidationError('model must be a string')
    value = value.strip()
    if not value:
        return ''
    validated = validate_model_choice(value)
    if not validated:
        raise SettingsValidationError(f'Unknown model: {value}')
    return validated


def _validate_agent(value) -> str:
    # Deferred on purpose: kiro_cli -> settings_service cycle (see _validate_model);
    # tests also monkeypatch kiro_cli.list_kiro_agents.
    from kiro_cli import list_kiro_agents
    if value is None:
        return ''
    if not isinstance(value, str):
        raise SettingsValidationError('agent must be a string')
    value = value.strip()
    if not value:
        return ''
    if not AGENT_NAME_RE.match(value):
        raise SettingsValidationError('Invalid agent name')
    known = {a.get('name') for a in list_kiro_agents().get('agents', [])}
    # Mirror validate_model_choice: if the listing is unavailable (kiro-cli
    # not installed or signed out) accept a well-formed name; the regex already
    # blocks argument injection and kiro-cli rejects unknown agents itself.
    if known and value not in known:
        raise SettingsValidationError(f'Unknown agent: {value}')
    return value


def _validate_reflection(value) -> dict:
    current = deepcopy(BUILTIN_DEFAULTS['reflection'])
    if value is None:
        return current
    if not isinstance(value, dict):
        raise SettingsValidationError('reflection must be an object')
    if 'enabled' in value:
        if not isinstance(value['enabled'], bool):
            raise SettingsValidationError('reflection.enabled must be a boolean')
        current['enabled'] = value['enabled']
    if 'max_iterations' in value:
        iterations = value['max_iterations']
        if isinstance(iterations, bool) or not isinstance(iterations, int):
            raise SettingsValidationError('reflection.max_iterations must be an integer')
        if not 0 <= iterations <= MAX_REFLECTION_ITERATIONS:
            raise SettingsValidationError(
                f'reflection.max_iterations must be between 0 and {MAX_REFLECTION_ITERATIONS}')
        current['max_iterations'] = iterations
    return current


def _validate_brand_colors(value) -> dict | None:
    # None means "no brand palette known": prompts then omit colour
    # instructions entirely instead of inventing a default palette. Legacy and
    # imported projects land here.
    if value is None:
        return None
    current = deepcopy(BUILTIN_DEFAULTS['brand_colors'])
    if not isinstance(value, dict):
        raise SettingsValidationError('brand_colors must be an object')
    for key in ('primary', 'secondary', 'accent'):
        if key in value:
            color = value[key]
            if not isinstance(color, str) or not HEX_COLOR_RE.match(color):
                raise SettingsValidationError(f'brand_colors.{key} must be a #rrggbb color')
            current[key] = color.lower()
    return current


def _validate_choice(field: str, value, choices) -> str:
    if value is None:
        return BUILTIN_DEFAULTS[field]
    if not isinstance(value, str) or value not in choices:
        raise SettingsValidationError(f'{field} must be one of {[c for c in choices if c]}')
    return value


def _validate_design_system(value) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        raise SettingsValidationError('design_system must be a string')
    value = value.strip()
    if value and not AGENT_NAME_RE.match(value):
        raise SettingsValidationError('Invalid design system id')
    return value


def validate_project_settings(payload: dict, base: dict | None = None) -> dict:
    """Return only settings that can be inherited by projects or build requests.

    ``payload`` may be partial; missing keys are taken from ``base`` (or the
    built-in defaults). Unknown keys are dropped. Raises
    SettingsValidationError on any bad value.
    """
    if not isinstance(payload, dict):
        raise SettingsValidationError('settings must be an object')
    base = base or PROJECT_DEFAULTS
    merged = {**base, **{k: v for k, v in payload.items() if k in PROJECT_DEFAULTS}}

    return {
        'schema_version': SETTINGS_VERSION,
        'model': _validate_model(merged.get('model')),
        'effort': _validate_choice('effort', merged.get('effort'), EFFORT_LEVELS),
        'agent': _validate_agent(merged.get('agent')),
        'tool_trust': _validate_choice('tool_trust', merged.get('tool_trust'), tuple(TOOL_TRUST_PRESETS)),
        'reflection': _validate_reflection(merged.get('reflection')),
        'component_lib': _validate_choice('component_lib', merged.get('component_lib'), COMPONENT_LIBS),
        'theme_mode': _validate_choice('theme_mode', merged.get('theme_mode'), THEME_MODES),
        'builder_theme': _validate_choice('builder_theme', merged.get('builder_theme'), BUILDER_THEMES),
        'brand_colors': _validate_brand_colors(merged['brand_colors'] if 'brand_colors' in merged else base.get('brand_colors')),
        'design_system': _validate_design_system(merged.get('design_system')),
    }


def _validate_generation_engine(engine: object, settings: dict) -> str:
    if not isinstance(engine, str) or engine not in ('v2', 'v3'):
        raise SettingsValidationError('generation_engine must be v2 or v3')
    if engine == 'v3':
        if settings.get('agent') not in ('', None):
            raise SettingsValidationError('V3 generation cannot use a selected agent')
        if settings.get('tool_trust', TOOL_TRUST_FILES_AND_SHELL) != TOOL_TRUST_FILES_AND_SHELL:
            raise SettingsValidationError('V3 generation requires files_and_shell tool trust')
    return engine


def validate_settings(payload: dict, base: dict | None = None) -> dict:
    """Validate a complete app preference update, including cross-field constraints."""
    settings = validate_project_settings(payload, base)
    engine = payload.get('generation_engine', (base or BUILTIN_DEFAULTS).get('generation_engine', 'v2'))
    settings['generation_engine'] = _validate_generation_engine(engine, settings)
    return settings


def _without_engine(settings: dict) -> dict:
    if 'generation_engine' not in settings:
        return settings
    return {k: v for k, v in settings.items() if k != 'generation_engine'}


# =============================================================================
# Persistence helpers
# =============================================================================

def _read_json(path: Path) -> dict | None:
    """The JSON object in ``path``, or None when it is missing or unreadable.

    Unreadable includes bytes that are not UTF-8 (UnicodeDecodeError) as well
    as text that is not JSON: both are ValueErrors. A project file can hold
    either after a Kiro run with shell access.
    """
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError) as e:
        logger.warning(f"[SETTINGS] Could not read {path}: {e}")
        return None


def _write_json(path: Path, data: dict, *, root: Path) -> None:
    """Atomically replace ``path``, which must sit in an unlinked directory
    at or below ``root`` and must not itself be a link (see safe_write)."""
    write_text_atomic(path, json.dumps(data, indent=2) + '\n', root=root)


def _read_project_json(project_path: Path) -> dict | None:
    """``ncfb/project.json`` as a dict, or None when missing, unreadable or
    reached through a link (the file is inside the project, and a planted link
    would otherwise feed a host file's contents in as the project's settings)."""
    path = project_settings_path(project_path)
    if not validate_unlinked_project_path(path, Path(project_path)):
        logger.warning(f"[SETTINGS] Ignoring linked {path}")
        return None
    data = _read_json(path)
    if data is not None:
        data.pop('generation_engine', None)
        metadata = data.get('metadata')
        if isinstance(metadata, dict):
            metadata.pop('generation_engine', None)
    return data


def _coerce_stored(data: dict | None) -> dict:
    """Load stored settings leniently: bad individual values fall back to
    defaults instead of failing, so a hand-edited file cannot break the app."""
    result = deepcopy(PROJECT_DEFAULTS)
    if not data:
        return result
    for key in PROJECT_DEFAULTS:
        if key not in data:
            continue
        try:
            result[key] = validate_project_settings({key: data[key]})[key]
        except SettingsValidationError as e:
            logger.warning(f"[SETTINGS] Ignoring stored {key}: {e}")
    result['schema_version'] = SETTINGS_VERSION
    return result


# =============================================================================
# App-level defaults
# =============================================================================

def get_app_settings() -> dict:
    data = (_read_json(APP_SETTINGS_FILE)
            if validate_unlinked_project_path(APP_SETTINGS_FILE, APP_SETTINGS_FILE.parent) else None) or {}
    settings = _coerce_stored(data)
    # Check the raw combination before lenient recovery can discard a bad
    # agent or trust value and accidentally make a stored V3 opt-in effective.
    try:
        engine = _validate_generation_engine(data.get('generation_engine', 'v2'), data)
    except SettingsValidationError as e:
        logger.warning(f"[SETTINGS] Ignoring stored generation_engine: {e}")
        engine = 'v2'
    return {**settings, 'generation_engine': engine}


def update_app_settings(payload: dict) -> dict:
    settings = validate_settings(payload, base=get_app_settings())
    # The data directory is app-owned (and may be a link the user chose); only
    # the file and its temporary sibling are guarded.
    APP_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _write_json(APP_SETTINGS_FILE, settings, root=APP_SETTINGS_FILE.parent)
    logger.info("[SETTINGS] App defaults updated")
    return settings


# =============================================================================
# Per-project settings
# =============================================================================

def project_settings_path(project_path: Path) -> Path:
    """``<project>/ncfb/project.json``."""
    return app_state_dir(Path(project_path)) / PROJECT_SETTINGS_FILE


def _write_project_settings(project_path: Path, settings: dict) -> None:
    ensure_app_state_dir(Path(project_path))
    path = project_settings_path(project_path)
    # Preserve the metadata sub-object. Settings writes (a user save, the
    # effective-settings auto-persist) must never drop build metadata, which
    # update_project_metadata() owns and which lives outside the settings schema.
    out = dict(settings)
    existing = _read_project_json(project_path)
    if isinstance(existing, dict) and isinstance(existing.get('metadata'), dict):
        out['metadata'] = existing['metadata']
    _write_json(path, out, root=Path(project_path))


def load_project_settings(project_path: Path) -> dict | None:
    """Return the stored settings for a project, or None if it has none yet."""
    data = _read_project_json(project_path)
    return _coerce_stored(data) if data is not None else None


def save_project_settings(project_path: Path, settings: dict) -> dict:
    settings = validate_project_settings(settings)
    _write_project_settings(project_path, settings)
    return settings


def create_project_settings(project_path: Path, overrides: dict | None = None) -> dict:
    """Snapshot the effective defaults (plus any build-time overrides) into a
    new project. Called once when a project is generated or imported."""
    settings = validate_project_settings(overrides or {}, base=get_app_settings())
    _write_project_settings(project_path, settings)
    return settings


# =============================================================================
# Per-project metadata (build configuration + lifecycle timestamps)
#
# Metadata is a ``metadata`` sub-object in project.json, kept separate from
# settings so the settings validator (which drops unknown keys) never strips
# it. ``_write_project_settings`` preserves it across settings writes; these
# two helpers are the only writers of the sub-object itself.
# =============================================================================

def load_project_metadata(project_path: Path) -> dict:
    """Return the project's metadata sub-object, or ``{}`` if it has none."""
    data = _read_project_json(project_path)
    md = data.get('metadata') if isinstance(data, dict) else None
    return md if isinstance(md, dict) else {}


def update_project_metadata(project_path: Path, patch: dict) -> dict:
    """Merge ``patch`` into the project's metadata sub-object and persist it.

    Settings keys already in the file are left untouched (and vice versa:
    ``_write_project_settings`` preserves metadata), so the two writers compose
    in any order. ``None`` values are written through, so ``creation_complete``
    can be initialised to null at submit and filled in on completion.
    """
    ensure_app_state_dir(Path(project_path))
    path = project_settings_path(project_path)
    data = _read_project_json(project_path)
    if not isinstance(data, dict):
        data = {}
    md = data.get('metadata')
    if not isinstance(md, dict):
        md = {}
    md.update(_without_engine(patch))
    data['metadata'] = md
    _write_json(path, data, root=Path(project_path))
    return md


def catalog_trust(project_id, project_path=None) -> tuple[str, str]:
    """``(tool_trust, agent)`` from the project's catalog record.

    The only source of either value for an existing project. No record, or a
    value that no longer validates, gives the restricted default: the
    ``files_and_shell`` preset and no agent. So does a record whose
    ``dir_identity`` is missing or no longer matches the directory at
    ``project_path`` (default: the project's conventional location): a
    folder put at the same path outside the app, or a link now pointing
    elsewhere, is not the directory the trust was chosen for. It keeps the
    default until the trust is chosen again for it.
    """
    record = project_catalog.get(project_id) if project_id else None
    tool_trust, agent = TOOL_TRUST_FILES_AND_SHELL, ''
    if record and not project_catalog.same_directory(
            record['dir_identity'], project_path or resolve_project_path(project_id)):
        record = None
    if record:
        if record['tool_trust'] in TOOL_TRUST_PRESETS:
            tool_trust = record['tool_trust']
        if record['agent'] and AGENT_NAME_RE.match(record['agent']):
            agent = record['agent']
    return tool_trust, agent


def _with_catalog_trust(project: dict, settings: dict, project_path: Path | None = None) -> dict:
    tool_trust, agent = catalog_trust(project.get('id'), project_path or project.get('path') or None)
    if settings.get('tool_trust') == tool_trust and settings.get('agent') == agent:
        return settings
    return {**settings, 'tool_trust': tool_trust, 'agent': agent}


def _settings_root(project: dict) -> Path | None:
    project_id = project.get('id')
    if isinstance(project_id, str) and project_id:
        return authorized_project_root(project_id, project)
    path = Path(project['path'])
    return None if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()) else path


def effective_project_settings(project: dict) -> dict:
    """Settings for a project entry held in app_state.

    Prefers the persisted file; falls back to legacy top-level keys the
    in-memory entry may carry (component_lib, theme_mode, brand_colors, model)
    and finally to the app defaults. ``tool_trust`` and ``agent`` always come
    from the catalog (see ``catalog_trust``), never from the file. The result
    is cached on the entry.

    An entry whose path is not the project's authorized root (a stale or
    unrecorded link) gets the app defaults with the restricted trust: no
    file there is read or written, and nothing is cached on the entry.
    """
    project.pop('generation_engine', None)
    cached = project.get('settings')
    if isinstance(cached, dict) and 'generation_engine' in cached:
        cached = project['settings'] = _without_engine(cached)
    project_path = _settings_root(project) if project.get('path') else None
    if project.get('path') and project_path is None:
        return {**_without_engine(get_app_settings()), 'tool_trust': TOOL_TRUST_FILES_AND_SHELL, 'agent': ''}
    if isinstance(cached, dict) and cached.get('schema_version') == SETTINGS_VERSION:
        settings = _with_catalog_trust(project, cached, project_path)
        if settings is not cached:
            apply_settings_to_project(project, settings)
        return settings

    stored = None
    if project_path:
        stored = load_project_settings(project_path)

    if stored is None:
        # Legacy project (built before settings existed) or an import: start
        # from the app defaults, keep whatever the in-memory entry already
        # knows, and infer the component library from the project itself.
        legacy = {k: project[k] for k in ('component_lib', 'theme_mode', 'model')
                  if project.get(k)}
        legacy['brand_colors'] = project.get('brand_colors') or None
        if 'component_lib' not in legacy and project_path and project_path.exists():
            # Deferred on purpose: process_manager imports this function at call
            # time, so a module-level import here would close the cycle.
            from process_manager import _infer_component_lib
            legacy['component_lib'] = _infer_component_lib(project_path)
        try:
            stored = validate_project_settings(legacy, base=get_app_settings())
        except SettingsValidationError:
            stored = _without_engine(get_app_settings())
        stored = _with_catalog_trust(project, stored, project_path)
        if project_path and project_path.exists():
            try:
                _write_project_settings(project_path, stored)
            except OSError as e:
                logger.warning(f"[SETTINGS] Could not persist settings for {project.get('id')}: {e}")
    else:
        stored = _with_catalog_trust(project, stored, project_path)

    apply_settings_to_project(project, stored)
    return stored


def apply_settings_to_project(project: dict, settings: dict) -> None:
    """Mirror settings onto the legacy top-level keys other modules read."""
    project.pop('generation_engine', None)
    project['settings'] = _without_engine(settings)
    project['component_lib'] = settings['component_lib']
    project['theme_mode'] = settings['theme_mode']
    project['brand_colors'] = settings['brand_colors']
    project['model'] = settings['model']


# A project settings payload that carries either key is the explicit choice
# that grants trust; any other save leaves the catalog record alone.
TRUST_FIELDS = ('tool_trust', 'agent')
FOLDER_NOT_CONFIRMED = ('Could not confirm that the project folder is still the one whose settings '
                        'were loaded, so the tool trust and agent were not changed. Reopen the '
                        'settings and choose them again.')


def directory_token(identity: list[int] | None) -> str | None:
    """Opaque token for a directory identity (``project_catalog.directory_identity``),
    or None when the identity is unknown.

    ``GET`` hands it out with the settings it read; a save that chooses the
    trust must echo it, so the choice applies to the directory the user was
    shown, not to whatever is at the path when the save arrives.
    """
    if identity is None:
        return None
    return hashlib.sha256(f'{identity[0]}:{identity[1]}'.encode('ascii')).hexdigest()[:32]


def _confirm_directory(identity: list[int] | None, project_path: Path) -> None:
    if identity is None or not project_catalog.same_directory(identity, project_path):
        raise Conflict(FOLDER_NOT_CONFIRMED)


def _bind_trust(project_id: str, project_path: Path, identity: list[int] | None, settings: dict) -> None:
    """Write the chosen ``tool_trust`` and ``agent`` bound to ``identity``.

    The directory is checked again just before the write and right after it.
    If it changed, the record is put back as it was and the save is refused,
    so the choice is bound neither to the replacement nor, unasked, to the
    folder moved away.
    """
    _confirm_directory(identity, project_path)
    previous = project_catalog.get(project_id)
    record = project_catalog.update(project_id, tool_trust=settings['tool_trust'],
                                    agent=settings['agent'], dir_identity=identity)
    if project_catalog.same_directory(identity, project_path):
        return
    if previous is None:
        project_catalog.remove(project_id, instance_id=record['instance_id'])
    else:
        project_catalog.update(project_id, tool_trust=previous['tool_trust'], agent=previous['agent'],
                               dir_identity=previous['dir_identity'])
    raise Conflict(FOLDER_NOT_CONFIRMED)


def update_project_settings(project_id: str, payload: dict, app_state):
    """Route handler body: validate, persist, refresh app_state. Returns
    (dict, status), None for a missing project, or raises InvalidRequest.

    A payload without ``tool_trust`` or ``agent`` never writes the catalog
    record: an unrelated save cannot rewrite or rebind the grant. A payload
    with either one is an explicit choice. It must carry the
    ``directory_token`` from the ``GET`` whose settings the user chose from,
    and the directory at the path must keep that identity from the start of
    the request through the catalog write; otherwise it raises ``Conflict``
    and the record is left as it was.
    """
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    chooses_trust = isinstance(payload, dict) and any(k in payload for k in TRUST_FIELDS)
    if project_path is None:
        if chooses_trust and payload.get('directory_token') and project_catalog.get(project_id):
            raise Conflict(FOLDER_NOT_CONFIRMED)
        return None
    # Before anything is read or written: the directory this request is about.
    identity = project_catalog.directory_identity(project_path)
    if not project_path.exists():
        return None
    if chooses_trust:
        token = payload.get('directory_token')
        if identity is None or not isinstance(token, str) or token != directory_token(identity):
            raise Conflict(FOLDER_NOT_CONFIRMED)
    if not project:
        app_state.set_project(project_id, {'id': project_id, 'name': project_id,
                                           'path': str(resolve_project_path(project_id)), 'status': 'built'})
        project = app_state.get_project(project_id)

    current = effective_project_settings(project)
    try:
        settings = validate_project_settings(payload, base=current)
    except SettingsValidationError as e:
        raise InvalidRequest(str(e)) from e
    try:
        if chooses_trust:
            _confirm_directory(identity, project_path)
        _write_project_settings(project_path, settings)
        if chooses_trust:
            # The catalog record, the only place tool_trust and agent are
            # read from. Written last, so a failed save never leaves the
            # record wider than the file.
            _bind_trust(project_id, project_path, identity, settings)
    except OSError as e:
        logger.warning(f"[SETTINGS] Could not persist settings for {project_id}: {e}")
        raise InternalError('Could not save project settings') from e
    apply_settings_to_project(project, settings)
    logger.info(f"[SETTINGS] Project {project_id} settings updated")
    return {'settings': settings, 'directory_token': directory_token(identity)}, 200


def get_project_settings(project_id: str, app_state):
    """The effective settings and the ``directory_token`` of the directory
    they were read from (taken first, so a folder replaced while they are
    read gets a token that no longer matches)."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None
    identity = project_catalog.directory_identity(project_path)
    if not project_path.exists():
        return None
    if not project:
        app_state.set_project(project_id, {'id': project_id, 'name': project_id,
                                           'path': str(resolve_project_path(project_id)), 'status': 'built'})
        project = app_state.get_project(project_id)
    return {'settings': effective_project_settings(project), 'directory_token': directory_token(identity)}


# =============================================================================
# Kiro CLI argument construction
# =============================================================================

def _kiro_agent_engine_args() -> list[str]:
    # Deferred on purpose, like _validate_model: kiro_cli imports this module
    # at call time.
    from kiro_cli import kiro_agent_engine_args
    return kiro_agent_engine_args()


def kiro_chat_args(settings: dict | None, resume_id: str | None = None, read_only: bool = False,
                   agent_override: str | None = None) -> list[str]:
    """Translate settings into ``kiro-cli chat`` arguments.

    Always includes ``--no-interactive``. The tool-trust flag is derived from
    the preset, never from user-supplied tool names. ``read_only`` overrides
    the project's preset with ``READ_ONLY_TOOLS`` (Ask mode).

    ``resume_id`` continues that exact conversation (``--resume-id``). The
    app never uses ``--resume``: it means "the most recent conversation in
    this directory", and the design review, architecture doc and reflection
    passes all start conversations in the project directory, so a bare
    resume continued whichever of them ran last, and failed outright while
    one of them was still running. The id must look like a kiro-cli session
    id; anything else raises ValueError rather than reaching the command line.

    The model is not passed as ``--model``: kiro-cli 2.21 ignores that flag
    in non-interactive mode. It travels in a generated project-local agent
    instead (see ``project_agent``), whose name arrives as ``agent_override``
    and replaces the user's agent choice for the run.

    That agent also scopes the file tools to the project directory through
    ``toolsSettings.*.allowedPaths`` (verified on kiro-cli 2.x only; see
    SECURITY.md for 3.x). ``--trust-all-tools`` overrides those
    paths (kiro-cli applies the flag over the agent's settings), so with a
    project agent the ``all_tools`` preset emits no trust flag at all: the
    agent's own ``allowedTools`` pre-approve the MCP and web tools and its
    ``toolsSettings`` pre-approve shell and in-project file access, and anything
    else is refused in non-interactive mode. ``--trust-tools=<names>`` does
    not override the paths, so the other presets are passed unchanged.

    That agent is in the V2 agent format, so the V2 engine is pinned with
    ``--agent-engine v2`` when the installed CLI offers the option (see
    ``kiro_cli.kiro_agent_engine_args``, which raises ``KiroCliIncompatible``
    for a CLI the app cannot run safely). The trust flags are unaffected.
    """
    settings = settings or BUILTIN_DEFAULTS
    args = ['chat']
    if resume_id:
        if not KIRO_SESSION_ID_RE.match(resume_id):
            raise ValueError('invalid kiro-cli session id')
        args.extend(['--resume-id', resume_id])
    if settings.get('effort'):
        args.extend(['--effort', settings['effort']])
    agent = agent_override or settings.get('agent')
    if agent:
        args.extend(['--agent', agent])
    args.extend(_kiro_agent_engine_args())
    args.append('--no-interactive')

    if read_only:
        args.append('--trust-tools=' + ','.join(READ_ONLY_TOOLS))
        return args
    preset_id = settings.get('tool_trust') or TOOL_TRUST_FILES_AND_SHELL
    if preset_id not in TOOL_TRUST_PRESETS:
        preset_id = TOOL_TRUST_FILES_AND_SHELL
    preset = TOOL_TRUST_PRESETS[preset_id]
    if preset is None:
        # all_tools: the project agent's allowedTools pre-approve the MCP and
        # web tools by name; --trust-all-tools would override the agent's path
        # scope, so it is emitted only as the fallback when no project agent
        # was rendered.
        if not agent_override:
            args.append('--trust-all-tools')
    else:
        args.append('--trust-tools=' + ','.join(preset))
    return args


def settings_options() -> dict:
    """Static choices the settings UI renders."""
    return {
        'effort_levels': [e for e in EFFORT_LEVELS if e],
        'tool_trust_presets': [
            {'id': TOOL_TRUST_FILES_AND_SHELL, 'label': 'Files and shell only (default)',
             'description': "Kiro edits this project's files and runs commands, such as npm, "
                            'without asking. Commands are not limited to this folder. '
                            'MCP servers and web search are off.'},
            {'id': TOOL_TRUST_ALL, 'label': 'All tools (experimental)', 'experimental': True,
             'description': 'Also lets Kiro use your MCP servers and web search without asking. '
                            "Kiro's agent settings scope its file tools to this project, but on "
                            'Kiro CLI 3.x they may not stay inside it.'},
        ],
        'component_libs': list(COMPONENT_LIBS),
        'theme_modes': list(THEME_MODES),
        'builder_themes': list(BUILDER_THEMES),
        'max_reflection_iterations': MAX_REFLECTION_ITERATIONS,
    }
