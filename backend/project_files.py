# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared definition of "the project's source files".

Used by ZIP export, version snapshots, and the diff view so all three agree
on what belongs to a project and what is generated/local state.

Also home of :func:`resolve_project_path`, the one place that maps a project
id (plus its optional registered state entry) to the project's root
directory, of :func:`authorized_project_root`, the check every operation on
a project's content goes through, and of :func:`app_state_dir`, the one
place that names the ``ncfb/`` directory holding the app's own per-project
state.
"""

import errno
import hashlib
import os
import stat
from pathlib import Path

import project_catalog
from config import PROJECTS_DIR, logger
from errors import UserFacingError
from project_agent import is_generated_agent_file
from validation import validate_project_id, validate_unlinked_project_path


def resolve_project_path(project_id: str, app_state=None, project=None) -> Path:
    """Resolve a project's root directory.

    Prefers the registered entry's ``path`` (linked imports live outside
    ``PROJECTS_DIR``) and falls back to ``PROJECTS_DIR / project_id`` for
    unregistered ids. Pass the already-fetched ``project`` entry when the
    caller holds one, or ``app_state`` to look it up here.

    This only names the conventional location; it does not validate it.
    Nothing that reads or writes a project's content may use it for that:
    those operations take their root from :func:`authorized_project_root`.
    """
    if project is None and app_state is not None:
        project = app_state.get_project(project_id)
    if not project:
        return PROJECTS_DIR / project_id
    return Path(project.get('path', PROJECTS_DIR / project_id))


def authorized_project_root(project_id: str, project: dict | None = None, *,
                            projects_dir: Path | None = None) -> Path | None:
    """The root of an existing project that its content may be read from,
    written to or run in, or None.

    Every project-content operation takes its root from here (preview
    start, Kiro runs, history, exports, code and data views, edits,
    settings, rename and duplicate), and uses that root, not the entry's
    path or ``projects_dir / id``, for the rest of the operation. Unlike
    :func:`resolve_project_path` this validates what it returns, and the
    path never comes from the URL id itself:

    - The project's slot is the entry named ``project_id`` directly in
      ``projects_dir``. An ordinary directory there is the project (a
      build, a copy, a legacy folder). A symlink or junction there is
      followed only as the linked import the catalog records for this id
      (see :func:`_adopted_link_target`); the folder it was adopted for is
      returned, not the link.
    - A registered entry (``project``, from ``app_state``) supplies its own
      ``path``; nothing is enumerated. A path at the slot is checked as
      above. A path anywhere else is accepted only when it is the adopted
      folder of the linked import still at the slot, so a warm entry never
      outlives a link that was removed or repointed. With no slot at all
      and no linked import recorded, an explicitly registered ordinary
      directory must still match its original identity. Cold discovery
      stores the managed slot, not a remembered external path.
    - With no registered path, the id must name an actual entry directly
      under ``projects_dir``; the path used is the one the OS listing
      returns.

    Missing paths, non-directories, dangling links and unrecorded,
    repointed or substituted links give None. Nothing is created,
    registered or written. ``projects_dir`` defaults to this module's
    ``PROJECTS_DIR``, read at call time so a patched value applies.
    """
    managed_root = PROJECTS_DIR if projects_dir is None else projects_dir
    if not isinstance(project_id, str) or not validate_project_id(project_id):
        return None
    registered = (project or {}).get('path')
    if registered:
        return _registered_root(project_id, Path(registered), project, managed_root)

    entry = _managed_dir_entry(managed_root, project_id)
    if entry is None:
        return None
    return _slot_root(project_id, Path(entry.path), project)


def _slot_root(project_id: str, slot: Path, project: dict | None) -> Path | None:
    """The project root behind the project's own slot ``slot``."""
    if _is_link(slot):
        return _adopted_link_target(project_id, slot, project)
    return _ordinary_root(slot, project_id)


def _ordinary_root(path: Path, project_id: str) -> Path | None:
    """A known link cannot become an ordinary project by losing its link."""
    return path if _is_plain_dir(path) and project_catalog.ordinary_directory_allowed(project_id, path) else None


