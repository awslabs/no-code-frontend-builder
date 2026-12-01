# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""kiro-cli process plumbing: command construction and invocation.

This is the single module that knows how to run kiro-cli: the platform
recipe (direct argv, or WSL login shell on Windows), auth/model/agent
listing with their caches, model-name validation, prompt temp files, and the
two run helpers (streaming and run-to-JSON). Higher-level concerns live
elsewhere: kiro_parse turns output lines into structured events, and
kiro_integration owns the prompt assembly and the build/chat/ask/spec SSE
generators.

Per AGENTS.md, every Kiro CLI invocation must be routed through
build_kiro_command() here so the platform recipe stays in one place.
"""

import os
import re
import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from config import logger
from global_agent_config import AgentConfigError, read_global_agents
from kiro_parse import extract_json_object
from platform_utils import IS_WINDOWS, USE_WSL, windows_to_wsl_path, get_kiro_bin
from project_agent import ensure_project_agent


# Positive whoami results are cached so the auth gate doesn't spawn a
# subprocess on every chat message. Negative results are never cached:
# the user may sign in at any moment and "Check Again" must see it.
_KIRO_AUTH_CACHE_TTL = 300  # seconds
_kiro_auth_cache: dict[str, Any] = {'result': None, 'at': 0.0}

# The available-models list rarely changes, so successful fetches are cached
# for an hour. Failures are never cached (kiro-cli may not be signed in yet).
_KIRO_MODELS_CACHE_TTL = 3600  # seconds
_kiro_models_cache: dict[str, Any] = {'result': None, 'at': 0.0}

# Common kiro-cli install locations, prepended so non-login-shell gaps in
# .bashrc don't break resolution inside WSL
_KIRO_PATH_EXPORT = 'export PATH="$HOME/.local/bin:$HOME/.kiro/bin:$PATH"'

# The WSL recipe's bash scripts. They are constants: the working directory,
# the kiro-cli path and every kiro-cli argument reach bash as positional
# parameters ("$1", "$@"), never as script text. `wsl.exe --exec` starts bash
# directly; without it wsl.exe hands its whole command line to the user's
# default Linux shell, which would parse (and expand `$`, backticks, ...) the
# script and its arguments once more before bash saw them.
_WSL_KIRO_SCRIPT = f'{_KIRO_PATH_EXPORT}; exec "$@"'
_WSL_KIRO_SCRIPT_IN_DIR = f'{_KIRO_PATH_EXPORT}; cd -- "$1" || exit; shift; exec "$@"'
# $0 for the bash -c script (shown in bash's own error messages).
_WSL_SCRIPT_NAME = 'ncfb-kiro'


def build_kiro_command(kiro_args: list[str], cwd: str | None = None):
    """Build the (cmd, shell) pair for invoking kiro-cli uniformly on all platforms.

    This is the single place that knows the platform recipe: on Windows the
    command runs inside WSL via a login shell (so ~/.bashrc PATH applies) with
    common install dirs prepended and the working directory converted to a WSL
    path; elsewhere it is an argument array. Either way the executable and
    the script are fixed and everything else is a separate argument. Callers
    pass prompts through stdin rather than constructing a shell pipe.

    Returns (cmd, shell) for subprocess.Popen/run. Callers still pass cwd= to
    subprocess themselves.
    """
    kiro_bin = get_kiro_bin()
    if USE_WSL:
        prefix = ['wsl.exe', '--exec', 'bash', '-lc']
        if cwd:
            return [*prefix, _WSL_KIRO_SCRIPT_IN_DIR, _WSL_SCRIPT_NAME,
                    windows_to_wsl_path(cwd), kiro_bin, *kiro_args], False
        return [*prefix, _WSL_KIRO_SCRIPT, _WSL_SCRIPT_NAME, kiro_bin, *kiro_args], False

    return [kiro_bin, *kiro_args], False


def _is_resolved_executable(program: str) -> bool:
    """True when ``program`` is an absolute path to an existing file (POSIX)."""
    return not USE_WSL and os.path.isabs(program) and os.path.isfile(program)


def check_kiro_auth() -> dict:
    """Check whether kiro-cli is installed and signed in via `kiro-cli whoami`.

    Returns {'installed': bool, 'logged_in': bool, 'detail': str}.
    Runs through WSL on Windows, mirroring how builds invoke kiro-cli.
    Successful results are cached for _KIRO_AUTH_CACHE_TTL seconds.
    """
    cached = _kiro_auth_cache['result']
    if cached and (time.time() - _kiro_auth_cache['at']) < _KIRO_AUTH_CACHE_TTL:
        return cached

    cmd, _ = build_kiro_command(['whoami'])

    try:
        result = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=15,
            encoding='utf-8',
            errors='replace'
        )
        output = ((result.stdout or '') + (result.stderr or '')).strip()

        if result.returncode == 0:
            status = {'installed': True, 'logged_in': True, 'detail': output}
            _kiro_auth_cache['result'] = status
            _kiro_auth_cache['at'] = time.time()
            return status

        # Non-zero: distinguish "not installed" from "not logged in". A
        # resolved executable that ran is installed whatever it printed; the
        # text check covers the bare-token and WSL login-shell cases, where
        # the shell reports a missing command.
        not_found = not _is_resolved_executable(cmd[0]) and (
            'not found' in output.lower() or 'no such file' in output.lower())
        logger.warning(f"[KIRO] whoami failed (rc={result.returncode}): {output[:200]}")
        return {
            'installed': not not_found,
            'logged_in': False,
            'detail': output[:500]
        }
    except subprocess.TimeoutExpired:
        logger.warning("[KIRO] whoami timed out")
        return {'installed': True, 'logged_in': False, 'detail': 'kiro-cli whoami timed out'}
    except FileNotFoundError as e:
        return {'installed': False, 'logged_in': False, 'detail': str(e)}
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(f"[KIRO] whoami check failed: {e}")
        return {'installed': False, 'logged_in': False, 'detail': str(e)}


# =============================================================================
# Version and agent-engine compatibility
# =============================================================================

# The project agent (project_agent.py) is written in Kiro's V2 agent format:
# its toolsSettings.*.allowedPaths scope the file tools to the project
# (verified on 2.x; not re-verified on 3.x, see SECURITY.md).
# kiro-cli 3.x also ships a V3 engine, which ignores toolsSettings, and can
# select it by itself (a chat.agentEngine setting, or --trust-all-tools).
# Every chat run therefore pins the V2 engine when the CLI offers the
# selector, and refuses to run when the app cannot tell which engine would
# read the agent: an unreadable version, a 3.x CLI without the selector, or a
# major version this app has not been checked against.
KIRO_AGENT_ENGINE = 'v2'
_KIRO_MAX_SUPPORTED_MAJOR = 3
_KIRO_FIRST_MAJOR_WITH_V3 = 3
_KIRO_VERSION_RE = re.compile(r'\bkiro-cli\S*\s+v?(\d+)\.(\d+)(?:\.(\d+))?')
_BARE_VERSION_RE = re.compile(r'^v?(\d+)\.(\d+)(?:\.(\d+))?\b')
# An option line in clap's help: indented at most six spaces, unlike the
# ten-space description lines that follow it.
_OPTION_LINE_RE = re.compile(r'^ {0,6}(?:-[A-Za-z], )?--[A-Za-z]')
_POSSIBLE_VALUES_RE = re.compile(r'\[possible values: ([^\]]*)\]')
# Whether ``chat --help`` offers ``--agent-engine v2``, per (executable,
# version). The help text changes only with the binary, so it is read once
# per installed version rather than on every run.
_kiro_engine_support_cache: dict[tuple[str, str], bool] = {}


class KiroCliIncompatible(RuntimeError):
    """The installed kiro-cli cannot be run safely by this app version."""


def _run_kiro_probe(kiro_args: list[str]) -> str | None:
    """Output of a short, read-only kiro-cli call, or None when it fails."""
    cmd, _ = build_kiro_command(kiro_args)
    try:
        result = subprocess.run(cmd, shell=False, capture_output=True, text=True,
                                timeout=20, encoding='utf-8', errors='replace')
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"[KIRO] kiro-cli {' '.join(kiro_args)} failed: {exc}")
        return None
    if result.returncode != 0:
        logger.warning(f"[KIRO] kiro-cli {' '.join(kiro_args)} exited with {result.returncode}")
        return None
    return _ANSI_RE.sub('', (result.stdout or '') + (result.stderr or ''))


def parse_kiro_version(output: str) -> tuple[int, int, int] | None:
    """``(major, minor, patch)`` from ``kiro-cli --version`` output, or None.

    The CLI prints ``kiro-cli 3.6.0``. A login shell (WSL) may print profile
    noise first, so a line naming kiro-cli is preferred; a lone version
    number is accepted only when it is the whole output.
    """
    lines = [line.strip() for line in (output or '').splitlines() if line.strip()]
    for line in reversed(lines):
        match = _KIRO_VERSION_RE.search(line)
        if match:
            break
    else:
        match = _BARE_VERSION_RE.match(lines[0]) if len(lines) == 1 else None
    if not match:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or 0)


def help_offers_agent_engine(help_text: str, engine: str = KIRO_AGENT_ENGINE) -> bool:
    """True when ``chat --help`` lists ``--agent-engine`` with ``engine`` as a choice.

    The option's ``[possible values: ...]`` list decides when it is printed;
    otherwise the engine must at least be named in the option's description.
    """
    lines = (help_text or '').splitlines()
    for index, line in enumerate(lines):
        if _OPTION_LINE_RE.match(line) and re.search(r'--agent-engine\b', line):
            block = [line]
            for following in lines[index + 1:]:
                if _OPTION_LINE_RE.match(following):
                    break
                block.append(following)
            text = '\n'.join(block)
            listed = _POSSIBLE_VALUES_RE.search(text)
            if listed:
                return engine in [value.strip() for value in listed.group(1).split(',')]
            return re.search(rf'\b{re.escape(engine)}\b', text) is not None
    return False


def kiro_agent_engine_args() -> list[str]:
    """The engine pin for ``kiro-cli chat``: ``['--agent-engine', 'v2']`` or ``[]``.

    Reads ``kiro-cli --version`` on every call (a version change must not
    reuse an old answer) and ``chat --help`` once per executable and version.
    A 2.x CLI without the selector runs unpinned, as before. Raises
    KiroCliIncompatible, with a message the user can act on, when the version
    cannot be read, when a 3.x or later CLI does not offer the V2 engine, or
    when the major version is above the newest one this app supports.
    """
    version = parse_kiro_version(_run_kiro_probe(['--version']) or '')
    if version is None:
        raise KiroCliIncompatible(
            'Could not read the Kiro CLI version, so No-Code Frontend Builder cannot check '
            'that it supports the agent engine this app needs. Make sure "kiro-cli --version" '
            'works in a terminal, then try again.')
    label = '.'.join(str(part) for part in version)
    major = version[0]
    if major > _KIRO_MAX_SUPPORTED_MAJOR:
        raise KiroCliIncompatible(
            f'Kiro CLI {label} is newer than this version of No-Code Frontend Builder supports '
            f'(Kiro CLI {_KIRO_MAX_SUPPORTED_MAJOR}.x and earlier). Update No-Code Frontend '
            f'Builder, or install Kiro CLI {_KIRO_MAX_SUPPORTED_MAJOR}.x, then try again.')

    key = (get_kiro_bin(), label)
    supported = _kiro_engine_support_cache.get(key)
    if supported is None:
        help_text = _run_kiro_probe(['chat', '--help'])
        supported = help_text is not None and help_offers_agent_engine(help_text)
        if help_text is not None:
            _kiro_engine_support_cache[key] = supported
    if supported:
        return ['--agent-engine', KIRO_AGENT_ENGINE]
    if major >= _KIRO_FIRST_MAJOR_WITH_V3:
        raise KiroCliIncompatible(
            f'Kiro CLI {label} does not offer the {KIRO_AGENT_ENGINE.upper()} agent engine '
            f'("--agent-engine {KIRO_AGENT_ENGINE}") that No-Code Frontend Builder\'s project '
            'agent is written for. Update Kiro CLI, then try again.')
    logger.info(f"[KIRO] kiro-cli {label} has no --agent-engine option; running unpinned")
    return []


def generation_engine_capabilities() -> dict:
    """Probe on demand, not at startup. Follow-up operations still need V2."""
    if USE_WSL:
        return {'version': None, 'v3': False, 'reason': 'V3 generation is not available in WSL.'}
    version = parse_kiro_version(_run_kiro_probe(['--version']) or '')
    help_text = (_run_kiro_probe(['chat', '--help']) or '') if version and version[0] == 3 else ''
    result: dict[str, Any] = {
        'version': '.'.join(map(str, version)) if version else None,
        'v3': bool(help_text and help_offers_agent_engine(help_text, 'v2')
                   and help_offers_agent_engine(help_text, 'v3')),
    }
    if result['v3']:
        from project_agent import v3_default_agent_compatible
        try:
            compatible = v3_default_agent_compatible(_kiro_default_agent_name(strict=True))
        except KiroCliIncompatible as exc:
            return {**result, 'v3': False, 'reason': str(exc)}
        if not compatible:
            return {**result, 'v3': False, 'reason': 'V3 generation cannot preserve the current '
                    'Kiro CLI configuration. Use V2 for this setup.'}
    return result


def require_v3_generation(settings: dict) -> None:
    if settings.get('agent') or settings.get('tool_trust', 'files_and_shell') != 'files_and_shell':
        raise KiroCliIncompatible('V3 generation uses the files-only builder agent. Select the '
                                  'default agent and default tool trust, or switch generation to V2.')
    capability = generation_engine_capabilities()
    if not capability['v3']:
        raise KiroCliIncompatible(capability.get('reason') or 'V3 generation requires Kiro CLI 3.x '
                                  'with both engines. Switch generation back to V2 in Default settings.')


def list_kiro_models() -> dict:
    """List the models kiro-cli offers, via `kiro-cli chat --list-models --format json`.

    Returns {'models': [{'model_name', 'model_id', 'description',
    'rate_multiplier', ...}], 'default_model': str}. Deprecated models are
    filtered out. On any failure returns {'models': [], 'default_model': ''}
    so callers degrade gracefully. Successful results are cached for
    _KIRO_MODELS_CACHE_TTL seconds.
    """
    cached = _kiro_models_cache['result']
    if cached and (time.time() - _kiro_models_cache['at']) < _KIRO_MODELS_CACHE_TTL:
        return cached

    empty = {'models': [], 'default_model': ''}
    cmd, _ = build_kiro_command(['chat', '--list-models', '--format', 'json'])

    try:
        result = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=15,
            encoding='utf-8',
            errors='replace'
        )
        if result.returncode != 0:
            logger.warning(f"[KIRO] list-models failed (rc={result.returncode}): {(result.stderr or '')[:200]}")
            return empty

        data = json.loads((result.stdout or '').strip())
        models = [
            m for m in data.get('models', [])
            if '[deprecated]' not in (m.get('description') or '').lower()
        ]
        listing = {'models': models, 'default_model': data.get('default_model', '')}
        _kiro_models_cache['result'] = listing
        _kiro_models_cache['at'] = time.time()
        return listing
    # ValueError covers JSONDecodeError; TypeError/AttributeError cover a
    # payload whose top level or `models` entries are not JSON objects. The
    # listing is an external contract kiro-cli may change, so all of these
    # degrade to the empty listing rather than failing settings loading.
    except (subprocess.SubprocessError, OSError, ValueError, TypeError, AttributeError) as e:
        logger.warning(f"[KIRO] list-models failed: {e}")
        return empty


# Must start alphanumeric: a leading '-' would let a "model name" be parsed
# as a kiro-cli flag (argument injection) in the list-unavailable fallback
_MODEL_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')
_OUTPUT_TAIL_LINES = 5


def list_kiro_sessions(cwd: str) -> list[dict] | None:
    """kiro-cli's saved conversations for ``cwd``, newest first, or None.

    Each item is ``{'id', 'title', 'updated_at'}``. Uses
    ``kiro-cli chat --list-sessions --format json`` through build_kiro_command,
    so it also works inside WSL, where the session store is not reachable from
    Windows. Returns None (not an empty list) when the listing fails, so a
    caller can tell "no conversations" from "could not tell". Takes about two
    seconds; call it only when a conversation is being started.
    """
    from settings_service import KIRO_SESSION_ID_RE
    cmd, _ = build_kiro_command(['chat', '--list-sessions', '--format', 'json'], cwd=cwd)
    try:
        result = subprocess.run(cmd, cwd=cwd, shell=False, capture_output=True, text=True,
                                timeout=20, encoding='utf-8', errors='replace')
        if result.returncode != 0:
            logger.warning(f"[KIRO] list-sessions failed (rc={result.returncode}): {(result.stderr or '')[:200]}")
            return None
        groups = json.loads((result.stdout or '').strip() or '[]')
        sessions = []
        for group in groups if isinstance(groups, list) else []:
            for s in (group.get('sessions') or []) if isinstance(group, dict) else []:
                sid = s.get('sessionId') if isinstance(s, dict) else None
                if isinstance(sid, str) and KIRO_SESSION_ID_RE.match(sid):
                    sessions.append({'id': sid, 'title': str(s.get('title') or ''),
                                     'updated_at': str(s.get('updatedAt') or '')})
        sessions.sort(key=lambda s: s['updated_at'], reverse=True)
        return sessions
    # The listing is an external contract kiro-cli may change.
    except (subprocess.SubprocessError, OSError, ValueError, TypeError, AttributeError) as e:
        logger.warning(f"[KIRO] list-sessions failed: {e}")
        return None

_KIRO_AGENTS_CACHE_TTL = 300  # seconds
_kiro_agents_cache: dict[str, Any] = {'result': None, 'at': 0.0}
_ANSI_RE = re.compile(r'\x1b\[[0-9;]*[a-zA-Z]')


def list_kiro_agents() -> dict:
    """List the agents kiro-cli can use.

    kiro-cli stores agents as ``<name>.json`` config files. They are read
    directly from the global directory (``~/.kiro/agents``, in the Linux
    home when using WSL). This is more reliable than ``kiro-cli agent list``,
    which prints an ANSI table to
    stderr with no machine-readable option. Returns
    {'agents': [{'name', 'scope', 'description', 'default'}]}; on any failure
    returns {'agents': []}. Results are cached briefly.
    """
    cached = _kiro_agents_cache['result']
    if cached and (time.time() - _kiro_agents_cache['at']) < _KIRO_AGENTS_CACHE_TTL:
        return cached

    default_name = _kiro_default_agent_name()
    seen = {}
    try:
        for name, data in read_global_agents().items():
            description = data.get('description')
            seen[name] = {
                'name': name,
                'scope': 'Global',
                'description': description.strip() if isinstance(description, str) else '',
                'default': name == default_name,
            }
    except AgentConfigError as e:
        logger.warning(f"[KIRO] agent enumeration failed: {e}")

    listing = {'agents': list(seen.values())}
    if listing['agents']:
        _kiro_agents_cache['result'] = listing
        _kiro_agents_cache['at'] = time.time()
    return listing


def _kiro_default_agent_name(*, strict: bool = False, cwd: str | None = None) -> str:
    """V2 accepts a best-effort name; V3 needs proven absence or a global profile."""
    try:
        cmd, _ = build_kiro_command(['settings', 'chat.defaultAgent'], cwd=cwd)
        result = subprocess.run(cmd, cwd=cwd, shell=False, capture_output=True, text=True,
                                timeout=10, encoding='utf-8', errors='replace')
        if result.returncode == 0:
            value = _ANSI_RE.sub('', (result.stdout or '')).strip().strip('"')
            # kiro-cli may append a scope, e.g. "ankit (global)"
            if strict:
                match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9._-]*)\s+\(global\)', value, re.IGNORECASE)
                if not match:
                    raise KiroCliIncompatible('Cannot verify a global Kiro CLI default agent. '
                                              'Use V2 for a workspace-specific or unrecognized agent setting.')
                return match[1]
            return re.sub(r'\s*\((?:global|workspace)\)\s*$', '', value, flags=re.IGNORECASE).strip()
        if result.returncode == 1 and _ANSI_RE.sub('', result.stderr or '').strip() == (
                'error: No value associated with chat.defaultAgent'):
            return ''
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    if strict:
        raise KiroCliIncompatible('Could not check the Kiro CLI default agent. V3 generation was '
                                  'not started. Check your Kiro CLI installation or use V2.')
    return ''


def _kiro_default_effort_for_model(model_id: str) -> str:
    """Best-effort read of kiro-cli's configured default effort for a model.

    kiro-cli has no single global default-effort setting; the default is
    per-model, stored under ``chat.modelDefaults`` as
    ``{"<model>": {"output_config": {"effort": "high"}}}``. Given the model id
    kiro-cli actually ran with (see ``_capture_session_model``), return its
    configured effort, or ``''`` when the model has no entry, the setting is
    unreadable, or we're on WSL (the CLI call is skipped there to stay fast).
    Never fatal: the caller treats ``''`` as "unknown / CLI built-in default".
    """
    model_id = (model_id or '').strip()
    if not model_id or USE_WSL:
        return ''
    try:
        cmd, _ = build_kiro_command(['settings', 'chat.modelDefaults'])
        result = subprocess.run(cmd, shell=False, capture_output=True, text=True,
                                timeout=10, encoding='utf-8', errors='replace')
        if result.returncode != 0:
            return ''
        # Strip ANSI and a trailing "(global)"/"(workspace)" scope before JSON parse.
        raw = _ANSI_RE.sub('', (result.stdout or '')).strip()
        raw = re.sub(r'\s*\((?:global|workspace)\)\s*$', '', raw, flags=re.IGNORECASE).strip()
        if not raw:
            return ''
        defaults = json.loads(raw)
        if not isinstance(defaults, dict):
            return ''
        entry = defaults.get(model_id)
        effort = (entry or {}).get('output_config', {}).get('effort') if isinstance(entry, dict) else None
        return effort if isinstance(effort, str) else ''
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError,
            json.JSONDecodeError, AttributeError):
        return ''


def validate_model_choice(model: str) -> str:
    """Return the model name if it's a known, well-formed model; else ''.

    The name becomes a kiro-cli argument value, so this is a security gate,
    not just UX: a value that could be read as a flag, or an unknown one,
    silently falls back to '' (kiro-cli's configured default).
    """
    model = (model or '').strip()
    if not model or not _MODEL_NAME_RE.match(model):
        return ''
    listing = list_kiro_models()
    known = {m.get('model_name') for m in listing['models']}
    if model in known:
        return model
    # If the model list is unavailable (e.g. not signed in yet at fetch time),
    # don't hard-fail a well-formed name — the regex already blocks injection
    # and kiro-cli itself rejects unknown models with a clear error.
    if not listing['models']:
        return model
    logger.warning(f"[KIRO] Ignoring unknown model choice: {model}")
    return ''


def _write_prompt_tempfile(prompt: str) -> Path:
    """Write a kiro prompt to a uniquely named temp file outside the project.

    Concurrent runs against one project (chat + mock props + critique) used to
    share ``<project>/.kiro_prompt.txt`` and truncate/unlink each other's open
    stdin file mid-run.
    """
    fd, prompt_path = tempfile.mkstemp(prefix='ncfb-kiro-prompt-', suffix='.txt')
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(prompt)
    return Path(prompt_path)


def _kiro_sessions_dir() -> Path:
    """Where kiro-cli writes its per-run session logs (``<kiro home>/sessions/cli``)."""
    home = os.environ.get('KIRO_HOME') or str(Path.home() / '.kiro')
    return Path(home) / 'sessions' / 'cli'


_MODEL_ID_RE = re.compile(r'"modelId"\s*:\s*"([^"]+)"')


def _capture_session_model(since_ts: float) -> str | None:
    """Best-effort: the model id kiro-cli actually used, from the session log.

    kiro-cli records ``"modelId":"..."`` per message in
    ``<kiro home>/sessions/cli/<id>.jsonl`` even when no ``--model`` was passed
    (the account default). Right after a run, the newest jsonl touched during
    it is that run's; return its last modelId. Returns ``None`` on any problem
    (no session dir, WSL where the log is Linux-side, parse failure); the caller
    then falls back to the configured setting.
    """
    if USE_WSL:
        return None  # session log lives inside WSL; not read from Windows here
    try:
        sessions = _kiro_sessions_dir()
        candidates = [p for p in sessions.glob('*.jsonl')
                      if p.stat().st_mtime >= since_ts - 1.0]
        if not candidates:
            return None
        newest = max(candidates, key=lambda p: p.stat().st_mtime)
        matches = _MODEL_ID_RE.findall(newest.read_text(encoding='utf-8', errors='replace'))
        return matches[-1] if matches else None
    except (OSError, ValueError):
        return None


# Raised (or logged) when ensure_project_agent cannot prepare the project's
# agent file; the run is then never started.
_AGENT_NOT_PREPARED = ('Could not prepare the {kind}Kiro agent for this project, so Kiro was not '
                       'started. Check that the project folder exists and that its .kiro and '
                       '.kiro/agents folders are ordinary, writable folders, not links. With All '
                       'tools, its MCP config (.kiro/settings/mcp.json) must also be an ordinary '
                       'file, not a link.')


def run_kiro_stream(prompt: str, cwd: str, app_state=None, resume_id: str | None = None, model: str = '',
                    settings: dict | None = None, read_only: bool = False, exit_info: dict | None = None,
                    *, v3_generation: bool = False):
    """Run kiro-cli with a prompt and stream output

    Args:
        prompt: The prompt to send to Kiro
        cwd: Working directory for the command
        app_state: Retained for call-site compatibility.
        resume_id: Continue this kiro-cli conversation (--resume-id). Without
                   it the run starts a new conversation. See kiro_chat_args.
        model: Legacy override; must already be validated via
               validate_model_choice. Ignored when ``settings`` is given.
        settings: Validated settings dict (see settings_service). Supplies
                  --model/--effort/--agent and the tool-trust flag. When
                  omitted, kiro-cli's configured defaults apply.
        read_only: Ask mode — replace the project's tool-trust preset with the
                   read-only tool set so Kiro can inspect but never write.
    """
    # Deferred on purpose: settings_service imports this module at call time
    # (validate_model_choice, list_kiro_agents), so a module-level import here
    # would close the cycle.
    from settings_service import kiro_chat_args, BUILTIN_DEFAULTS

    env = os.environ.copy()

    if settings is None:
        settings = {**BUILTIN_DEFAULTS, 'model': model or ''}
    # With no agent chosen, fall back to the user's kiro-cli default agent so a
    # build uses the agent (and MCP servers) kiro-cli would use itself.
    if v3_generation:
        from project_agent import ensure_v3_generation_agent
        if read_only or resume_id:
            raise KiroCliIncompatible('V3 generation can only start a new build.')
        require_v3_generation(settings)
        agent_override = ensure_v3_generation_agent(
            Path(cwd), settings, default_agent_name=_kiro_default_agent_name(strict=True, cwd=cwd))
        if not agent_override:
            raise KiroCliIncompatible('Could not prepare the V3 files-only agent. V3 generation '
                                      'requires an ordinary writable agent directory and no standalone '
                                      'Kiro hooks. Switch generation back to V2 to use your configuration.')
    else:
        default_agent = '' if (settings.get('agent') or '').strip() else _kiro_default_agent_name()
        agent_override = ensure_project_agent(Path(cwd), settings, default_agent_name=default_agent,
                                              read_only=read_only)
    if not agent_override:
        # Without the project agent the run would use the user's own agent and
        # the command-line trust flag, with no project path limit (and, for a
        # read-only run, an agent that may pre-approve shell); refuse instead.
        raise RuntimeError(_AGENT_NOT_PREPARED.format(kind='read-only ' if read_only else ''))
    if v3_generation:
        # Native permissions in the named profile grant file access. CLI
        # trust flags would grant broader capabilities than this build needs.
        kiro_args = ['chat', '--agent-engine', 'v3', '--agent', agent_override, '--no-interactive']
        if settings.get('effort'):
            kiro_args.extend(['--effort', settings['effort']])
    else:
        kiro_args = kiro_chat_args(settings, resume_id=resume_id, read_only=read_only, agent_override=agent_override)
    cmd, _ = build_kiro_command(kiro_args, cwd=cwd)
    if USE_WSL:
        logger.info(f"[KIRO] Running via WSL: kiro-cli {' '.join(kiro_args)[:100]}...")

    prompt_file = _write_prompt_tempfile(prompt)
    process = None
    start_ts = time.time()
    try:
        with prompt_file.open('r', encoding='utf-8') as prompt_input:
            process = subprocess.Popen(
                cmd,
                cwd=cwd,
                shell=False,
                stdin=prompt_input,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
                encoding='utf-8',
                errors='replace'  # Replace undecodable chars instead of crashing
            )

            if process.stdout is None:  # pragma: no cover - stdout=PIPE above
                raise RuntimeError('kiro-cli process has no stdout pipe')
            # The last few non-blank lines, without escape codes: kiro-cli's
            # error text when it exits early ("Session '...' not found").
            tail: list[str] = []
            for line in iter(process.stdout.readline, ''):
                if line:
                    text = _ANSI_RE.sub('', line).strip()
                    if text:
                        tail.append(text[:300])
                        del tail[:-_OUTPUT_TAIL_LINES]
                    yield line.rstrip()

            process.wait()
            if exit_info is not None:
                exit_info['code'] = process.returncode
                exit_info['model_used'] = _capture_session_model(start_ts)
                exit_info['output_tail'] = tail
            return process.returncode
    finally:
        # Runs on normal completion, errors, AND GeneratorExit (the SSE
        # client disconnected): never leave a trust-all kiro-cli editing the
        # project after its consumer is gone, and always reap the child.
        if process is not None and process.poll() is None:
            try:
                if IS_WINDOWS and USE_WSL:
                    # Stop Windows interop children while their launcher still
                    # exists; killing wsl.exe first can orphan an npm writer.
                    from process_manager import kill_process_tree
                    kill_process_tree(process)
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
                logger.info('run_kiro_stream: killed kiro-cli after early stream close')
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning('run_kiro_stream: could not kill kiro-cli: %s', exc)
        if prompt_file.exists():
            prompt_file.unlink()


def run_kiro_for_json(prompt: str, cwd: str, app_state=None, timeout: int = 60,
                      settings: dict | None = None, read_only: bool = False) -> dict | None:
    """Run kiro-cli and extract a JSON object from its response.

    ``settings`` defaults to the app-level defaults because this helper runs
    outside any project (e.g. analysing a folder before import). With
    ``read_only`` the run gets only the read/glob/grep tools.
    """
    # Deferred on purpose: settings_service -> kiro_cli cycle (see run_kiro_stream).
    from settings_service import kiro_chat_args, get_app_settings

    env = os.environ.copy()

    effective = settings or get_app_settings()
    default_agent = '' if (effective.get('agent') or '').strip() else _kiro_default_agent_name()
    agent_override = ensure_project_agent(Path(cwd), effective, default_agent_name=default_agent,
                                          read_only=read_only)
    if not agent_override:
        # Same refusal as run_kiro_stream; callers treat None as "no result".
        logger.warning('run_kiro_for_json: %s', _AGENT_NOT_PREPARED.format(kind='read-only ' if read_only else ''))
        return None
    cmd, _ = build_kiro_command(
        kiro_chat_args(effective, read_only=read_only, agent_override=agent_override),
        cwd=cwd,
    )

    prompt_file = _write_prompt_tempfile(prompt)
    try:
        with prompt_file.open('r', encoding='utf-8') as prompt_input:
            result = subprocess.run(
                cmd,
                cwd=cwd,
                shell=False,
                stdin=prompt_input,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                encoding='utf-8',
                errors='replace'
            )

        output = result.stdout + result.stderr
        found = extract_json_object(output)
        if found is None:
            logger.warning('run_kiro_for_json: no JSON object in kiro output (rc=%s, %d chars): %s',
                           result.returncode, len(output), output[-400:].replace('\n', ' | '))
        return found
    except subprocess.TimeoutExpired:
        logger.warning('run_kiro_for_json: kiro-cli timed out after %ss', timeout)
        return None
    except OSError as exc:
        logger.warning('run_kiro_for_json: could not run kiro-cli: %s', exc)
        return None
    finally:
        if prompt_file.exists():
            prompt_file.unlink()
