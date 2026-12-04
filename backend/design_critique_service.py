# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Design critique: stream a structured UI review of a project.

Asks Kiro to review the project's generated UI for common design issues —
spacing, contrast, consistency, responsiveness, accessibility, visual hierarchy
— and return findings in a structured JSON format that the frontend renders as
actionable cards with "Apply fix" buttons.
"""

import json
import re
from datetime import datetime, UTC
from pathlib import Path

from config import logger
from errors import APP_LOG_HINT, client_error_message
from sse import sse_event
from kiro_output import is_kiro_noise, prepare_kiro_project
from project_files import app_state_dir, authorized_project_root, ensure_app_state_dir
from safe_write import write_text_atomic
from validation import validate_unlinked_project_path


# ---------------------------------------------------------------------------
# Prompt — asks Kiro to output a JSON array of findings
# ---------------------------------------------------------------------------

_CRITIQUE_PROMPT = """\
You are a senior UI/UX design reviewer. Analyze this React project's source code and produce a design critique.

Review for:
1. **Spacing & Layout** — inconsistent padding/margin, cramped elements, poor alignment
2. **Color & Contrast** — insufficient contrast ratios, inconsistent color usage, poor dark/light mode support
3. **Typography** — too many font sizes, inconsistent weight usage, poor hierarchy
4. **Component Consistency** — mixed component patterns, inconsistent button/input styles
5. **Responsiveness** — fixed widths that break on smaller screens, missing breakpoints
6. **Accessibility** — missing alt text, poor focus indicators, insufficient touch targets
7. **Visual Hierarchy** — unclear primary actions, competing focal points, missing empty/loading states

Output ONLY a valid JSON array. Each item must have these exact fields:
- "severity": "high" | "medium" | "low"
- "category": one of "spacing", "color", "typography", "consistency", "responsive", "accessibility", "hierarchy"
- "title": short title (under 60 chars)
- "description": 1-2 sentence explanation of the issue
- "file": the file path where the issue is (e.g. "src/App.tsx")
- "fix": a specific, actionable instruction that another developer could follow to fix it (e.g. "Change the header padding from p-2 to p-4 and increase the font-size to text-lg")

