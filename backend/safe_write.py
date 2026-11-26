# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Write a file inside a directory tree without following links.

A project folder may come from an imported repository or be changed by the
agent, so any entry below its root can be a planted symlink or junction. A
check of the final name followed by a write to a different, predictable
temporary sibling (``project.json.tmp``) does not help: the link sits on the
temporary name and the write lands on whatever host file it points at.

``write_text_atomic`` therefore verifies the destination directory first,
creates a fresh temporary file exclusively in it (``tempfile.mkstemp``: a
random name opened with ``O_CREAT | O_EXCL``, which never opens an existing
entry or follows a link), writes and flushes through that descriptor, and
renames it over the destination with ``os.replace``. A failure removes only
the temporary file this call created.

``root`` is the trusted top of the tree (a project root, or the app data
directory). It may itself be a link, as a linked import is; only the entries
below it must be real directories.
"""

import errno
import os
import stat
import tempfile
from pathlib import Path

from validation import validate_unlinked_project_path


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def _require_unlinked_dir(directory: Path, root: Path) -> None:
    if not validate_unlinked_project_path(directory, root):
        raise OSError(errno.ELOOP, 'Refusing a linked or outside directory', str(directory))
    if not directory.is_dir():
        code = errno.ENOTDIR if directory.exists() else errno.ENOENT
        raise OSError(code, 'Directory is missing or not a directory', str(directory))


def _require_replaceable(path: Path) -> None:
    """The destination is missing or a regular file, never a link."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or _is_link(path):
        raise OSError(errno.ELOOP, 'Refusing to replace a link', str(path))
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, 'Refusing to replace a non-regular file', str(path))


def ensure_unlinked_dir(directory: Path, root: Path) -> Path:
    """Create ``directory`` below ``root`` one level at a time, refusing links.

    ``root`` must exist; it is never created here. Each level is checked
    before it is created and again after, so a link at any level raises
    ``OSError`` before anything is created through it.
    """
    try:
        relative = directory.relative_to(root)
    except ValueError as exc:
        raise OSError(errno.EINVAL, 'Directory is outside its root', str(directory)) from exc
    if '..' in relative.parts:
        raise OSError(errno.EINVAL, 'Directory is outside its root', str(directory))
    if not root.is_dir():
        raise OSError(errno.ENOENT, 'Root directory does not exist', str(root))
    current = root
    for part in relative.parts:
        current = current / part
        if _is_link(current):
            raise OSError(errno.ELOOP, 'Refusing a linked directory', str(current))
        try:
            current.mkdir()
        except FileExistsError:
            pass
        if _is_link(current) or not current.is_dir():
            raise OSError(errno.ELOOP, 'Refusing a linked or non-directory path', str(current))
    _require_unlinked_dir(directory, root)
    return directory


def write_text_atomic(path: Path, text: str, *, root: Path) -> None:
    """Atomically replace ``path`` with ``text`` (UTF-8).

    ``path.parent`` must already exist and be ``root`` or an unlinked
    directory below it (see ``ensure_unlinked_dir``). Raises ``OSError`` when
    the directory is linked or outside ``root``, when ``path`` is a link or not
    a regular file, or when the write fails; ``path`` is then unchanged.
    """
    directory = path.parent
    _require_unlinked_dir(directory, root)
    _require_replaceable(path)
    fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f'.{path.name}.', suffix='.tmp')
    replaced = False
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        # Re-check just before the rename: the tree may have changed while
        # the file was written.
        _require_unlinked_dir(directory, root)
        _require_replaceable(path)
        os.replace(tmp_name, path)
        replaced = True
    finally:
        if not replaced:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
