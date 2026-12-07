# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Input validation and sanitization — pure functions, no Flask or state dependency."""

import re
from pathlib import Path
from config import PROJECT_NAME_PATTERN, RESERVED_NAMES


def validate_project_name(name: str) -> tuple[bool, str]:
    """Validate a project name for security and filesystem safety.

    Returns:
        (is_valid, error_message) - error_message is empty if valid
    """
    if not name:
        return False, "Project name is required"

    name = name.strip()

    if len(name) > 64:
        return False, "Project name must be 64 characters or less"

    if len(name) < 1:
        return False, "Project name cannot be empty"

    # Check for path traversal attempts
    if '..' in name or '/' in name or '\\' in name:
        return False, "Project name cannot contain path separators or '..'"

    # Check reserved names
    if name.lower() in RESERVED_NAMES:
        return False, f"'{name}' is a reserved name and cannot be used"

    # Check pattern (must start with letter, allows spaces for display names)
    if not PROJECT_NAME_PATTERN.match(name):
        return False, "Project name must start with a letter and contain only letters, numbers, spaces, hyphens, and underscores"

    return True, ""


def sanitize_project_name(name: str) -> str:
    """Convert a project name to a safe filesystem name.

    This is used AFTER validation passes to create the actual directory name.
    """
    # Lowercase and replace invalid chars with hyphens
    safe = "".join(c if c.isalnum() or c in '-_' else '-' for c in name.lower())
    # Remove leading/trailing hyphens and collapse multiple hyphens
    safe = re.sub(r'-+', '-', safe).strip('-')
    # Ensure it starts with a letter (prepend 'p-' if needed)
    if safe and not safe[0].isalpha():
        safe = 'p-' + safe
    return safe or 'project'


def validate_project_id(project_id: str) -> bool:
    """Cheap route-boundary check that a project id is a plain folder name.

    Legitimate ids come from sanitize_project_name (letters/digits/hyphens),
    but legacy folders may contain other characters, so this only rejects
    traversal primitives rather than enforcing the strict pattern.
    """
    if not project_id or len(project_id) > 128:
        return False
    if project_id in ('.', '..') or '..' in project_id:
        return False
    if '/' in project_id or '\\' in project_id or '\0' in project_id:
        return False
    # A Windows drive specifier (`D:`) makes `PROJECTS_DIR / project_id`
    # discard PROJECTS_DIR, so every containment check below it passes for a
    # path on another drive. ':' is not legal in a Windows file name and
    # sanitize_project_name never emits it.
    if ':' in project_id:
        return False
    if project_id.startswith('.'):
        return False
    return True


def validate_path_within_directory(path: Path, base_dir: Path) -> bool:
    """Ensure a path is within the expected base directory (prevents traversal attacks)."""
    try:
        # Resolve both paths to absolute, following symlinks
        resolved_path = path.resolve()
        resolved_base = base_dir.resolve()
        return resolved_path.is_relative_to(resolved_base)
    except (OSError, ValueError, RuntimeError):
        return False


def validate_unlinked_project_path(path: Path, project_path: Path) -> bool:
    """Allow a linked project root, but no links in its descendant path."""
    try:
        relative = path.relative_to(project_path)
        if '..' in relative.parts or not validate_path_within_directory(path, project_path):
            return False
        current = project_path
        for part in relative.parts:
            current = current / part
            if current.is_symlink() or (
                hasattr(current, 'is_junction') and current.is_junction()
            ):
                return False
        return True
    except (OSError, ValueError, RuntimeError):
        return False


def require_unlinked_project_path(path: Path, project_path: Path) -> Path:
    """Return ``path`` or raise ``OSError`` if a symlink/junction is on the way.

    For project-tree writers whose callers already handle ``OSError``: a link
    planted by the agent or shipped in an imported repo would otherwise make
    the write (or unlink) land on whatever host file it points at.
    """
    if not validate_unlinked_project_path(path, project_path):
        raise OSError(f'refusing to follow a link inside the project: {path.name}')
    return path


def sanitize_file_path(file_path: str, project_path: Path) -> Path | None:
    """Sanitize a file path to ensure it's within the project directory.

    Returns:
        Resolved Path if safe, None if path is invalid or escapes project directory
    """
    if not file_path:
        return None

    # Remove any null bytes or control characters
    file_path = ''.join(c for c in file_path if c.isprintable() and c != '\x00')

    # Normalize path separators
    file_path = file_path.replace('\\', '/')

    # Remove leading slashes to make it relative
    file_path = file_path.lstrip('/')

    # Construct the full path
    full_path = project_path / file_path

    # Validate it's within the project directory
    if not validate_path_within_directory(full_path, project_path):
        return None

    return full_path


# =============================================================================
# Imported-project run configuration
# =============================================================================

