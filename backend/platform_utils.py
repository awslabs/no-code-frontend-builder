# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Platform detection, PATH setup, WSL path conversion, npm discovery."""

import os
import sys
import shutil
import subprocess
from config import logger


# Platform detection
IS_WINDOWS = sys.platform == 'win32'
USE_WSL = os.environ.get('NO_CODE_FRONTEND_BUILDER_USE_WSL', '0') == '1'


# =============================================================================
# PATH SETUP & WSL HELPERS
# =============================================================================

def windows_to_wsl_path(win_path: str) -> str:
    """Convert a Windows path to WSL path (e.g., C:\\Users\\... -> /mnt/c/Users/...)"""
    if not win_path:
        return win_path
    # Normalize path separators
    path_str = str(win_path).replace('\\', '/')
    # Convert drive letter (C: -> /mnt/c)
    if len(path_str) >= 2 and path_str[1] == ':':
        drive = path_str[0].lower()
        path_str = f'/mnt/{drive}{path_str[2:]}'
    return path_str


def wsl_to_windows_path(wsl_path: str) -> str:
    """Convert a WSL path to Windows path (e.g., /mnt/c/Users/... -> C:\\Users\\...)"""
    if not wsl_path:
        return wsl_path
    if wsl_path.startswith('/mnt/') and len(wsl_path) > 5:
        drive = wsl_path[5].upper()
        rest = wsl_path[6:].replace('/', '\\')
        return f'{drive}:{rest}'
    return wsl_path


# Folders kiro-cli is commonly installed in, besides the user's own PATH. The
# public installer writes to ~/.local/bin, which a fresh Mac does not have
# until the install runs, often after the app has already started.
_USER_KIRO_DIRS = ('.local/bin', '.kiro/bin')
_SYSTEM_KIRO_DIRS = ('/opt/homebrew/bin', '/usr/local/bin')


def _extra_tool_dirs() -> list[str]:
    """The kiro-cli install folders, with ``~`` resolved now (POSIX only)."""
    if IS_WINDOWS:
        # kiro-cli lives inside WSL there; these are not Windows locations,
        # and '/usr/local/bin' would name a folder on the current drive.
        return []
    home = os.path.expanduser('~')
    return [os.path.join(home, d) for d in _USER_KIRO_DIRS] + list(_SYSTEM_KIRO_DIRS)


def _path_key(entry: str) -> str:
    return os.path.normcase(os.path.normpath(entry))


def setup_path():
    """Add the kiro-cli install folders to PATH for GUI app environments.

    The Electron app starts the backend with its bundled Node.js first on
    PATH, so npm, npx, node and the node that npm's ``#!/usr/bin/env node``
    shebang finds are the bundled ones. The extra folders are therefore
    appended after everything already on PATH, never prepended: a host Node
    in ~/.local/bin or /opt/homebrew/bin must not replace the bundled one.
    Entries are compared whole and normalized, so ``/usr/local/bin`` is still
    added when only ``/usr/local/bin2`` is present. A folder is added even if
    it does not exist yet; ``get_kiro_bin`` looks for kiro-cli again at each
    use, so an install made after the app started is still found.
    """
    entries = [e for e in os.environ.get('PATH', '').split(os.pathsep) if e]
    present = {_path_key(e) for e in entries}
    for extra in _extra_tool_dirs():
        if _path_key(extra) not in present:
            entries.append(extra)
            present.add(_path_key(extra))

    os.environ['PATH'] = os.pathsep.join(entries)
    logger.info(f"Platform: {sys.platform}, USE_WSL: {USE_WSL}")
    logger.info(f"PATH configured: {os.environ['PATH'][:400]}...")


def _executable(candidate: str) -> str | None:
    """``candidate`` (a path or a command name) as an absolute path to an
    executable file, or None.

    shutil.which answers in relative form for a relative path, and for a
    command name found through a relative PATH entry ('.', 'bin'). That
    answer is made absolute here, against the current directory it was just
    checked in: kiro-cli is started with a project folder as its working
    directory, where the relative form would name a different file. An
    absolute answer is returned as it is.
    """
    found = shutil.which(candidate)
    if found is None or os.path.isabs(found):
        return found
    return os.path.abspath(found)


