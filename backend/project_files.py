# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared definition of "the project's source files".

Used by ZIP export, version snapshots, and the diff view so all three agree
on what belongs to a project and what is generated/local state.

Also home of :func:`resolve_project_path`, the one place that maps a project
id (plus its optional registered state entry) to the project's root
directory, and of :func:`app_state_dir`, the one place that names the
``ncfb/`` directory holding the app's own per-project state.
"""

import errno
import hashlib
import os
import stat
from pathlib import Path

import project_catalog
from config import PROJECTS_DIR, logger
from project_agent import is_generated_agent_file
from validation import validate_unlinked_project_path


def resolve_project_path(project_id: str, app_state=None, project=None) -> Path:
    """Resolve a project's root directory.

    Prefers the registered entry's ``path`` (linked imports live outside
    ``PROJECTS_DIR``) and falls back to ``PROJECTS_DIR / project_id`` for
    unregistered ids. Pass the already-fetched ``project`` entry when the
    caller holds one, or ``app_state`` to look it up here.

    This only resolves the conventional location — it does not validate or
    contain the path. Call sites that derive paths from URL ids must keep
    their own containment checks (``validate_path_within_directory`` etc.),
    and lifecycle operations that intentionally address the canonical
    ``PROJECTS_DIR / id`` location (delete, rename, duplicate, dev-server
    start, new-project registration) do not use this helper.
    """
    if project is None and app_state is not None:
        project = app_state.get_project(project_id)
    if not project:
        return PROJECTS_DIR / project_id
    return Path(project.get('path', PROJECTS_DIR / project_id))


def authorized_project_root(project_id: str, project: dict | None = None, *,
                            projects_dir: Path | None = None) -> Path | None:
    """The root of an existing project that a program may be started in, or None.

    For the routes that hand a project folder to Kiro IDE or kiro-cli (open
    in Kiro, handoff, design critique). Unlike :func:`resolve_project_path`
    this validates what it returns, and the path never comes from the URL
    id itself:

    - A registered entry (``project``, from ``app_state``) supplies its own
      ``path``; nothing is enumerated. It must be a directory. A link at
      that path is accepted only as the cold-registered form of a linked
      import (see :func:`_authorized_link_root`).
    - With no registered path, the id must name an actual entry directly
      under ``projects_dir``; the path used is the one the OS listing
      returns. An ordinary directory there is a legacy project; a link
      there must be registered in the catalog.

    Missing paths, non-directories, dangling links and unregistered or
    substituted links give None. Nothing is created, registered or written.
    ``projects_dir`` defaults to this module's ``PROJECTS_DIR``, read at
    call time so a patched value applies.
    """
    managed_root = PROJECTS_DIR if projects_dir is None else projects_dir
    registered = (project or {}).get('path')
    if registered:
        root = Path(registered)
        if _is_link(root):
            return _authorized_link_root(project_id, root, project, managed_root)
        return root if root.is_dir() else None

    entry = _managed_dir_entry(managed_root, project_id)
    if entry is None:
        return None
    root = Path(entry.path)
    if _is_link(root):
        return _authorized_link_root(project_id, root, None, managed_root)
    return root if entry.is_dir(follow_symlinks=False) else None


def _managed_dir_entry(managed_root: Path, project_id: str):
    """The ``os.DirEntry`` directly under ``managed_root`` named exactly
    ``project_id``, or None. The id is compared, never joined to a path."""
    if not isinstance(project_id, str) or not project_id:
        return None
    try:
        with os.scandir(managed_root) as entries:
            for entry in entries:
                if entry.name == project_id:
                    return entry
    except OSError:
        return None
    return None


def _authorized_link_root(project_id: str, root: Path, project: dict | None,
                          managed_root: Path) -> Path | None:
    """Accept a linked project root only in the form the app creates.

    A linked import is a link at ``managed_root / <id>`` with a catalog
    record (the import writes the record before the link). A warm entry
    stores the link's resolved target, so the only registered entry whose
    path is a link is a cold one, registered at that same slot. Refused:
    a link anywhere else, one without a record, a dangling one, one on an
    entry that records it is not a linked import (``is_symlink: False``,
    a copied import), and one whose target is not the directory the
    record's ``dir_identity`` names (a build's folder, or a linked import's
    target once its trust was chosen, replaced by a link elsewhere).
    """
    if root.name != project_id or (project or {}).get('is_symlink') is False:
        return None
    try:
        if not os.path.samefile(root.parent, managed_root):
            return None
    except OSError:
        return None
    record = project_catalog.get(project_id)
    if record is None:
        return None
    if record['dir_identity'] is not None and not project_catalog.same_directory(
            record['dir_identity'], root):
        return None
    return root if root.is_dir() else None


# Directory/file names (or ``*.ext`` suffix patterns) that are never part of
# a project's source: dependencies, build output, VCS, app-internal state.
EXCLUDE_PATTERNS = frozenset({
    'node_modules', '.git', '__pycache__', '.venv', 'venv', '.env',
    '.DS_Store', '.history', 'screenshots', 'dist', 'build', '.next',
    '.nuxt', '.cache', '.parcel-cache', '.vite', '*.pyc', '*.pyo',
    '.kiro_prompt.txt', '.app_id', 'ncfb', 'exports',
})

# App state kept inside the project: settings, reference images, the last
# design critique. Deliberately not a dot-directory, so users find it when
# they open the project folder.
APP_STATE_DIR = 'ncfb'
# Written into ncfb/.gitignore (and .history/.gitignore) so a linked user
# repository never commits app state.
SELF_IGNORE = '*\n'


def app_state_dir(project_path: Path) -> Path:
    """``<project>/ncfb``. Naming the path creates nothing; see ensure_app_state_dir."""
    return project_path / APP_STATE_DIR


def ensure_app_state_dir(project_path: Path) -> Path:
    """``app_state_dir`` plus creation of the directory and its ``.gitignore``.

    For writers. Raises ``OSError`` when the path is linked or cannot be
    created, like the ``mkdir`` it replaces.
    """
    state = app_state_dir(project_path)
    if not validate_unlinked_project_path(state, project_path):
        raise OSError(errno.ELOOP, 'Linked app-state directory', str(state))
    state.mkdir(parents=True, exist_ok=True)
    gitignore = state / '.gitignore'
    if not gitignore.exists() and validate_unlinked_project_path(gitignore, project_path):
        try:
            gitignore.write_text(SELF_IGNORE, encoding='utf-8')
        except OSError as exc:
            logger.warning('[APP_STATE] Could not write %s: %s', gitignore, exc)
    return state

# should_exclude compares folded names, so the patterns are folded too
# (`.DS_Store` would otherwise never match).
_EXCLUDE_FOLDED = frozenset(p.casefold() for p in EXCLUDE_PATTERNS)

# Files copied into versions but ignored when deciding whether a project has
# changed: npm rewrites the lock file after a version is cut, and the app
# refreshes its own ``ncfb-*`` preview plugins on every project start.
FINGERPRINT_IGNORE = frozenset({'package-lock.json'})


def fingerprint_ignored(rel_path: Path) -> bool:
    if rel_path.name in FINGERPRINT_IGNORE:
        return True
    return len(rel_path.parts) == 1 and rel_path.name.startswith('ncfb-') and (
        rel_path.name.endswith('.mjs') or rel_path.name.endswith('.d.mts')
        or rel_path.name.endswith('.client.js'))


def _normalized_component(name: str) -> str:
    """Fold a path component the way a case-insensitive filesystem compares it."""
    return name.rstrip(' .').casefold() or name


def should_exclude(path: Path) -> bool:
    """True if this single path component is excluded.

    Matching is case-insensitive and ignores trailing spaces and dots: the
    shipping platforms (APFS/HFS+ by default, NTFS) open ``.ENV`` or
    ``.env `` as the real ``.env``, so an exact match would let a request
    spell its way past the list.
    """
    name = _normalized_component(path.name)
    if name in _EXCLUDE_FOLDED:
        return True
    # .env variants (.env.local, .env.production, ...) carry secrets exactly
    # like .env and must never reach exports, versions, diffs, or code view.
    if name.startswith('.env.'):
        return True
    for pattern in _EXCLUDE_FOLDED:
        if pattern.startswith('*') and name.endswith(pattern[1:]):
            return True
    return False


def is_app_internal_file(rel_path: Path) -> bool:
    """App-generated files inside otherwise user-owned directories.

    ``.kiro/`` belongs to the user (handoff steering files live there and
    must be exported), but the agent the app renders from project settings
    (``.kiro/agents/ncfb-*.json``) is app state like ``ncfb/``.
    """
    return is_generated_agent_file(rel_path)


def is_excluded(rel_path: Path) -> bool:
    """True if any component of a project-relative path is excluded."""
    return any(should_exclude(Path(p)) for p in rel_path.parts) or is_app_internal_file(rel_path)


def iter_project_dirs_and_files(root: Path, *, strict: bool = False):
    """Walk root top-down, pruning excluded directories.

    Yields ``(dirpath, dirnames, filenames)`` like ``os.walk`` but never
    descends into excluded directories (node_modules, .history, ...).
    """
    if not strict and not root.exists():
        return

    def onerror(error):
        if strict:
            raise error

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        dirnames[:] = [d for d in dirnames if not should_exclude(Path(d))]
        if strict:
            for name in dirnames:
                if not validate_unlinked_project_path(Path(dirpath) / name, root):
                    raise OSError(errno.ELOOP, 'Linked project directory cannot be snapshotted', name)
        yield Path(dirpath), dirnames, filenames


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def iter_project_files(root: Path, *, strict: bool = False):
    """Yield (absolute_path, relative_path) for every included file under root."""
    for dirpath, _dirnames, filenames in iter_project_dirs_and_files(root, strict=strict):
        for name in filenames:
            if should_exclude(Path(name)):
                continue
            abs_path = dirpath / name
            rel = abs_path.relative_to(root)
            if is_app_internal_file(rel):
                continue
            if strict:
                if not validate_unlinked_project_path(abs_path, root):
                    raise OSError(errno.ELOOP, 'Linked project file cannot be snapshotted', str(rel))
                if not stat.S_ISREG(abs_path.stat().st_mode):
                    raise OSError(errno.EINVAL, 'Unsupported project file', str(rel))
            elif _is_link(abs_path) or not abs_path.is_file():
                # Non-strict readers (export ZIP, code view, fingerprint) skip
                # links rather than follow them: should_exclude sees only the
                # link's own name, so `config.json -> .env` or a link to
                # ~/.aws/credentials would otherwise be read and exported.
                # os.walk already declines to descend into linked directories.
                continue
            yield abs_path, rel


def project_fingerprint(root: Path, *, strict: bool = False, ignore: frozenset[str] = frozenset()) -> str:
    """Cheap content fingerprint: sorted (path, size, mtime_ns) over included files.

    Excludes FINGERPRINT_IGNORE so post-version npm installs don't look like
    user edits. Deliberately not a content hash: this runs on every project
    open and must stay O(stat). ``ignore`` names further project-relative
    POSIX paths to leave out, for comparing two trees apart from those files;
    a fingerprint taken with it is never stored.
    """
    h = hashlib.sha256()
    entries = []
    for abs_path, rel in iter_project_files(root, strict=strict):
        if fingerprint_ignored(rel) or rel.as_posix() in ignore:
            continue
        try:
            st = abs_path.stat()
        except OSError:
            if strict:
                raise
            continue
        entries.append((rel.as_posix(), st.st_size, st.st_mtime_ns))
    for rel_str, size, mtime in sorted(entries):
        h.update(f'{rel_str}\0{size}\0{mtime}\n'.encode())
    return h.hexdigest()