# The run config for an imported project is authored by the analysis LLM (or
# fallback_project_detection), round-tripped through the renderer, stored on
# the project and later turned into process argv by start_with_config. Every
# field that reaches a subprocess is constrained here, at the trust boundary,
# so that neither a hostile import body nor prompt injection in an analysed
# directory can choose the program that runs.

# npx is deliberately absent: `npx <anything>` downloads and executes an
# arbitrary package, so allowing it as a launcher is code execution by name.
CONFIG_ALLOWED_LAUNCHERS = frozenset({'npm', 'pnpm', 'yarn', 'bun'})
CONFIG_ALLOWED_TYPES = frozenset({
    'nextjs', 'vite', 'cra', 'remix', 'astro', 'static', 'unknown',
})
# Key -> validator. Unknown keys are dropped rather than rejected so a newer
# analysis prompt can add informational fields without breaking older clients;
# anything that is not listed here never reaches the stored config.
_CONFIG_PORT_ARG_RE = re.compile(r'^(env:[A-Z][A-Z0-9_]{0,63}|cli:-{1,2}[A-Za-z][A-Za-z0-9-]{0,31})$')
# Environment names a port must never be assigned to. The value written is
# only the port number, so hitting one of these is a broken child rather than
# code execution, but there is no legitimate reason to allow it.
CONFIG_FORBIDDEN_ENV_NAMES = frozenset({
    'PATH', 'HOME', 'SHELL', 'TMPDIR', 'TEMP', 'TMP', 'PWD', 'USER', 'LOGNAME',
    'LD_PRELOAD', 'LD_LIBRARY_PATH', 'DYLD_INSERT_LIBRARIES', 'DYLD_LIBRARY_PATH',
    'NODE_OPTIONS', 'NODE_PATH', 'NPM_CONFIG_PREFIX', 'NPM_CONFIG_CACHE',
    'PYTHONPATH', 'PYTHONSTARTUP', 'BASH_ENV', 'ENV', 'PROMPT_COMMAND',
    'NO_CODE_FRONTEND_BUILDER_API_TOKEN',
})
_CONFIG_TOKEN_RE = re.compile(r'^[A-Za-z0-9@:_./-]+$')
# The only option tokens a dev/install command may pass to the *launcher*.
# Tokens after a `--` separator go to the package script (vite, next, ...),
# not to npm, and are checked only against _CONFIG_TOKEN_RE. The flags listed
# are ones the analysis prompt is known to emit for installs. Anything else
# that starts with '-' before the separator is rejected.
CONFIG_ALLOWED_OPTION_TOKENS = frozenset({
    '--ignore-scripts', '--legacy-peer-deps', '--frozen-lockfile',
    '--no-fund', '--no-audit', '--silent', '--quiet',
})
# Subcommands that execute an arbitrary package or binary.
CONFIG_FORBIDDEN_SUBCOMMANDS = frozenset({'exec', 'x', 'dlx', 'create', 'init', 'explore'})
CONFIG_MAX_COMMAND_LEN = 256
CONFIG_MAX_INSTALL_COMMANDS = 8
# How each dev server this app knows takes the preview port: the forms it
# honours, and the one used for anything else. The app assigns the port and
# waits on it, so the analysis must not leave it out or choose a form the
# server ignores: a Vite config whose port_arg is null starts on Vite's
# default while the app waits on the assigned port, and the preview times
# out. A Vite 'env:PORT' is honoured because a vite.config or a custom server
# can read PORT; the launch then passes --port as well (_config_dev_launch).
# Types not listed keep their validated value.
CONFIG_PORT_ARGS = {
    'vite': (frozenset({'cli:--port', 'env:PORT'}), 'cli:--port'),
    'nextjs': (frozenset({'cli:-p', 'cli:--port', 'env:PORT'}), 'cli:-p'),
    'cra': (frozenset({'env:PORT'}), 'env:PORT'),
}


class ProjectConfigError(ValueError):
    """Raised when an imported-project run config fails validation."""


