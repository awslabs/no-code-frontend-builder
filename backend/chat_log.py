# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A project's chat log: every message sent to Kiro and what it replied.

Versions only record runs that changed files, so they miss questions, Ask
answers and runs that changed nothing, and keep only the last lines of each
reply. The transcript needs the whole conversation, so the initial build,
each Build-mode chat message and each Ask question append one JSON line to
``ncfb/chat-log.jsonl``. ``ncfb/`` is app state: it is left out of versions,
change detection and ZIP exports, and it is gitignored.

Entry fields: ``time`` (local ISO time the message was sent, the same clock
as version ``created_at``), ``mode`` (``build``, ``edit`` or ``ask``),
``request`` (the user's own text, without the context the app prepends),
``reply`` (Kiro's text output, without ``[tool]`` progress lines),
``version`` (the version the run created, or None), ``files`` and ``errors``.

Logging never fails a run: a write error is logged and dropped.
"""

import json
from datetime import datetime
from pathlib import Path

from config import logger
from project_files import app_state_dir, ensure_app_state_dir
from validation import validate_unlinked_project_path

LOG_NAME = 'chat-log.jsonl'
MODES = ('build', 'edit', 'ask')

# Bounds per entry, so one runaway reply cannot bloat the file.
MAX_REQUEST_CHARS = 20_000
MAX_REPLY_CHARS = 100_000
MAX_ERRORS = 10
MAX_FILES = 500


def log_path(project_path: Path) -> Path:
    return app_state_dir(project_path) / LOG_NAME


def now_iso() -> str:
    """The timestamp format version metadata uses, so entries sort with versions."""
    return datetime.now().isoformat()


def is_tool_line(text: str) -> bool:
    """kiro-cli prints tool progress as ``[tool] ...`` lines; they are not reply text."""
    return text.lstrip().startswith('[tool]')


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + '\n\n[... truncated]'


def append_entry(project_path: Path, *, mode: str, request: str, reply: str = '',
                 time: str | None = None, version: int | None = None,
                 files: list[str] | None = None, errors: list[str] | None = None) -> None:
    """Append one exchange to the project's chat log. Never raises."""
    if mode not in MODES:
        raise ValueError(f'unknown chat log mode: {mode}')
    entry = {
        'time': time or now_iso(),
        'mode': mode,
        'request': _clip((request or '').strip(), MAX_REQUEST_CHARS),
        'reply': _clip((reply or '').strip(), MAX_REPLY_CHARS),
        'version': version if isinstance(version, int) else None,
        'files': [str(f) for f in (files or [])][:MAX_FILES],
        'errors': [str(e) for e in (errors or []) if e][:MAX_ERRORS],
    }
    path = log_path(project_path)
    # Never append through a link planted in the project (see validation).
    if path.is_symlink() or not validate_unlinked_project_path(path, project_path):
        logger.warning('[CHATLOG] refusing to write through a linked path %s', path)
        return
    try:
        ensure_app_state_dir(project_path)
        with path.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except OSError as exc:
        logger.warning('[CHATLOG] could not record the message: %s', exc)


def read_entries(project_path: Path) -> list[dict]:
    """The log's entries in file order. Malformed lines are skipped.

    The file lives in the project, so it may have been edited by hand or by
    an agent: every field is re-checked and coerced on read.
    """
    path = log_path(project_path)
    if not path.is_file() or not validate_unlinked_project_path(path, project_path):
        return []
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError as exc:
        logger.warning('[CHATLOG] could not read the chat log: %s', exc)
        return []
    entries: list[dict] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if not isinstance(raw, dict) or raw.get('mode') not in MODES or not isinstance(raw.get('time'), str):
            continue
        version = raw.get('version')
        entries.append({
            'time': raw['time'],
            'mode': raw['mode'],
            'request': str(raw.get('request') or ''),
            'reply': str(raw.get('reply') or ''),
            'version': version if isinstance(version, int) and not isinstance(version, bool) else None,
            'files': [str(f) for f in raw.get('files') or [] if isinstance(f, str)],
            'errors': [str(e) for e in raw.get('errors') or [] if isinstance(e, str)],
        })
    return entries