def get_kiro_bin() -> str:
    """Resolve the kiro-cli executable at the point of use.

    Resolution order:
      1. NO_CODE_FRONTEND_BUILDER_KIRO_BIN, set by the Electron app from its
         lookup at launch (empty when it found none). On Windows this is the
         WSL-side path and is used as given. Elsewhere it is used only while
         it still names an executable file.
      2. shutil.which('kiro-cli') with the current PATH.
      3. The known install locations (~/.local/bin, ~/.kiro/bin,
         /opt/homebrew/bin, /usr/local/bin), checked again on every call, so
         a kiro-cli installed after the app started is found without a
         relaunch.
      4. The bare 'kiro-cli' token, relying on PATH (last resort). On Windows
         the WSL login shell resolves it from the user's own PATH.

    Outside WSL, whatever steps 1-3 find is returned as an absolute path
    (see ``_executable``), so a relative override or PATH entry is not
    reinterpreted in the project folder kiro-cli runs in.

    The result is meant to be substituted for the 'kiro-cli' token in commands.
    """
    override = os.environ.get('NO_CODE_FRONTEND_BUILDER_KIRO_BIN')
    if override and USE_WSL:
        logger.info(f"[KIRO] Using NO_CODE_FRONTEND_BUILDER_KIRO_BIN: {override}")
        return override

    # On Windows the binary lives inside WSL, so a host-side which() won't find
    # it. Just fall back to the bare token and let the WSL login shell resolve it.
    if not USE_WSL:
        if override:
            chosen = _executable(override)
            if chosen:
                logger.info(f"[KIRO] Using NO_CODE_FRONTEND_BUILDER_KIRO_BIN: {chosen}")
                return chosen
            logger.warning(f"[KIRO] NO_CODE_FRONTEND_BUILDER_KIRO_BIN is not executable: {override}")
        resolved = _executable('kiro-cli')
        if resolved:
            logger.info(f"[KIRO] Resolved via which: {resolved}")
            return resolved
        for folder in _extra_tool_dirs():
            candidate = _executable(os.path.join(folder, 'kiro-cli'))
            if candidate:
                logger.info(f"[KIRO] Found in a known install location: {candidate}")
                return candidate

    logger.info("[KIRO] Falling back to bare 'kiro-cli' (relying on PATH)")
    return 'kiro-cli'


def find_npm_executable() -> str | None:
    """Find npm executable, checking bundled locations first on Windows."""
    logger.info("[NPM] Searching for npm...")

    if IS_WINDOWS:
        # On Windows, check PATH directories for npm.cmd
        path_dirs = os.environ.get('PATH', '').split(';')
        logger.info(f"[NPM] Checking {len(path_dirs)} PATH directories")

        for path_dir in path_dirs:
            if not path_dir:
                continue
            npm_cmd = os.path.join(path_dir, 'npm.cmd')
            if os.path.isfile(npm_cmd):
                logger.info(f"[NPM] Found npm.cmd at: {npm_cmd}")
                return npm_cmd

        # Fallback to shutil.which
        npm_path = shutil.which('npm.cmd') or shutil.which('npm')
        if npm_path:
            logger.info(f"[NPM] Found npm via which: {npm_path}")
            return npm_path

        logger.error("[NPM] npm.cmd not found in PATH")
        return None
    else:
        # macOS/Linux
        npm_path = shutil.which('npm')
        if npm_path:
            logger.info(f"[NPM] Found npm at: {npm_path}")
            return npm_path
        logger.error("[NPM] npm not found")
        return None


def get_subprocess_kwargs(detached: bool = False) -> dict:
    """Get platform-appropriate subprocess kwargs for background processes."""
    kwargs = {
        'stdout': subprocess.DEVNULL,
        'stderr': subprocess.DEVNULL,
    }
    if IS_WINDOWS:
        if detached:
            kwargs['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]  # Windows-only attrs
    else:
        kwargs['start_new_session'] = True
    return kwargs


# Call setup_path() at module level (preserves current startup behavior)
setup_path()
