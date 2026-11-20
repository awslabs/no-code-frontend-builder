# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Application defaults and per-project settings for Kiro-powered operations.

Two layers, both stored as plain JSON on the local filesystem:

- App defaults live in ``DATA_DIR/settings.json``. New projects inherit them.
- Project settings live in ``<project>/ncfb/project.json``. They are written
  once at creation from the effective defaults and then edited per project,
  so later changes to the app defaults never silently alter an existing
  project (the same rule this codebase already applies to the user's kiro-cli
  model default).

Every field maps to a ``kiro-cli chat`` flag or to existing generation
inputs. Nothing here touches ``~/.kiro`` settings: the user's own kiro-cli
configuration is never read or written, only overridden per invocation via
command-line flags.
"""

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from config import DATA_DIR, logger
from errors import InternalError, InvalidRequest
from project_files import app_state_dir, ensure_app_state_dir, resolve_project_path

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

BUILTIN_DEFAULTS: dict[str, Any] = {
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


def validate_settings(payload: dict, base: dict | None = None) -> dict:
    """Return a complete, validated settings dict.

    ``payload`` may be partial; missing keys are taken from ``base`` (or the
    built-in defaults). Unknown keys are dropped. Raises
    SettingsValidationError on any bad value.
    """
    if not isinstance(payload, dict):
        raise SettingsValidationError('settings must be an object')
    base = deepcopy(base) if base else deepcopy(BUILTIN_DEFAULTS)
    merged = {**base, **{k: v for k, v in payload.items() if k in BUILTIN_DEFAULTS}}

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


# =============================================================================
# Persistence helpers
# =============================================================================

def _read_json(path: Path) -> dict | None:
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"[SETTINGS] Could not read {path}: {e}")
        return None


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    tmp.replace(path)


def _coerce_stored(data: dict | None) -> dict:
    """Load stored settings leniently: bad individual values fall back to
    defaults instead of failing, so a hand-edited file cannot break the app."""
    result = deepcopy(BUILTIN_DEFAULTS)
    if not data:
        return result
    for key in BUILTIN_DEFAULTS:
        if key not in data:
            continue
        try:
            result[key] = validate_settings({key: data[key]})[key]
        except SettingsValidationError as e:
            logger.warning(f"[SETTINGS] Ignoring stored {key}: {e}")
    result['schema_version'] = SETTINGS_VERSION
    return result


# =============================================================================
# App-level defaults
# =============================================================================

def get_app_settings() -> dict:
    return _coerce_stored(_read_json(APP_SETTINGS_FILE))


def update_app_settings(payload: dict) -> dict:
    settings = validate_settings(payload, base=get_app_settings())
    _write_json(APP_SETTINGS_FILE, settings)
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
    existing = _read_json(path)
    if isinstance(existing, dict) and isinstance(existing.get('metadata'), dict):
        out['metadata'] = existing['metadata']
    _write_json(path, out)


def load_project_settings(project_path: Path) -> dict | None:
    """Return the stored settings for a project, or None if it has none yet."""
    data = _read_json(project_settings_path(project_path))
    return _coerce_stored(data) if data is not None else None


def save_project_settings(project_path: Path, settings: dict) -> dict:
    settings = validate_settings(settings)
    _write_project_settings(project_path, settings)
    return settings


def create_project_settings(project_path: Path, overrides: dict | None = None) -> dict:
    """Snapshot the effective defaults (plus any build-time overrides) into a
    new project. Called once when a project is generated or imported."""
    settings = validate_settings(overrides or {}, base=get_app_settings())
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
    data = _read_json(project_settings_path(project_path))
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
    data = _read_json(path)
    if not isinstance(data, dict):
        data = {}
    md = data.get('metadata')
    if not isinstance(md, dict):
        md = {}
    md.update(patch)
    data['metadata'] = md
    _write_json(path, data)
    return md


def effective_project_settings(project: dict) -> dict:
    """Settings for a project entry held in app_state.

    Prefers the persisted file; falls back to legacy top-level keys the
    in-memory entry may carry (component_lib, theme_mode, brand_colors, model)
    and finally to the app defaults. The result is cached on the entry.
    """
    cached = project.get('settings')
    if isinstance(cached, dict) and cached.get('schema_version') == SETTINGS_VERSION:
        return cached

    stored = None
    project_path = Path(project['path']) if project.get('path') else None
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
            stored = validate_settings(legacy, base=get_app_settings())
        except SettingsValidationError:
            stored = get_app_settings()
        if project_path and project_path.exists():
            try:
                _write_project_settings(project_path, stored)
            except OSError as e:
                logger.warning(f"[SETTINGS] Could not persist settings for {project.get('id')}: {e}")

    apply_settings_to_project(project, stored)
    return stored


def apply_settings_to_project(project: dict, settings: dict) -> None:
    """Mirror settings onto the legacy top-level keys other modules read."""
    project['settings'] = settings
    project['component_lib'] = settings['component_lib']
    project['theme_mode'] = settings['theme_mode']
    project['brand_colors'] = settings['brand_colors']
    project['model'] = settings['model']


def update_project_settings(project_id: str, payload: dict, app_state):
    """Route handler body: validate, persist, refresh app_state. Returns
    (dict, status), None for a missing project, or raises InvalidRequest."""
    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)
    if not project_path.exists():
        return None
    if not project:
        app_state.set_project(project_id, {'id': project_id, 'name': project_id,
                                           'path': str(project_path), 'status': 'built'})
        project = app_state.get_project(project_id)

    current = effective_project_settings(project)
    try:
        settings = validate_settings(payload, base=current)
    except SettingsValidationError as e:
        raise InvalidRequest(str(e)) from e
    try:
        _write_project_settings(project_path, settings)
    except OSError as e:
        logger.warning(f"[SETTINGS] Could not persist settings for {project_id}: {e}")
        raise InternalError('Could not save project settings') from e
    apply_settings_to_project(project, settings)
    logger.info(f"[SETTINGS] Project {project_id} settings updated")
    return {'settings': settings}, 200


def get_project_settings(project_id: str, app_state):
    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)
    if not project_path.exists():
        return None
    if not project:
        app_state.set_project(project_id, {'id': project_id, 'name': project_id,
                                           'path': str(project_path), 'status': 'built'})
        project = app_state.get_project(project_id)
    return {'settings': effective_project_settings(project)}


# =============================================================================
# Kiro CLI argument construction
# =============================================================================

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

    That agent also confines the file tools to the project directory through
    ``toolsSettings.*.allowedPaths``. ``--trust-all-tools`` overrides those
    paths (kiro-cli applies the flag over the agent's settings), so with a
    project agent the ``all_tools`` preset emits no trust flag at all: the
    agent's own ``allowedTools`` pre-approve the MCP and web tools and its
    ``toolsSettings`` pre-approve shell and in-project file access, and anything
    else is refused in non-interactive mode. ``--trust-tools=<names>`` does
    not override the paths, so the other presets are passed unchanged.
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
                            "Kiro's file tools still stay inside this project."},
        ],
        'component_libs': list(COMPONENT_LIBS),
        'theme_modes': list(THEME_MODES),
        'builder_themes': list(BUILDER_THEMES),
        'max_reflection_iterations': MAX_REFLECTION_ITERATIONS,
    }
