# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kiro IDE detection and launch.

Detection runs once (lazily, cached) and only looks at fixed, well-known
locations: the ``kiro`` launcher on PATH and the standard install directory
per platform. Nothing here takes user input; the only variable part of the
launch command is the project path, which the caller has already validated.
"""
import os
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


def launch_command(project_path: str) -> list[str] | None:
    """argv to open ``project_path`` in Kiro IDE, or ``None`` when not installed."""
    kiro_ide_status()  # populates _cache
    detected = _cache or {}
    if not detected.get('installed'):
        return None
    return [*detected['command'], project_path]
