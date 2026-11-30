# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""App-owned project records, kept outside every project folder.

One small JSON file per project id under ``DATA_DIR/project-catalog`` holds
what the app must not take from the project itself:

- ``tool_trust`` and ``agent``: the Kiro tool-trust preset and the selected
  agent. A project's ``ncfb/project.json`` travels with the folder, so a
  copied or linked import brings whatever its author wrote there. That file
  is data; these two values come only from here (``settings_service``
  applies them and validates them), and a project without a record gets the
  restricted defaults.
- ``run_config``: the validated run config of an imported project, so a
  reopened Create React App or Next.js import keeps its own start command.
  Storing it here also means a linked import's source folder is never
  written to for it.
- ``instance_id``: fresh for every new project (build, import, duplicate)
  and kept by a rename. A first build captures it when it reserves the
  folder and checks it before each later write, so a build whose project was
  deleted and replaced under the same id never writes into the replacement.
- ``dir_identity``: ``[st_dev, st_ino]`` of the project directory (for a
  linked import, of the folder the link points at), recorded when a build
  reserves the folder and when a project settings save chooses the trust
  (sets ``tool_trust`` or ``agent``): then it is the identity of the
  directory whose settings the user was shown, checked again around the
  write. A save of any other setting leaves the record alone. The record's
  ``tool_trust`` and ``agent`` apply only
  while the directory at the project's path still has that identity, so a
  folder put at the same path outside the app (or a link changed to point
  elsewhere) does not inherit them. A rename keeps the identity (same
  directory, same inode). A record without one grants nothing beyond the
  defaults.
- ``link``: the evidence that the project is a linked import, written by
  the import once its link is in place and never by a settings save:
  ``{'type': 'linked_import', 'target': <canonical folder the user
  selected>, 'identity': <its [st_dev, st_ino]>}``. A link at the project's
  slot in the projects folder is followed only while it still resolves to
  exactly that folder and the folder still has that identity
  (``project_files.authorized_project_root``). An identity alone is not
  enough (inode numbers are reused), and a link without this evidence is
  never followed. ``dir_identity`` is the trust grant's identity; changing
  it never changes the adoption.

