# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kiro IDE detection and launch.

Detection runs once (lazily, cached) and only looks at fixed, well-known
locations: the ``kiro`` launcher on PATH and the standard install directory
per platform. Nothing here takes user input; the only variable part of the
launch command is the project path, which the caller has already validated.

On Windows the PATH launcher is usually ``bin\\kiro.cmd``, a batch file.
Windows runs a batch file through ``cmd.exe``, which parses its arguments
again (``&``, ``%``, ``^`` and the like keep their cmd.exe meaning, and
Python's argument quoting does not protect them). A project path with such
a character is therefore given to ``Kiro.exe`` instead, which receives its
arguments without that second parse, or refused when no ``Kiro.exe`` is
found.
"""
import ntpath
import os
import re
import shutil
import sys
from pathlib import Path

from config import logger

INSTALL_URL = 'https://kiro.dev/'
NOT_INSTALLED_MESSAGE = (
    f'Please install Kiro IDE from {INSTALL_URL} and restart No-Code Frontend Builder'
)

_cache: dict | None = None


def _mac_app_bundles() -> list[Path]:
    return [Path('/Applications/Kiro.app'), Path.home() / 'Applications' / 'Kiro.app']


def _windows_exe() -> Path | None:
    local = os.environ.get('LOCALAPPDATA')
    if not local:
        return None
    return Path(local) / 'Programs' / 'Kiro' / 'Kiro.exe'


def detect_kiro_ide(platform: str | None = None, which=shutil.which, exists=lambda p: Path(p).exists()) -> dict:
    """Return ``{'installed': bool, 'launcher': 'path'|'app'|None, 'command': [...]}``.

    ``command`` is the argv prefix; the project path is appended at launch.
    Parameters exist for tests; production callers use the defaults.
    """
    platform = platform or sys.platform
    if platform == 'win32':
        for name in ('kiro.cmd', 'kiro'):
            found = which(name)
            if found:
                return {'installed': True, 'launcher': 'path', 'command': [found]}
        exe = _windows_exe()
        if exe and exists(exe):
            return {'installed': True, 'launcher': 'app', 'command': [str(exe)]}
        return {'installed': False, 'launcher': None, 'command': []}

    found = which('kiro')
    if found:
        return {'installed': True, 'launcher': 'path', 'command': [found]}
    if platform == 'darwin':
        for bundle in _mac_app_bundles():
            if exists(bundle):
                return {'installed': True, 'launcher': 'app', 'command': ['open', '-a', str(bundle)]}
    return {'installed': False, 'launcher': None, 'command': []}


def kiro_ide_status(refresh: bool = False) -> dict:
    """Cached detection result plus the user-facing install hint."""
    global _cache
    if _cache is None or refresh:
        _cache = detect_kiro_ide()
        logger.info(f"[KIRO IDE] installed={_cache['installed']} launcher={_cache['launcher']}")
    status = {'installed': _cache['installed'], 'launcher': _cache['launcher']}
    if not _cache['installed']:
        status['message'] = NOT_INSTALLED_MESSAGE
        status['install_url'] = INSTALL_URL
    return status


BATCH_PATH_MESSAGE = (
    'This project folder\'s path contains a character (such as & % ^ ! or a '
    'parenthesis) that the Kiro command-line launcher cannot receive safely, and '
    'Kiro.exe was not found. Open the folder from Kiro IDE (File > Open Folder), '
    'or rename the folder and try again.'
)

# Characters cmd.exe acts on when it parses a batch file's command line:
# command separators and redirection, its escape character, variable
# expansion (%, and ! with delayed expansion), quotes, parentheses (blocks),
# and control characters, including line breaks.
_BATCH_UNSAFE_RE = re.compile(r'[%!^&|<>()"\x00-\x1f]')


class UnsupportedLaunchPath(ValueError):
    """The project path cannot be passed to the detected launcher safely."""


def _is_batch_file(program: str) -> bool:
    return program.lower().endswith(('.cmd', '.bat'))


def _app_exe_for_batch(launcher: str, exists) -> str | None:
    """``Kiro.exe`` for a ``<install>\\bin\\kiro.cmd`` launcher, or the default install's."""
    candidates = [ntpath.join(ntpath.dirname(ntpath.dirname(launcher)), 'Kiro.exe')]
    default = _windows_exe()
    if default is not None:
        candidates.append(str(default))
    for candidate in candidates:
        if exists(candidate):
            return candidate
    return None


def launch_command(project_path: str, exists=lambda p: Path(p).is_file()) -> list[str] | None:
    """argv to open ``project_path`` in Kiro IDE, or ``None`` when not installed.

    Raises ``UnsupportedLaunchPath`` when the launcher is a batch file, the
    path holds a character cmd.exe would interpret, and no ``Kiro.exe`` is
    found to take it instead. ``exists`` is for tests.
    """
    kiro_ide_status()  # populates _cache
    detected = _cache or {}
    if not detected.get('installed'):
        return None
    command = list(detected['command'])
    if command and _is_batch_file(command[0]) and _BATCH_UNSAFE_RE.search(project_path):
        exe = _app_exe_for_batch(command[0], exists)
        if exe is None:
            raise UnsupportedLaunchPath(BATCH_PATH_MESSAGE)
        command = [exe]
    return [*command, project_path]
