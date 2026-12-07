# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Disposable source inputs for the pre-consent import analysis."""

import os
import re
import stat
import tempfile
from contextlib import contextmanager
from os import open as open_fd
from pathlib import Path

from project_files import should_exclude
from validation import validate_unlinked_project_path

_MANIFESTS = {
    'package.json', 'pyproject.toml', 'requirements.txt', 'jsconfig.json', 'angular.json',
    'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'bun.lock',
}
_SOURCE_SUFFIXES = {
    '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts',
    '.html', '.css', '.scss', '.vue', '.svelte', '.astro', '.py',
}
_MAX_FILE_BYTES = 1024 * 1024
_MAX_TOTAL_BYTES = 16 * _MAX_FILE_BYTES
_MAX_FILES = 2048
# Files that are not staged but whose names are listed for the analysis, so
# Kiro doesn't report an import of one (data/desks.json, an image) as
# missing. Names only: their contents never leave the folder. Only ordinary
# data and asset suffixes are listed, never a name that looks like a key or
# credential, and only names made of ordinary characters (no quotes, line
# breaks or markup). A name can still be a sentence, so the prompt presents
# the list as file names, and the analysis it informs is read-only and its
# run config passes the launch allowlists (validation.py) like any other.
_LISTED_SUFFIXES = frozenset({
    '.json', '.csv', '.tsv', '.txt', '.md', '.yaml', '.yml', '.xml',
    '.svg', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.avif', '.ico', '.bmp',
    '.woff', '.woff2', '.ttf', '.otf', '.mp3', '.mp4', '.webm', '.wav', '.pdf',
})
_UNLISTED_WORDS = ('credential', 'secret', 'token', 'password', 'passwd', 'private', 'key')
_LISTED_COMPONENT = re.compile(r'^[A-Za-z0-9][A-Za-z0-9 ._@+-]{0,119}$')
_MAX_LISTED = 200
_UNSTAGED_LIST = 'unstaged-files.txt'


def _analysis_input(path: Path) -> bool:
    name = path.name.lower()
    return not name.startswith('.') and (
        name in _MANIFESTS or path.suffix.lower() in _SOURCE_SUFFIXES
        or (name.startswith('tsconfig') and name.endswith('.json'))
    )


def _listable(relative: Path) -> bool:
    name = relative.name.casefold()
    return (relative.suffix.lower() in _LISTED_SUFFIXES
            and not any(word in name for word in _UNLISTED_WORDS)
            and all(_LISTED_COMPONENT.match(part) for part in relative.parts))


def unstaged_files(workspace: Path) -> list[str]:
    """Relative names of the data and asset files ``analysis_workspace``
    found but did not stage, for the analysis prompt."""
    listing = workspace.parent.parent / _UNSTAGED_LIST
    try:
        return [line for line in listing.read_text(encoding='utf-8').splitlines() if line]
    except FileNotFoundError:
        return []


def _source_tree(source: Path):
    # Anchor reads to the directory handle so a renamed directory cannot turn
    # the rest of that subtree into a link outside the selection.
    if hasattr(os, 'fwalk'):
        yield from os.fwalk(source, follow_symlinks=False)
    else:  # Windows has no fwalk; check the path and file identity at open.
        for directory, dirs, files in os.walk(source, followlinks=False):
            yield directory, dirs, files, None


def _read_input(path: Path, root: Path, directory_fd: int | None, limit: int) -> bytes | None:
    # Only copy bytes from an ordinary, unlinked source file. Recheck identity
    # on the open handle before reading; an editor may have replaced the path.
    entry = path if directory_fd is None else Path(path.name)
    info = os.stat(entry, dir_fd=directory_fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit or info.st_nlink != 1:
        return None
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(open_fd(entry, flags, dir_fd=directory_fd), 'rb') as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            return None
        if directory_fd is None and (
            not validate_unlinked_project_path(path, root) or not os.path.samestat(opened, path.lstat())
        ):
            return None
        data = stream.read(limit + 1)
        return data if len(data) <= limit else None


@contextmanager
def analysis_workspace(source: Path):
    """Stage independent copies of frontend source and manifests, never project tooling."""
    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root.is_relative_to(source):
        raise ValueError('Cannot analyze a project that contains the temporary directory.')
    with tempfile.TemporaryDirectory(prefix='ncfb-analysis-', dir=temp_root) as scratch:
        # The copy sits one folder down, so no project name (not even
        # "unstaged-files.txt") can collide with the listing beside it.
        workspace = Path(scratch) / 'copy' / source.name
        workspace.mkdir(parents=True)
        remaining = _MAX_TOTAL_BYTES
        count = 0
        unstaged: list[str] = []
        for dirpath, dirs, files, directory_fd in _source_tree(source):
            directory = Path(dirpath)
            dirs[:] = sorted(d for d in dirs if not d.startswith('.') and not should_exclude(Path(d))
                             and (directory_fd is not None or validate_unlinked_project_path(directory / d, source)))
            # Keep manifests ahead of application files when reaching the budget.
            for name in sorted(files, key=lambda n: (n.lower() not in _MANIFESTS, n)):
                src = directory / name
                if not _analysis_input(src):
                    relative = src.relative_to(source)
                    if len(unstaged) < _MAX_LISTED and _listable(relative):
                        unstaged.append(relative.as_posix())
                    continue
                try:
                    data = _read_input(src, source, directory_fd, min(remaining, _MAX_FILE_BYTES))
                except (FileNotFoundError, PermissionError):
                    continue
                if data is None:
                    continue
                dest = workspace / src.relative_to(source)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                remaining -= len(data)
                count += 1
                if remaining == 0 or count == _MAX_FILES:
                    break
            if remaining == 0 or count == _MAX_FILES:
                break
        # Outside the copy: the listing is not project content.
        (Path(scratch) / _UNSTAGED_LIST).write_text(''.join(f'{name}\n' for name in unstaged),
                                                     encoding='utf-8')
        yield workspace
