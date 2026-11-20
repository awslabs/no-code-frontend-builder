# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Compare a version's files against the current project source."""

import difflib
from pathlib import Path

from errors import InvalidRequest, NotFound
from project_files import iter_project_files, resolve_project_path
from snapshot_service import _is_valid_snapshot_timestamp, _read_metadata, _require_safe_path
from validation import validate_unlinked_project_path

_BINARY_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.ico', '.woff', '.woff2', '.ttf', '.eot', '.svg'}

# Machine-generated files whose diffs are noise; reported as changed but not expanded.
_COLLAPSED_FILES = {'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml', 'bun.lockb'}


def _read_text_safe(path: Path) -> list[str] | None:
    """Read a file as text lines, returning None for binary/unreadable files."""
    if path.suffix.lower() in _BINARY_EXTENSIONS:
        return None
    try:
        return path.read_text(encoding='utf-8', errors='replace').splitlines(keepends=True)
    except OSError:
        return None


def _collect_files(root: Path, *, strict: bool) -> dict[str, Path]:
    """Collect all included files under *root* as relative-path → absolute-path.

    ``strict`` (snapshot side) raises on any link, exactly as restore_version
    does; the live project side is walked non-strictly so an edit to a linked
    import still diffs, but a symlinked *file* is skipped rather than read
    through — its target may be outside the project.
    """
    files: dict[str, Path] = {}
    for abs_path, rel in iter_project_files(root, strict=strict):
        if not strict and not validate_unlinked_project_path(abs_path, root):
            continue
        files[rel.as_posix()] = abs_path
    return files


def get_snapshot_diff(project_id: str, timestamp: str, app_state, *, expand_collapsed: bool = False) -> dict | None:
    """Return a unified diff per changed file between a version and the current source.

    Lock files are reported but not expanded unless ``expand_collapsed`` is set.
    Raises ``InvalidRequest`` for a malformed timestamp and ``NotFound`` for a
    version that does not exist; returns ``None`` for a missing project.
    """
    if not _is_valid_snapshot_timestamp(timestamp):
        raise InvalidRequest('Invalid snapshot timestamp')

    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)

    if not project_path.exists():
        return None  # caller handles 404

    snapshot_dir = project_path / '.history' / timestamp
    # A link planted at .history/<ts>/project (or metadata.json) would be
    # dereferenced and its target's bytes returned in the diff. Every sibling
    # version operation validates these two paths; do the same.
    _require_safe_path(snapshot_dir / 'metadata.json', project_path)
    _require_safe_path(snapshot_dir / 'project', project_path)
    meta = _read_metadata(snapshot_dir)
    version_root = snapshot_dir / 'project'
    if meta is None or not version_root.exists():
        raise NotFound('Version not found')

    old_files = _collect_files(version_root, strict=True)
    new_files = _collect_files(project_path, strict=False)

    all_keys = sorted(set(old_files) | set(new_files))
    diffs: list[dict] = []

    for rel in all_keys:
        old_path = old_files.get(rel)
        new_path = new_files.get(rel)
        collapsed = Path(rel).name in _COLLAPSED_FILES and not expand_collapsed

        if old_path and not new_path:
            diffs.append({'file': rel, 'status': 'deleted', 'collapsed': collapsed,
                          'diff': '' if collapsed else f'--- {rel}\n+++ /dev/null\n(file deleted)'})
            continue
        if new_path and not old_path:
            diffs.append({'file': rel, 'status': 'added', 'collapsed': collapsed,
                          'diff': '' if collapsed else f'--- /dev/null\n+++ {rel}\n(new file)'})
            continue

        if not (old_path and new_path):
            continue  # both single-sided cases returned above; keeps the type checker honest
        if collapsed:
            if old_path.read_bytes() != new_path.read_bytes():
                diffs.append({'file': rel, 'status': 'modified', 'collapsed': True, 'diff': ''})
            continue

        old_lines = _read_text_safe(old_path)
        new_lines = _read_text_safe(new_path)

        if old_lines is None or new_lines is None:
            if old_path.read_bytes() != new_path.read_bytes():
                diffs.append({'file': rel, 'status': 'modified', 'collapsed': False, 'diff': '(binary file changed)'})
            continue

        if old_lines == new_lines:
            continue

        unified = list(difflib.unified_diff(
            old_lines, new_lines,
            fromfile=f"v{meta['version']}/{rel}", tofile=f'current/{rel}', lineterm='',
        ))
        if unified:
            diffs.append({'file': rel, 'status': 'modified', 'collapsed': False, 'diff': '\n'.join(unified)})

    return {
        'timestamp': timestamp,
        'version': meta['version'],
        'file_count': len(diffs),
        'diffs': diffs,
    }
