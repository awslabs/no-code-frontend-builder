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


# Fix PATH for GUI apps (Electron) that don't inherit shell PATH
def setup_path():
    """Add common tool locations to PATH for GUI app environments"""
    # The Electron app sets PATH with bundled node, so we just need to ensure
    # kiro-cli locations are included
    home = os.path.expanduser('~')
    extra_paths = [
        f'{home}/.local/bin',
        f'{home}/.kiro/bin',
        '/opt/homebrew/bin',
        '/usr/local/bin',
    ]

    current_path = os.environ.get('PATH', '')
    for p in extra_paths:
        if os.path.exists(p) and p not in current_path:
            current_path = f'{p}:{current_path}'

    os.environ['PATH'] = current_path
    logger.info(f"Platform: {sys.platform}, USE_WSL: {USE_WSL}")
    logger.info(f"PATH configured: {os.environ['PATH'][:400]}...")


def get_kiro_bin() -> str:
    """Resolve the kiro-cli executable.

    Resolution order:
      1. NO_CODE_FRONTEND_BUILDER_KIRO_BIN env var (set by the Electron app,
         which resolves it
         once via `which kiro-cli`). On Windows this is the WSL-side path.
      2. shutil.which('kiro-cli') as a fallback when launched outside Electron.
      3. The bare 'kiro-cli' token, relying on PATH (last-resort).

    The result is meant to be substituted for the 'kiro-cli' token in commands.
    """
    override = os.environ.get('NO_CODE_FRONTEND_BUILDER_KIRO_BIN')
    if override:
        logger.info(f"[KIRO] Using NO_CODE_FRONTEND_BUILDER_KIRO_BIN: {override}")
        return override

    # On Windows the binary lives inside WSL, so a host-side which() won't find
    # it. Just fall back to the bare token and let the WSL login shell resolve it.
    if not USE_WSL:
        resolved = shutil.which('kiro-cli')
        if resolved:
            logger.info(f"[KIRO] Resolved via which: {resolved}")
            return resolved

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
