# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Deterministic edits to literal text in a project's JSX source.

The dev-server plugin ``ncfb-source-tags.mjs`` stamps every JSX element with
``data-ncfb-loc="rel/path.tsx:line:col"`` and marks elements whose visible text
is a plain string literal with ``data-ncfb-text="children|placeholder"``.
This module turns an inline edit of such text into a byte-exact source change
without a model run.

Safety properties:

* the target file must be a source file inside the project, not excluded by
  ``project_files``, and at most ``MAX_BYTES``;
* the literal at the tagged location must still equal the text the user saw
  (``409`` otherwise — the file changed under them);
* the replacement may not contain JSX metacharacters, so a literal can never
  be turned into an expression or a new element.
"""

import html
import re
from pathlib import Path

from config import logger
from errors import Conflict, InvalidRequest, NotFound, PayloadTooLarge, Unavailable
from project_files import authorized_project_root, is_excluded
import snapshot_service
from trusted_source_parser import InvalidSource, ParserUnavailable, parse_source
from validation import validate_unlinked_project_path

MAX_BYTES = 1024 * 1024
MAX_TEXT_LEN = 20_000
SOURCE_SUFFIXES = ('.tsx', '.jsx', '.ts', '.js')
_LOC_RE = re.compile(r'^(?P<file>[^:\x00]+):(?P<line>\d+):(?P<col>\d+)$')
_FORBIDDEN_CHILDREN = set('{}<>')
_WS_RE = re.compile(r'\s+')


def _resolve_project_path(project_id, app_state) -> Path | None:
    """The project's authorized root, or None (see ``authorized_project_root``)."""
    project = app_state.get_project(project_id)
    return authorized_project_root(project_id, project)


def resolve_source_file(project_path: Path, rel: str) -> Path | None:
    """Absolute path for a project-relative source file, or None if unsafe."""
    if not rel or not isinstance(rel, str) or '\x00' in rel:
        return None
    rel = rel.replace('\\', '/').lstrip('/')
    if not rel.endswith(SOURCE_SUFFIXES):
        return None
    rel_path = Path(rel)
    if any(part in ('', '.', '..') for part in rel_path.parts) or is_excluded(rel_path):
        return None
    candidate = project_path / rel_path
    if not validate_unlinked_project_path(candidate, project_path):
        return None
    return candidate


def parse_loc(loc: str) -> tuple[str, int, int] | None:
    m = _LOC_RE.fullmatch(loc or '')
    if not m:
        return None
    try:
        line, col = int(m.group('line')), int(m.group('col'))
    except ValueError:
        return None
    return (m.group('file'), line, col) if line >= 1 else None


# ---------------------------------------------------------------------------
# Excerpt
# ---------------------------------------------------------------------------

def get_source_context(project_id, file: str, line: int, app_state, radius: int = 1):
    """Return ``{file, line, excerpt: [{line, text}]}`` around a source line."""
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    with snapshot_service.project_version_lock(project_path):
        return _get_source_context_locked(project_path, file, line, radius)


def _get_source_context_locked(project_path: Path, file: str, line: int, radius: int):
    if not project_path.exists():
        return None
    target = resolve_source_file(project_path, file)
    if target is None:
        raise InvalidRequest('Invalid source path')
    if not target.is_file():
        raise NotFound('File not found')
    if target.stat().st_size > MAX_BYTES:
        raise PayloadTooLarge('File too large')
    lines = target.read_text(encoding='utf-8', errors='replace').splitlines()
    if line < 1 or line > len(lines):
        raise InvalidRequest('Line out of range')
    lo = max(1, line - radius)
    hi = min(len(lines), line + radius)
    excerpt = [{'line': n, 'text': lines[n - 1][:400]} for n in range(lo, hi + 1)]
    return {'file': file, 'line': line, 'excerpt': excerpt}


# ---------------------------------------------------------------------------
# Literal replacement
# ---------------------------------------------------------------------------

def _norm(s: str) -> str:
    return _WS_RE.sub(' ', s).strip()


def _preserve_whitespace(current: str, new: str) -> str:
    lead = current[:len(current) - len(current.lstrip())]
    trail = current[len(current.rstrip()):]
    return lead + new + trail


# ---------------------------------------------------------------------------
# Edit
# ---------------------------------------------------------------------------

