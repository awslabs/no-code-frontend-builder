# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Render a project's conversation and version history as a Markdown transcript.

The transcript is the intent history for a developer picking up the project:
every message sent to Kiro (the initial build brief, Build-mode messages and
Ask questions) with Kiro's reply, the version it created and the files it
changed, in the order they were sent. It comes from the chat log
(``ncfb/chat-log.jsonl``, see chat_log) and the version metadata, so it lives
with the project and needs no renderer state.

Versions that no chat message created (an import, a rewind, a data edit, an
external change, or a version from before the chat log existed) appear as
sections of their own at the time they were made.
"""

from datetime import datetime
from pathlib import Path

import chat_log
from config import logger
from snapshot_service import _iter_versions, fold_into_latest_version
from project_files import authorized_project_root
from validation import require_unlinked_project_path, validate_unlinked_project_path

TRANSCRIPT_FILENAME = 'TRANSCRIPT.md'

_KIND_LABEL = {
    'build': 'Initial build',
    'edit': 'Chat edit',
    'failed': 'Chat edit (finished with errors)',
    'rewind': 'Rewind',
    'data': 'Data edit',
    'external': 'External change',
}

_MODE_LABEL = {
    'build': 'Initial build',
    'edit': 'Build mode',
    'ask': 'Ask mode',
}

_TITLE_CHARS = 80


def _fmt_time(iso: str | None) -> str:
    if not iso:
        return ''
    try:
        return datetime.fromisoformat(iso).strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return iso


def _plural(n: int, word: str) -> str:
    return f'{n} {word}{"" if n == 1 else "s"}'


def _quote(text: str) -> list[str]:
    return ['> ' + text.replace('\n', '\n> '), '']


def _title(text: str) -> str:
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
    if len(first) > _TITLE_CHARS:
        first = first[:_TITLE_CHARS].rstrip() + '…'
    return first


def _render_entry(entry: dict) -> list[str]:
    mode = entry['mode']
    label = _MODE_LABEL[mode]
    title = _title(entry['request']) if mode != 'build' else ''
    lines = [f'## {label} — {title}' if title else f'## {label}', '']

    outcome = (f"created v{entry['version']}" if entry['version'] is not None
               else 'no files changed' if mode != 'ask' else '')
    meta = [_fmt_time(entry['time']), outcome]
    lines += [f"_{' · '.join(b for b in meta if b)}_", '']

    if entry['request']:
        lines += ['**You**', ''] + _quote(entry['request'])
    lines += ['**Kiro**', '', entry['reply'] or '_No reply._', '']

    if entry['files']:
        lines += ['**Files changed**', ''] + [f'- `{f}`' for f in entry['files']] + ['']
    if entry['errors']:
        lines += ['**Errors**', ''] + [f'- {e}' for e in entry['errors']] + ['']
    return lines


def _render_version(v: dict) -> list[str]:
    kind = v.get('kind', 'edit')
    label = _KIND_LABEL.get(kind, kind)
    lines = [f"## v{v['version']} — {v.get('message') or label}", '']
    meta_bits = [label, _fmt_time(v.get('created_at'))]
    if kind == 'rewind' and v.get('rewind_of') is not None:
        meta_bits.append(f"content of v{v['rewind_of']}")
    lines += [f"_{' · '.join(b for b in meta_bits if b)}_", '']

    if kind in ('edit', 'failed') and v.get('message'):
        lines += ['**Request**', ''] + _quote(v['message'])

    files = v.get('files_modified') or []
    if files:
        lines += ['**Files changed**', ''] + [f'- `{f}`' for f in files] + ['']

    summary = (v.get('summary') or '').strip()
    if summary:
        lines += ['**Summary**', '', summary, '']
    return lines


def render_transcript(project_path: Path, project_name: str | None = None) -> str:
    """Build the Markdown transcript for a project from its chat log and versions."""
    versions = _iter_versions(project_path)
    entries = chat_log.read_entries(project_path)
    name = project_name or project_path.name

    lines: list[str] = [
        f'# Transcript — {name}',
        '',
        f'{_plural(len(entries), "message")} and {_plural(len(versions), "version")}. '
        f'Generated {datetime.now().strftime("%Y-%m-%d %H:%M")} by No-Code Frontend Builder.',
        '',
        'Every message sent to Kiro, in order, with its reply and the version it created.',
        'Changes made without a chat message (imports, rewinds, data edits) appear as',
        'versions of their own. Rewinds copy an earlier version forward; nothing in this',
        'history was deleted implicitly.',
        '',
    ]

    # A version a message created is shown inside that message's section.
    logged = {e['version'] for e in entries if e['version'] is not None}
    items: list[tuple[str, int, int, dict]] = [
        (e['time'], 1, i, e) for i, e in enumerate(entries)
    ] + [
        (v.get('created_at') or '', 0, i, v) for i, v in enumerate(versions) if v['version'] not in logged
    ]
    if not items:
        lines += ['_Nothing recorded yet._', '']
        return '\n'.join(lines)

    # Chronological; at the same instant a standalone version comes first.
    for _time, kind, _i, item in sorted(items, key=lambda t: (t[0], t[1], t[2])):
        lines += _render_entry(item) if kind == 1 else _render_version(item)

    return '\n'.join(lines).rstrip() + '\n'


def refresh_project_transcript(project_path: Path, project_name: str | None = None) -> dict | None:
    """Rewrite TRANSCRIPT.md after a chat message, if the project has one.

    The file is created by the handoff bundle; once it exists it is kept
    current instead of staying a snapshot of the moment the bundle was made.
    Projects without one are left alone, so no file appears in the user's
    source tree unasked. The rewritten file is folded into the latest
    version, the way the documentation is, so the next project open does not
    record it as an "External changes" version; if anything else changed
    too, nothing is folded and that open records the changes as before.

    Folding records the file in the latest version in place: the version
    keeps its snapshot, timestamp and ``created_at``, so a version the user
    has already seen does not change. Its metadata is returned for callers
    that report the version; None when nothing was folded. Best effort:
    never raises.
    """
    path = project_path / TRANSCRIPT_FILENAME
    if not path.is_file() or not validate_unlinked_project_path(path, project_path):
        return None
    try:
        require_unlinked_project_path(path, project_path).write_text(
            render_transcript(project_path, project_name), encoding='utf-8')
    # Deliberately broad, like the handoff's own write: the log and version
    # metadata are hand-editable, and a chat run must never fail on this.
    except Exception as exc:  # noqa: BLE001
        logger.warning('[TRANSCRIPT] Could not refresh %s: %s', TRANSCRIPT_FILENAME, exc)
        return None
    try:
        return fold_into_latest_version(project_path, (TRANSCRIPT_FILENAME,))
    except OSError as exc:
        logger.warning('[TRANSCRIPT] Could not record %s in the current version: %s', TRANSCRIPT_FILENAME, exc)
        return None


def get_project_transcript(project_id: str, app_state) -> dict | None:
    """Route helper: ``{markdown}`` for the project, or None if it does not exist."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None
    name = (project or {}).get('name') or project_id
    return {'markdown': render_transcript(project_path, name)}
