# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared configuration: directory constants, validation patterns, logging setup."""

import os
import re
import sys
import logging
import logging.handlers
from pathlib import Path


# =============================================================================
# FILE LOGGING FOR DEBUGGING
# =============================================================================
LOG_FILE = Path.home() / 'no-code-frontend-builder-build.log'
# Bounded and owner-only: the log carries PATH, project paths and subprocess
# output, and used to grow without limit with umask permissions. 5 MB x 3
# backups caps it at ~20 MB.
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 3


class _PrivateRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler whose current and rotated files are mode 0600."""

    def _open(self):
        stream = super()._open()
        try:
            os.chmod(self.baseFilename, 0o600)
        except OSError:
            pass  # e.g. a filesystem without POSIX modes; logging must not fail
        return stream


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        _PrivateRotatingFileHandler(LOG_FILE, mode='a', maxBytes=LOG_MAX_BYTES,
                                    backupCount=LOG_BACKUP_COUNT, encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger('no_code_frontend_builder')
logger.info(f"=== No-Code Frontend Builder Backend Started === Platform: {sys.platform}, Log: {LOG_FILE}")


# =============================================================================
# DIRECTORY CONSTANTS
# =============================================================================

# Directories - support override via environment variables for Electron
BASE_DIR = Path(os.environ.get('NO_CODE_FRONTEND_BUILDER_BASE_DIR', Path(__file__).parent.parent))
PROMPT_DIR = BASE_DIR / 'prompt'
FRONTEND_TEMPLATE_DIR = BASE_DIR / 'template' / 'frontend-template'
STARTERS_DIR = BASE_DIR / 'starters'


def _read_app_version() -> str:
    """The running app version for project metadata (``ncfb_version``).

    Desktop passes ``NCFB_APP_VERSION`` (``app.getVersion()``) for packaged
    runs, where it is authoritative. A source run has no Electron, so fall back
    to ``desktop/package.json`` beside the repo, then to a constant kept in
    sync with it.
    """
    env_version = os.environ.get('NCFB_APP_VERSION')
    if env_version:
        return env_version
    for candidate in (BASE_DIR / 'desktop' / 'package.json',
                      BASE_DIR.parent / 'desktop' / 'package.json'):
        try:
            import json
            value = json.loads(candidate.read_text(encoding='utf-8')).get('version')
            if isinstance(value, str) and value:
                return value
        except (OSError, ValueError):
            continue
    return '4.0.3'


APP_VERSION = _read_app_version()

# Projects directory can be separate (e.g., in user's Documents folder)
PROJECTS_DIR = Path(os.environ.get('NO_CODE_FRONTEND_BUILDER_PROJECTS_DIR', BASE_DIR / 'projects'))

# Ensure projects directory exists
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

# App-level data that is not a project (settings, design systems). Defaults to
# the parent of the projects directory so packaged runs keep everything under
# the user's documents folder; source development uses the repository root.
DATA_DIR = Path(os.environ.get('NO_CODE_FRONTEND_BUILDER_DATA_DIR', PROJECTS_DIR.parent))

# Electron supplies this per-launch secret for packaged runs. Source-development
# workflows (README "Develop Locally": `python app.py` + Vite on :5173) have no
# Electron to mint one, so they must opt in to running without a credential by
# setting NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED=1. Without either the
# token or the opt-in, every /api/* request is rejected with 401 (fail closed).
API_TOKEN = os.environ.get('NO_CODE_FRONTEND_BUILDER_API_TOKEN', '')
# Read once, then drop it from this process's environment. The backend spawns
# kiro-cli (trust-all by default), npm installs and project dev servers that
# execute agent-authored or imported code (vite.config.ts, plugins, lifecycle
# scripts). None of them needs the token, and any of them could otherwise read
# it from its inherited environment or bake it into the preview bundle.
# Removing it here covers every spawn, including those that inherit implicitly.
os.environ.pop('NO_CODE_FRONTEND_BUILDER_API_TOKEN', None)
API_ALLOW_UNAUTHENTICATED = (
    os.environ.get('NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED', '') == '1'
)
API_AUTH_HEADER_NAME = 'X-No-Code-Frontend-Builder-Token'
# The packaged renderer is loaded with BrowserWindow.loadFile, so it is a
# file:// document and Chromium sends `Origin: null` on its fetches to the
# loopback backend. 'null' and 'file://' therefore stay on this list; the
# control that keeps an arbitrary opaque-origin page out is the per-launch
# token check above, not the CORS allowlist.
API_ALLOWED_ORIGINS = (
    'null',
    'file://',
    'http://localhost:5173',
    'http://127.0.0.1:5173',
)
# The loopback port the backend listens on (desktop/backend-process.js uses
# the same value).
API_PORT = 5050
# Without a token (the source-development opt-in above) nothing else proves a
# request came from the developer's own Vite renderer, so that mode accepts
# only these Host values, which defeats DNS rebinding, and only these Origins
# when an Origin is sent, which keeps out file:// and other opaque-origin
# pages as well as ordinary websites. The packaged, token-protected app is
# unaffected.
API_DEV_ALLOWED_HOSTS = (f'127.0.0.1:{API_PORT}', f'localhost:{API_PORT}')
API_DEV_ALLOWED_ORIGINS = ('http://localhost:5173', 'http://127.0.0.1:5173')

if not API_TOKEN:
    if API_ALLOW_UNAUTHENTICATED:
        logger.warning(
            'NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED=1: the local API '
            'is serving every route WITHOUT authentication. This is intended '
            'only for source development against a trusted local renderer.'
        )
    else:
        logger.warning(
            'NO_CODE_FRONTEND_BUILDER_API_TOKEN is not set; all /api/* '
            'requests will be rejected with 401. For source development set '
            'NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED=1.'
        )


# =============================================================================
# INPUT VALIDATION PATTERNS
# =============================================================================

# Project name validation regex: allows letters, numbers, spaces, hyphens, underscores, 1-64 chars
# Must start with a letter, spaces allowed for display names
PROJECT_NAME_PATTERN = re.compile(r'^[a-zA-Z][a-zA-Z0-9 _-]{0,63}$')

# Reserved names that cannot be used as project names
RESERVED_NAMES = {'con', 'prn', 'aux', 'nul', 'com1', 'com2', 'com3', 'com4',
                  'lpt1', 'lpt2', 'lpt3', 'lpt4', 'node_modules', '.git',
                  'template', 'templates', 'skill-pack', 'prompt', 'starters', 'backend', 'web-app'}