def _validate_command(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProjectConfigError(f'{field} must be a non-empty string')
    if len(value) > CONFIG_MAX_COMMAND_LEN:
        raise ProjectConfigError(f'{field} is too long')
    parts = value.split()
    # Only the launcher name, never a path: an absolute or relative path here
    # (/bin/bash, ./evil) would be exec'd directly by Popen.
    if parts[0] not in CONFIG_ALLOWED_LAUNCHERS:
        raise ProjectConfigError(
            f'{field} must start with one of {sorted(CONFIG_ALLOWED_LAUNCHERS)}')
    after_separator = False
    for token in parts[1:]:
        # Argument tokens: no shell metacharacters (shell=False already stops
        # them being interpreted, this keeps the stored value legible).
        if not _CONFIG_TOKEN_RE.match(token):
            raise ProjectConfigError(f'{field} contains an unsupported token: {token!r}')
        if token == '--':
            after_separator = True
            continue
        if after_separator:
            # Script arguments (e.g. `-- --strictPort`) are passed through to
            # the dev server by npm; they cannot re-target the launcher.
            continue
        # Launcher options are allowlisted, not denylisted: `--prefix`,
        # `--cwd`, `-C`, `--config` and friends re-target the launcher at a
        # directory or script of the config author's choosing, and the set
        # of such flags differs per launcher. A legitimate dev/install
        # command needs almost none of them.
        if token.startswith('-') and token not in CONFIG_ALLOWED_OPTION_TOKENS:
            raise ProjectConfigError(f'{field} may not use option {token!r}')
        if token in CONFIG_FORBIDDEN_SUBCOMMANDS:
            raise ProjectConfigError(f'{field} may not use {token!r}')
    return ' '.join(parts)


def _validate_relative_dir(value, field: str) -> str:
    """A directory relative to the project root that cannot escape it.

    Lexical check only; the spawn site additionally resolves and contains the
    joined path so a symlink inside the project cannot point outside it.
    """
    if value in (None, '', '.'):
        return '.'
    if not isinstance(value, str) or len(value) > 256:
        raise ProjectConfigError(f'{field} must be a short relative path')
    if value.startswith(('/', '\\')) or re.match(r'^[A-Za-z]:', value):
        raise ProjectConfigError(f'{field} must be relative to the project root')
    normalized = value.replace('\\', '/')
    parts = [p for p in normalized.split('/') if p not in ('', '.')]
    if any(p == '..' for p in parts) or any('\0' in p for p in parts):
        raise ProjectConfigError(f'{field} may not traverse out of the project')
    return '/'.join(parts) or '.'


def validate_project_config(config) -> dict:
    """Return a sanitized copy of an imported-project run config.

    Accepts the shape produced by the analysis prompt / fallback detection and
    rejects anything that would let the stored config pick the program, the
    working directory or the environment of the processes spawned on start.
    Raises ``ProjectConfigError`` with a client-safe message.
    """
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ProjectConfigError('config must be an object')

    clean: dict = {}

    type_ = config.get('type', 'unknown')
    if type_ not in CONFIG_ALLOWED_TYPES:
        raise ProjectConfigError('config.type is not a recognised project type')
    clean['type'] = type_

    if 'dev_command' in config:
        clean['dev_command'] = _validate_command(config['dev_command'], 'config.dev_command')
    clean['dev_cwd'] = _validate_relative_dir(config.get('dev_cwd'), 'config.dev_cwd')

    port_arg = config.get('port_arg')
    if port_arg is not None:
        if not isinstance(port_arg, str) or not _CONFIG_PORT_ARG_RE.match(port_arg):
            raise ProjectConfigError(
                "config.port_arg must be null, 'env:<NAME>' or 'cli:<flag>'")
        if port_arg.startswith('env:') and port_arg[4:] in CONFIG_FORBIDDEN_ENV_NAMES:
            raise ProjectConfigError(f'config.port_arg may not target {port_arg[4:]}')
    # Validated first, so a hostile value is still refused; then corrected for
    # the known types. A config stored before this rule is corrected when
    # start_with_config validates it again.
    if type_ in CONFIG_PORT_ARGS:
        honoured, default = CONFIG_PORT_ARGS[type_]
        if port_arg not in honoured:
            port_arg = default
    clean['port_arg'] = port_arg

    installs = config.get('install_commands', [])
    if installs is None:
        installs = []
    if not isinstance(installs, list) or len(installs) > CONFIG_MAX_INSTALL_COMMANDS:
        raise ProjectConfigError(
            f'config.install_commands must be a list of at most {CONFIG_MAX_INSTALL_COMMANDS} items')
    clean_installs = []
    for i, item in enumerate(installs):
        if not isinstance(item, dict):
            raise ProjectConfigError(f'config.install_commands[{i}] must be an object')
        clean_installs.append({
            'cmd': _validate_command(item.get('cmd', 'npm install'), f'config.install_commands[{i}].cmd'),
            'cwd': _validate_relative_dir(item.get('cwd'), f'config.install_commands[{i}].cwd'),
        })
    clean['install_commands'] = clean_installs

    # Informational fields the renderer shows; copied through when well-typed.
    for key in ('framework', 'language', 'description', 'notes', 'name', 'source_path'):
        value = config.get(key)
        if isinstance(value, str) and len(value) <= 1024:
            clean[key] = value
        elif value is None and key in config:
            clean[key] = None
    if isinstance(config.get('default_port'), int) and 0 < config['default_port'] < 65536:
        clean['default_port'] = config['default_port']
    main_files = config.get('main_files')
    if isinstance(main_files, list):
        clean['main_files'] = [f for f in main_files if isinstance(f, str) and len(f) <= 256][:32]
    if isinstance(config.get('has_backend'), bool):
        clean['has_backend'] = config['has_backend']

    return clean