def edit_source_text(project_id, body: dict, app_state):
    """Apply an inline text edit. Body: ``{loc, kind, old, new}``.

    Returns ``{status, file, version}``; failures raise ``ApiError`` subclasses.
    """
    if not isinstance(body, dict):
        raise InvalidRequest('Invalid body')
    parsed = parse_loc(str(body.get('loc', '')))
    kind = body.get('kind')
    old = body.get('old')
    new = body.get('new')
    if parsed is None or kind not in ('children', 'placeholder'):
        raise InvalidRequest('Invalid location or kind')
    if not isinstance(old, str) or not isinstance(new, str):
        raise InvalidRequest('old and new must be strings')
    new = new.replace('\r', '').strip()
    if not new or len(new) > MAX_TEXT_LEN:
        raise InvalidRequest(f'Text must be 1–{MAX_TEXT_LEN} characters')
    if kind == 'children' and (set(new) & _FORBIDDEN_CHILDREN):
        raise InvalidRequest('Text may not contain { } < >')
    if kind == 'placeholder' and ('\n' in new or '{' in new or '}' in new):
        raise InvalidRequest('Placeholder may not contain braces or line breaks')

    file, line, col = parsed
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    with snapshot_service.project_version_lock(project_path):
        return _edit_source_text_locked(project_path, file, line, col, kind, old, new)


def _edit_source_text_locked(project_path: Path, file: str, line: int, col: int,
                             kind: str, old: str, new: str):
    if not project_path.exists():
        return None
    target = resolve_source_file(project_path, file)
    if target is None:
        raise InvalidRequest('Invalid source path')
    if not target.is_file():
        raise NotFound('File not found')
    if target.stat().st_size > MAX_BYTES:
        raise PayloadTooLarge('File too large')

    with target.open('rb') as source:
        original = source.read(MAX_BYTES + 1)
    if len(original) > MAX_BYTES:
        raise PayloadTooLarge('File too large')
    try:
        literal = parse_source(original.decode('utf-8'), 'literal', line=line,
                               column=col, kind=kind).get('literal')
    except (UnicodeError, InvalidSource) as exc:
        raise Conflict('Source could not be parsed; refresh and try again') from exc
    except ParserUnavailable as exc:
        raise Unavailable('Trusted source parser is unavailable') from exc
    if literal is None:
        raise Conflict('No editable literal at that location')
    start, end, value = literal.get('start'), literal.get('end'), literal.get('value')
    if (type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(original) or not isinstance(value, str)):
        raise Unavailable('Invalid source parser result')
    if _norm(value) != _norm(old):
        raise Conflict('Text changed since you clicked; try again')

    current = original[start:end].decode('utf-8')
    escaped = html.escape(new, quote=False)
    if kind == 'children':
        replacement = _preserve_whitespace(current, escaped)
    else:
        quote = current[0]
        if quote not in ('"', "'") or current[-1] != quote:
            raise Conflict('Invalid placeholder literal')
        if quote in new:
            quote = "'" if quote == '"' else '"'
            if quote in new:
                raise Conflict('Placeholder may not contain both quote styles')
        replacement = quote + _preserve_whitespace(current[1:-1], escaped) + quote

    updated = original[:start] + replacement.encode('utf-8') + original[end:]
    if len(updated) > MAX_BYTES:
        raise PayloadTooLarge('Edited source file would exceed the size limit')
    if updated == original:
        return {'status': 'unchanged', 'file': file}

    # The version lock serializes app writes. Detect external editor changes made
    # while the parser ran as well, and recheck descendant links before writing.
    if not validate_unlinked_project_path(target, project_path):
        raise InvalidRequest('Invalid source path')
    if target.read_bytes() != original:
        raise Conflict('Text changed since you clicked; try again')
    target.write_bytes(updated)
    logger.info(f'[SOURCE-EDIT] {project_path.name}: {file}:{line} ({kind})')
    try:
        version = snapshot_service.create_or_coalesce_text_edit_version(project_path, file)
    except OSError:
        # Restore only this request's bytes, not a newer external edit. Open
        # without creation/truncation so a concurrent deletion stays deleted.
        try:
            if resolve_source_file(project_path, file) is not None and target.is_file():
                with target.open('r+b') as source:
                    if (source.read(len(updated) + 1) == updated
                            and resolve_source_file(project_path, file) is not None):
                        source.seek(0)
                        source.write(original)
                        source.truncate()
        except OSError:
            logger.warning('Could not roll back failed source edit', exc_info=True)
        raise
    return {'status': 'ok', 'file': file, 'version': version}