Records are written with ``safe_write.write_text_atomic``: a fresh temporary
file in the verified catalog directory, then ``os.replace``. Unreadable or
malformed records read as absent.
"""

import errno
import json
import os
import re
import stat
import threading
import uuid
from pathlib import Path

from config import DATA_DIR, logger
from safe_write import write_text_atomic
from validation import validate_project_id

CATALOG_DIR = DATA_DIR / 'project-catalog'
FIELDS = ('instance_id', 'tool_trust', 'agent', 'run_config', 'dir_identity', 'link')
LINKED_IMPORT = 'linked_import'
_INSTANCE_ID_RE = re.compile(r'^[0-9a-f]{32}$')
# Serializes read-modify-write of records within this process.
_LOCK = threading.RLock()


def _record_path(project_id) -> Path | None:
    """``CATALOG_DIR/<id>.json``, or None for an id that is not a plain name."""
    if not isinstance(project_id, str) or not validate_project_id(project_id):
        return None
    path = CATALOG_DIR / f'{project_id}.json'
    return path if path.parent == CATALOG_DIR else None


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def directory_identity(path) -> list[int] | None:
    """``[st_dev, st_ino]`` of the directory at ``path``, following a link.

    None when nothing is there, it is not a directory, or the file system
    reports no inode number (``st_ino`` 0), so the identity is unknown.
    """
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISDIR(st.st_mode) or not st.st_ino:
        return None
    return [st.st_dev, st.st_ino]


def _coerce_identity(value) -> list[int] | None:
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value)
            and value[1]):
        return [value[0], value[1]]
    return None


def same_directory(recorded, path) -> bool:
    """True when the directory at ``path`` is the one ``recorded`` was taken
    from. An unknown identity on either side never matches."""
    recorded = _coerce_identity(recorded)
    return recorded is not None and directory_identity(path) == recorded


def _coerce_link(value) -> dict | None:
    """Linked-import evidence in its one valid shape, or None."""
    if not isinstance(value, dict) or value.get('type') != LINKED_IMPORT:
        return None
    target = value.get('target')
    identity = _coerce_identity(value.get('identity'))
    if (not isinstance(target, str) or not target or '\0' in target
            or not os.path.isabs(target) or os.path.normpath(target) != target
            or identity is None):
        return None
    return {'type': LINKED_IMPORT, 'target': target, 'identity': identity}


def linked_import_evidence(target: str, identity) -> dict:
    """The ``link`` value for a linked import of the canonical folder
    ``target`` whose identity is ``identity``. Raises ``ValueError`` for
    anything that is not a canonical absolute path and a known identity."""
    evidence = _coerce_link({'type': LINKED_IMPORT, 'target': target, 'identity': identity})
    if evidence is None:
        raise ValueError('A linked import needs a canonical folder and its identity')
    return evidence


def _catalog_dir_is_linked() -> bool:
    return _is_link(CATALOG_DIR)


def _verified_dir() -> Path:
    """The catalog directory, created if missing. A linked directory is refused."""
    CATALOG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _catalog_dir_is_linked() or not CATALOG_DIR.is_dir():
        raise OSError(errno.ELOOP, 'Refusing a linked project catalog directory', str(CATALOG_DIR))
    return CATALOG_DIR


def _write_atomic(path: Path, record: dict) -> None:
    directory = _verified_dir()
    # The app never writes a link here. Remove one found at a record's name
    # (the link itself, never its target) so the new record replaces it.
    if _is_link(path):
        path.unlink()
    # Rooted at the data directory, so the helper also refuses a catalog
    # directory that became a link while the record was being written.
    write_text_atomic(path, json.dumps(record, indent=2) + '\n', root=directory.parent)


def _read(path: Path, *, strict_binding: bool = False) -> dict | None:
    try:
        if _catalog_dir_is_linked() or path.is_symlink() or not path.is_file():
            return None
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        logger.warning(f"[CATALOG] Ignoring unreadable record {path.name}: {e}")
        return None
    if not isinstance(data, dict):
        return None
    instance_id = data.get('instance_id')
    if not isinstance(instance_id, str) or not _INSTANCE_ID_RE.match(instance_id):
        logger.warning(f"[CATALOG] Ignoring record without a valid instance id: {path.name}")
        return None
    identity = _coerce_identity(data.get('dir_identity'))
    link = _coerce_link(data.get('link'))
    if strict_binding and ((data.get('dir_identity') is not None and identity is None)
                           or (data.get('link') is not None and link is None)):
        return None
    return {
        'instance_id': instance_id,
        'tool_trust': data['tool_trust'] if isinstance(data.get('tool_trust'), str) else '',
        'agent': data['agent'] if isinstance(data.get('agent'), str) else '',
        'run_config': data['run_config'] if isinstance(data.get('run_config'), dict) else None,
        'dir_identity': identity,
        'link': link,
    }


def get(project_id) -> dict | None:
    """The project's record (all of ``FIELDS``), or None if it has none."""
    path = _record_path(project_id)
    if path is None:
        return None
    with _LOCK:
        return _read(path)


def ordinary_directory_allowed(project_id: str, directory: Path) -> bool:
    """Only an absent record denotes a legacy folder; an unreadable record does not."""
    path = _record_path(project_id)
    if path is None:
        return False
    with _LOCK:
        if _catalog_dir_is_linked():
            return False
        try:
            path.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        record = _read(path, strict_binding=True)
        if record is None or record['link'] is not None:
            return False
        identity = record['dir_identity']
        return identity is None or same_directory(identity, directory)


def instance_id(project_id) -> str | None:
    record = get(project_id)
    return record['instance_id'] if record else None


def create(project_id: str, *, tool_trust: str, agent: str = '', run_config: dict | None = None,
           dir_identity: list[int] | None = None) -> dict:
    """Write a fresh record with a new instance id, replacing any old one.

    For a project the app has just created (build, import, duplicate): a
    record left behind by an earlier project of the same id is never reused.
    Raises ``OSError`` when the record cannot be written.
    """
    path = _record_path(project_id)
    if path is None:
        raise OSError(errno.EINVAL, 'Invalid project id for the catalog', str(project_id))
    record = {
        'instance_id': uuid.uuid4().hex,
        'tool_trust': tool_trust,
        'agent': agent,
        'run_config': run_config or None,
        'dir_identity': _coerce_identity(dir_identity),
        'link': None,
    }
    with _LOCK:
        _write_atomic(path, record)
    return record