Return between 5 and 15 findings, ordered by severity (high first).
Output ONLY the JSON array — no markdown fences, no preamble, no commentary.
"""


_SAVED = 'design-critique.json'
_JSON_DECODER = json.JSONDecoder()
_ANSI_RE = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?)')
_MAX_ACTIVITY = 160


def _activity(line: str) -> str | None:
    """A kiro-cli ``[tool] ...`` line as short plain text, else None.

    This is Kiro's own description of what it is doing ("Reading
    src/App.tsx"), shown under the spinner so a multi-minute review visibly
    progresses. Escape sequences and control characters are stripped and the
    text is bounded; the client renders it as text only.
    """
    stripped = line.strip()
    if not stripped.startswith('[tool]'):
        return None
    text = _ANSI_RE.sub('', stripped[len('[tool]'):])
    text = ''.join(ch for ch in text if ch.isprintable()).strip()
    # kiro-cli follows every tool call with a "status: Completed" line; it
    # says nothing about what the review is looking at.
    if not text or text.lower().startswith('status:'):
        return None
    return text if len(text) <= _MAX_ACTIVITY else text[:_MAX_ACTIVITY - 1] + '…'


def _saved_path(project_path: Path) -> Path:
    return app_state_dir(project_path) / _SAVED


def _save(project_path: Path, findings: list[dict], created_at: str) -> None:
    path = _saved_path(project_path)
    # ncfb/ is app state inside the project; never write through a link.
    if not validate_unlinked_project_path(path, project_path):
        logger.warning('[CRITIQUE] refusing to save through a linked path %s', path)
        return
    try:
        ensure_app_state_dir(project_path)
        # A fresh temporary file, not a predictable sibling that could be a link.
        write_text_atomic(path, json.dumps({'findings': findings, 'created_at': created_at}, indent=2) + '\n',
                          root=project_path)
    except OSError as exc:
        logger.warning('[CRITIQUE] could not save review: %s', exc)


def get_last_critique(project_id, app_state):
    """The last completed review for a project, or None.

    Findings are re-validated on read: the file lives in the project and may
    have been edited by hand or by an agent.
    """
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None
    path = _saved_path(project_path)
    if (not project_path.exists() or not validate_unlinked_project_path(path, project_path)
            or not path.is_file()):
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('findings'), list) or not isinstance(data.get('created_at'), str):
        return None
    return {'findings': _validate_findings(data['findings']), 'created_at': data['created_at'][:40]}


def generate_critique_stream(project_id, app_state):
    """Generator that streams SSE events while Kiro produces a design critique.

    Yields `data: {json}\\n\\n` strings. Event types:
    - {"status": "analyzing"}                    — Kiro is working
    - {"status": "progress", "activity": "..."}  — Kiro's current tool step
    - {"status": "complete", "findings": [...], "created_at": "..."}
    - {"error": "..."}                           — failure

    The run is read-only (a review never edits the project) and a completed
    result is saved to ncfb/design-critique.json, so the Review tab can show
    the last review instead of re-running a multi-minute agent. A failed run
    leaves the previous saved review in place.
    """
    # Deferred: tests monkeypatch kiro_integration.run_kiro_stream.
    from kiro_integration import run_kiro_stream

    prepared = prepare_kiro_project(project_id, app_state)
    if prepared is None:
        yield sse_event({"error": "Project not found"})
        return
    _project, project_path, settings = prepared
    cwd = str(project_path)

    yield sse_event({"status": "analyzing"})

    raw_lines: list[str] = []

    try:
        for line in run_kiro_stream(_CRITIQUE_PROMPT, cwd, app_state, settings=settings, read_only=True):
            stripped = line.strip()
            if not stripped:
                continue
            activity = _activity(stripped)
            if activity:
                yield sse_event({"status": "progress", "activity": activity})
                continue
            if is_kiro_noise(stripped):
                continue
            raw_lines.append(stripped)
    # SSE error boundary, deliberately broad: a raise here would truncate
    # the stream, so any failure of the Kiro run is delivered to the client
    # as an error event.
    except Exception as e:  # noqa: BLE001
        logger.error(f"[CRITIQUE] Kiro stream failed for {project_id}: {e}")
        reason = client_error_message(e, APP_LOG_HINT)
        yield sse_event({"error": f"Critique generation failed. {reason}"})
        return

    raw_text = '\n'.join(raw_lines)
    findings = _extract_findings(raw_text)

    if findings is None:
        logger.warning(f"[CRITIQUE] Could not parse findings from Kiro output ({len(raw_text)} chars)")
        yield sse_event({"error": "Could not parse critique results. The AI may have returned an unexpected format."})
        return

    created_at = datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    _save(project_path, findings, created_at)
    logger.info(f"[CRITIQUE] {project_id}: {len(findings)} findings")
    yield sse_event({"status": "complete", "findings": findings, "created_at": created_at})


def _extract_findings(text: str) -> list[dict] | None:
    """Try to extract a JSON array of findings from Kiro's output.

    Kiro sometimes wraps the JSON in markdown fences or adds preamble text.
    This function tries several extraction strategies.
    """
    # Strategy 1: the whole text is valid JSON
    parsed = _try_parse_array(text)
    if parsed is not None:
        return _validate_findings(parsed)

    # Strategy 2: extract from markdown code fence
    fence_match = re.search(r'```(?:json)?\s*\n([\s\S]*?)```', text)
    if fence_match:
        parsed = _try_parse_array(fence_match.group(1))
        if parsed is not None:
            return _validate_findings(parsed)

    # Strategy 3: find the first [ ... ] block
    bracket_match = re.search(r'\[[\s\S]*\]', text)
    if bracket_match:
        parsed = _try_parse_array(bracket_match.group(0))
        if parsed is not None:
            return _validate_findings(parsed)

    # Strategy 4: a stray bracketed line before or after the answer (such as
    # a kiro-cli notice) defeats strategy 3's first-[-to-last-] span. Try an
    # array starting at each [ and take the first one that holds an object.
    for match in re.finditer(r'\[', text):
        try:
            value, _end = _JSON_DECODER.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(value, list) and any(isinstance(item, dict) for item in value):
            return _validate_findings(value)

    return None


def _try_parse_array(text: str) -> list | None:
    """Try to parse text as a JSON array. Returns None on failure."""
    try:
        data = json.loads(text.strip())
        if isinstance(data, list):
            return data
    except (json.JSONDecodeError, ValueError):
        pass
    return None


_VALID_SEVERITIES = {'high', 'medium', 'low'}
_VALID_CATEGORIES = {'spacing', 'color', 'typography', 'consistency',
                     'responsive', 'accessibility', 'hierarchy'}


def _validate_findings(items: list) -> list[dict]:
    """Validate and normalize each finding, dropping malformed entries."""
    findings = []
    for item in items:
        if not isinstance(item, dict):
            continue
        severity = str(item.get('severity', '')).lower()
        category = str(item.get('category', '')).lower()
        title = str(item.get('title', '')).strip()
        description = str(item.get('description', '')).strip()
        file = str(item.get('file', '')).strip()
        fix = str(item.get('fix', '')).strip()

        if not title or not fix:
            continue
        if severity not in _VALID_SEVERITIES:
            severity = 'medium'
        if category not in _VALID_CATEGORIES:
            category = 'consistency'

        findings.append({
            'severity': severity,
            'category': category,
            'title': title[:100],
            'description': description[:500],
            'file': file[:200],
            'fix': fix[:1000],
        })

    return findings