def _registered_root(project_id: str, registered: Path, project: dict | None,
                     managed_root: Path) -> Path | None:
    if _is_slot(project_id, registered, managed_root):
        return _slot_root(project_id, registered, project)
    if _is_link(registered):
        return None
    slot = managed_root / project_id
    if os.path.lexists(slot):
        # Bound to the slot: only the folder the link there was adopted for.
        root = _adopted_link_target(project_id, slot, project) if _is_link(slot) else None
        if root is None or not _same_path(_real_path(registered), str(root)):
            return None
        return root
    if (project or {}).get('is_symlink') or (project or {}).get('imported'):
        return None
    if not project_catalog.same_directory((project or {}).get('_registered_directory'), registered):
        return None
    return _ordinary_root(registered, project_id)


def registered_directory_witness(project_id: str, project: dict) -> list[int] | None:
    """Bind a directly registered, slotless directory. Import and cold discovery
    always use the managed slot and cannot mint this in-memory binding."""
    if not validate_project_id(project_id) or project.get('imported') or project.get('is_symlink'):
        return None
    registered = project.get('path')
    if not registered:
        return None
    path = Path(registered)
    if _is_slot(project_id, path, PROJECTS_DIR) or os.path.lexists(PROJECTS_DIR / project_id):
        return None
    if _is_plain_dir(path) and project_catalog.ordinary_directory_allowed(project_id, path):
        return project_catalog.directory_identity(path)
    return None


def _is_slot(project_id: str, path: Path, managed_root: Path) -> bool:
    if path.name != project_id:
        return False
    try:
        return os.path.samefile(path.parent, managed_root)
    except (OSError, ValueError):
        return False


def _is_plain_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode) and not _is_link(path)
    except (OSError, ValueError):
        return False


def _real_path(path) -> str | None:
    try:
        return os.path.realpath(path, strict=True)
    except (OSError, ValueError, RuntimeError):
        return None


def _same_path(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and os.path.normcase(a) == os.path.normcase(b)


def _adopted_link_target(project_id: str, slot: Path, project: dict | None) -> Path | None:
    """The folder a linked import at ``slot`` was adopted for, or None.

    Followed only with the catalog's linked-import evidence for this id
    (``project_catalog`` ``link``): the link must still resolve to exactly
    the canonical folder the user selected, and that folder must still have
    the identity it had when it was linked. Refused: a link without the
    evidence (an unrecorded link, a built or copied project's folder
    replaced by a link, a record from before the evidence existed), a link
    on an entry recording a copied import (``is_symlink: False``), a link
    that now resolves anywhere else, a dangling one, and an adopted path
    now holding another directory.
    """
    if (project or {}).get('is_symlink') is False:
        return None
    record = project_catalog.get(project_id)
    evidence = record['link'] if record else None
    if evidence is None:
        return None
    if not _same_path(_real_path(slot), evidence['target']):
        return None
    target = Path(evidence['target'])
    if (_is_link(target) or not project_catalog.same_directory(evidence['identity'], target)
            or not project_catalog.same_directory(evidence['identity'], slot)):
        return None
    return target


class LinkedImportRefused(UserFacingError, OSError):
    """A linked import that cannot adopt the selected folder.

    Its message was written for the user and names no path, so an import's
    error boundary shows it as it is; it is still an ``OSError`` with its
    errno (and the folder as ``filename``, for the log).
    """

    def __init__(self, err: int, message: str, filename: str | None = None):
        OSError.__init__(self, err, message, filename)
        self.message = message


LINK_CHANGED_MESSAGE = 'The selected folder changed while it was being linked.'


def adopt_linked_import(slot: Path, selected: Path, selected_identity) -> dict:
    """Linked-import evidence for the link just created at ``slot``.

    ``selected`` is the canonical folder the user chose and
    ``selected_identity`` its identity when it was chosen. The link must
    resolve to exactly that folder, which must still have that identity.
    Raises ``LinkedImportRefused`` (an ``OSError``) otherwise, so the import
    is undone rather than adopting a folder put there in the meantime.
    """
    actual = _real_path(slot)
    if (actual is None or not _same_path(actual, str(selected)) or _is_link(selected)
            or not project_catalog.same_directory(selected_identity, selected)
            or not project_catalog.same_directory(selected_identity, slot)):
        raise LinkedImportRefused(errno.ESTALE, LINK_CHANGED_MESSAGE, str(selected))
    return project_catalog.linked_import_evidence(actual, selected_identity)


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