def update(project_id: str, **changes) -> dict:
    """Merge ``changes`` (any of ``FIELDS`` except ``instance_id``) into the
    record, creating it with a fresh instance id if there is none."""
    unknown = set(changes) - set(FIELDS[1:])
    if unknown:
        raise ValueError(f'Unknown catalog fields: {sorted(unknown)}')
    path = _record_path(project_id)
    if path is None:
        raise OSError(errno.EINVAL, 'Invalid project id for the catalog', str(project_id))
    if 'dir_identity' in changes:
        changes['dir_identity'] = _coerce_identity(changes['dir_identity'])
    if 'link' in changes:
        changes['link'] = _coerce_link(changes['link'])
    with _LOCK:
        record = _read(path) or {'instance_id': uuid.uuid4().hex, 'tool_trust': '',
                                 'agent': '', 'run_config': None, 'dir_identity': None,
                                 'link': None}
        record.update(changes)
        _write_atomic(path, record)
        return record


def remove(project_id, *, instance_id: str | None = None) -> bool:
    """Delete the record. With ``instance_id``, only if it still carries it.

    Only the record's own entry is unlinked. A linked catalog directory is
    refused before anything in it is read or unlinked, with or without
    ``instance_id``: a record reached through it is not the app's. A missing
    catalog directory is left missing; there is simply nothing to remove.

    Returns True when a record was removed. Raises ``OSError`` if it could
    not be, including when the catalog directory is linked.
    """
    path = _record_path(project_id)
    if path is None:
        return False
    with _LOCK:
        # Checked directly, not through ``_verified_dir``: removing a record
        # must never create the catalog directory.
        if _catalog_dir_is_linked():
            raise OSError(errno.ELOOP, 'Refusing a linked project catalog directory', str(CATALOG_DIR))
        if instance_id is not None:
            current = _read(path)
            if current is None or current['instance_id'] != instance_id:
                return False
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True


class RecordExists(FileExistsError):
    """A rename destination already has a catalog entry (``move`` with
    ``keep_source``)."""


def _entry_exists(path: Path) -> bool:
    """Whether anything, a dangling link included, is at ``path``. Only a
    missing entry is absence; any other error is raised."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def move(old_id: str, new_id: str, *, keep_source: bool = False) -> dict | None:
    """Carry a record to a renamed project.

    The record moves unchanged, ``dir_identity`` and ``link`` included: a
    rename moves the same directory (or link), so its identity, and a link's
    target, still match. A linked catalog directory is refused with
    ``OSError`` before anything is read or changed.

    Without ``keep_source`` the record replaces anything at ``new_id`` and
    the one at ``old_id`` is removed; with no record at ``old_id``, a stale
    record at ``new_id`` is removed so the renamed project does not inherit
    it. Returns None.

    In both modes an unreadable source record is an error, not an absence.
    With ``keep_source`` (the first step of a project rename), an occupied
    destination raises ``RecordExists``. Return the staged record, or None
    for a legacy project, so rollback can remove just the staged instance.
    """
    old_path, new_path = _record_path(old_id), _record_path(new_id)
    if old_path is None or new_path is None:
        raise OSError(errno.EINVAL, 'Invalid project id for the catalog', f'{old_id} -> {new_id}')
    with _LOCK:
        if _catalog_dir_is_linked():
            raise OSError(errno.ELOOP, 'Refusing a linked project catalog directory', str(CATALOG_DIR))
        if keep_source and _entry_exists(new_path):
            raise RecordExists(errno.EEXIST, 'A catalog record already exists', new_path.name)
        if not _entry_exists(old_path):
            if not keep_source:
                new_path.unlink(missing_ok=True)
            return None
        record = _read(old_path, strict_binding=True)
        if record is None:
            raise OSError(errno.EINVAL, 'Refusing an unreadable or invalid catalog record', old_path.name)
        _write_atomic(new_path, record)
        if keep_source:
            return record
        old_path.unlink(missing_ok=True)
        return None


def restore_run_config(project: dict) -> None:
    """Put the persisted run config on a registered entry that has none.

    The config is attached as stored: ``process_manager.start_with_config``
    validates it again at the spawn site and refuses an invalid one.
    """
    if project.get('config'):
        return
    record = get(project.get('id'))
    if record and record['run_config']:
        project['config'] = record['run_config']
