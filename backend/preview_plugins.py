# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Keep the app-owned Vite preview plugins in existing projects current.

Projects are created by copying ``template/frontend-template``, which ships
the ``ncfb-*.mjs`` dev-server plugins (inspector, a11y, runtime errors, source
tags), their ``.d.mts`` typings, and the ``ncfb-*.client.js`` browser-side
scripts the plugins read at load time. Fixes to those plugins would otherwise
reach only projects created afterwards, so every project start overwrites a
project's copy of a plugin file with the template's when the bytes differ.

Only files the project already has are touched: a project whose
``vite.config.ts`` never registered a plugin (imports, hand-rolled configs)
is left alone — with one exception. A ``.client.js`` file that the project is
missing is added whenever the project has the matching ``.mjs`` plugin:
projects created before the client scripts were split out of the plugins
would otherwise receive a refreshed ``.mjs`` that fails to read its missing
sibling and crashes the dev server.
"""

import logging
import shutil
from pathlib import Path

from config import FRONTEND_TEMPLATE_DIR
from validation import validate_unlinked_project_path

logger = logging.getLogger(__name__)

PLUGIN_PREFIX = 'ncfb-'
PLUGIN_SUFFIXES = ('.mjs', '.d.mts', '.client.js')
PLUGIN_GLOBS = tuple(f'{PLUGIN_PREFIX}*{suffix}' for suffix in PLUGIN_SUFFIXES)


def _wanted(src: Path, project_path: Path) -> bool:
    """Whether the project should have this template file at all.

    Existing files are always refreshed. A missing ``.client.js`` is created
    when the project has the ``.mjs`` plugin that reads it, so pre-split
    projects keep working after their plugin is refreshed.
    """
    dest = project_path / src.name
    if dest.is_file():
        return True
    if src.name.endswith('.client.js'):
        plugin = src.name[: -len('.client.js')] + '.mjs'
        return (project_path / plugin).is_file()
    return False


def plugin_files(template_dir: Path = FRONTEND_TEMPLATE_DIR) -> list[Path]:
    """The app-owned plugin files shipped at the template root."""
    files: list[Path] = []
    for pattern in PLUGIN_GLOBS:
        files.extend(p for p in template_dir.glob(pattern) if p.is_file())
    return sorted(files)


def sync_preview_plugins(project_path: Path, template_dir: Path = FRONTEND_TEMPLATE_DIR) -> list[str]:
    """Refresh the project's existing plugin files from the template.

    Returns the names of the files that were updated.
    """
    updated: list[str] = []
    for src in plugin_files(template_dir):
        dest = project_path / src.name
        # A link at the destination (planted by the agent or shipped in an
        # imported repo) would be written *through*: copy2 truncates whatever
        # it points at, and a dangling link creates the target. Skip links
        # and anything that does not resolve inside the project.
        if dest.is_symlink() or not validate_unlinked_project_path(dest, project_path):
            logger.warning('sync_preview_plugins: refusing linked destination %s', dest)
            continue
        if not _wanted(src, project_path):
            continue
        try:
            if dest.is_file() and dest.read_bytes() == src.read_bytes():
                continue
            shutil.copy2(src, dest)
            updated.append(src.name)
        except OSError as exc:
            logger.warning('sync_preview_plugins: could not update %s: %s', dest, exc)
    if updated:
        logger.info('[PLUGINS] Refreshed %s in %s', ', '.join(updated), project_path)
    return updated
