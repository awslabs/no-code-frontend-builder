# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Stub / empty event handler detection for React components."""

import logging
import re
from pathlib import Path
from code_validator.models import CriticIssue

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Stub / Empty Handler Detection
# ---------------------------------------------------------------------------

# Event handler prop names to scan for in JSX
_EVENT_HANDLER_PROPS = (
    'onClick', 'onSubmit', 'onChange', 'onBlur', 'onFocus',
    'onKeyDown', 'onKeyUp', 'onKeyPress', 'onMouseDown', 'onMouseUp',
    'onMouseEnter', 'onMouseLeave', 'onInput', 'onScroll', 'onDrag',
    'onDrop', 'onTouchStart', 'onTouchEnd', 'onDoubleClick', 'onContextMenu',
)

# Build alternation for event handler names
_EVENT_NAMES_ALT = '|'.join(_EVENT_HANDLER_PROPS)

# Inline JSX handler: onClick={() => { ... }} or onClick={() => expr}
# Captures the prop name and the body after the arrow
_INLINE_HANDLER_RE = re.compile(
    rf'(?P<prop>{_EVENT_NAMES_ALT})\s*=\s*\{{\s*\(?[^)]*\)?\s*=>\s*(?P<body>.+)',
)

# Standalone handler declarations:
#   const handleClick = (...) => { ... }
#   const onSubmit = (...) => { ... }
#   function handleClick(...) { ... }
#   function onSubmit(...) { ... }
_CONST_HANDLER_RE = re.compile(
    r'(?:export\s+)?(?:const|let|var)\s+(?P<name>(?:handle|on)[A-Z][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?\(?[^)]*\)?\s*(?::\s*[^=]+?)?\s*=>\s*(?P<body>.+)',
)
_FUNC_HANDLER_RE = re.compile(
    r'(?:export\s+)?(?:async\s+)?function\s+(?P<name>(?:handle|on)[A-Z][A-Za-z0-9_$]*)\s*\([^)]*\)\s*(?::\s*[^{]+?)?\s*\{',
)


def _extract_brace_body(text: str, start: int) -> str | None:
    """Extract content between matched braces starting at *start*.

    ``text[start]`` must be ``{``.  Returns the content between the
    outermost ``{`` and ``}``, or ``None`` if braces are unbalanced
    within a reasonable look-ahead (2000 chars).
    """
    if start >= len(text) or text[start] != '{':
        return None
    depth = 0
    limit = min(len(text), start + 2000)
    for i in range(start, limit):
        ch = text[i]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return None


def _is_stub_body(body: str, is_submit: bool = False) -> tuple[bool, str]:
    """Determine whether a handler body is a stub.

    Returns ``(is_stub, reason)`` where *reason* is a human-readable
    description used in the CriticIssue message.

    A body is considered a stub if it:
    - Is empty or contains only whitespace
    - Contains only ``undefined`` or ``null``
    - Contains only ``console.log`` / ``console.warn`` / ``console.error`` calls
    - Contains only ``// TODO`` or ``// FIXME`` comments (with optional text)
    - For ``onSubmit``: contains only ``e.preventDefault()`` / ``event.preventDefault()``
      with no additional logic
    - Contains only a bare ``return`` or ``return;`` with no value

    A body is NOT a stub if it calls other functions, updates state
    (``setState``, ``set*``, ``dispatch``, ``navigate``, ``push``, ``replace``),
    or contains meaningful logic beyond the patterns above.
    """
    stripped = body.strip().rstrip(';').strip()

    # Empty body
    if not stripped:
        return True, 'empty handler body'

    # Remove surrounding braces if present (for inline arrow bodies wrapped in {})
    if stripped.startswith('{') and stripped.endswith('}'):
        stripped = stripped[1:-1].strip().rstrip(';').strip()
        if not stripped:
            return True, 'empty handler body'

    # undefined / null only
    if stripped in ('undefined', 'null'):
        return True, 'handler body returns undefined/null'

    # Strip all comment lines and blank lines to get "real" code
    code_lines: list[str] = []
    comment_only = True
    has_todo_fixme = False
    for line in stripped.split('\n'):
        ln = line.strip()
        if not ln:
            continue
        if ln.startswith('//'):
            if re.search(r'\b(TODO|FIXME)\b', ln, re.IGNORECASE):
                has_todo_fixme = True
            continue
        if ln.startswith('/*') or ln.startswith('*') or ln.endswith('*/'):
            if re.search(r'\b(TODO|FIXME)\b', ln, re.IGNORECASE):
                has_todo_fixme = True
            continue
        comment_only = False
        code_lines.append(ln)

    # Body contains only TODO/FIXME comments
    if comment_only and has_todo_fixme:
        return True, 'handler body contains only TODO/FIXME comments'

    # If no real code lines remain (all comments, no TODO/FIXME)
    if not code_lines:
        return True, 'empty handler body (comments only)'

    real_code = '\n'.join(code_lines)

    # Check for meaningful actions that indicate a real handler
    _REAL_ACTION_PATTERNS = [
        r'\bsetState\b', r'\bset[A-Z]', r'\bdispatch\b',
        r'\bnavigate\b', r'\bpush\b', r'\breplace\b',
        r'\bfetch\b', r'\baxios\b', r'\bawait\b',
        r'\bmutate\b', r'\btrigger\b', r'\bemit\b',
        r'\bwindow\.location\b', r'\brouter\b',
    ]
    for pattern in _REAL_ACTION_PATTERNS:
        if re.search(pattern, real_code):
            return False, ''

    # Check if it calls any function (identifier followed by parentheses)
    # but exclude console.log/warn/error and preventDefault
    non_stub_call = re.sub(
        r'\bconsole\.\w+\s*\([^)]*\)',
        '',
        real_code,
    )
    non_stub_call = re.sub(
        r'\b\w*\.?preventDefault\s*\(\)',
        '',
        non_stub_call,
    )
    non_stub_call = re.sub(
        r'\b\w*\.?stopPropagation\s*\(\)',
        '',
        non_stub_call,
    )
    # After removing console/preventDefault/stopPropagation, check for remaining function calls
    remaining = non_stub_call.strip().rstrip(';').strip()
    if remaining and re.search(r'[A-Za-z_$][A-Za-z0-9_$]*\s*\(', remaining):
        return False, ''

    # console.log-only body
    console_only = all(
        re.match(r'^console\.\w+\s*\(', ln) for ln in code_lines
    )
    if console_only:
        return True, 'handler body contains only console.log (no real logic)'

    # onSubmit with only preventDefault
    if is_submit:
        prevent_only = all(
            re.match(r'^(?:\w+\.)?preventDefault\s*\(\)\s*;?\s*$', ln)
            or re.match(r'^(?:\w+\.)?stopPropagation\s*\(\)\s*;?\s*$', ln)
            for ln in code_lines
        )
        if prevent_only:
            return True, 'onSubmit handler only calls preventDefault with no submission logic'

    # Bare return with no value
    if len(code_lines) == 1 and re.match(r'^return\s*;?\s*$', code_lines[0]):
        return True, 'handler body contains only a bare return'

    return False, ''


def detect_stub_handlers(
    tsx_files: list[str],
    project_path: str,
) -> list[CriticIssue]:
    """Detect empty/stub event handlers and unimplemented callbacks in .tsx/.ts files.

    Scans for patterns that indicate a user-facing action was declared but not
    implemented: empty onClick/onSubmit/onChange handlers, handlers that only
    call console.log, arrow functions with empty bodies assigned to event props,
    and TODO/FIXME comments inside handler bodies.

    Read-only: only reads file contents, never modifies.
    """
    issues: list[CriticIssue] = []
    project_root = Path(project_path).resolve()

    for rel_path in tsx_files:
        source_file = project_root / rel_path
        if not source_file.is_file():
            continue

        try:
            content = source_file.read_text(encoding='utf-8', errors='replace')
        except OSError:
            logger.warning("stub-handler: could not read %s", rel_path)
            continue

        lines = content.split('\n')

        # --- Pass 1: Inline JSX event handlers ---
        for line_num, line_text in enumerate(lines, start=1):
            m = _INLINE_HANDLER_RE.search(line_text)
            if not m:
                continue

            prop_name = m.group('prop')
            body_start = m.group('body')
            is_submit = prop_name == 'onSubmit'

            # Determine the handler body
            body = body_start.strip()

            # If body starts with '{', extract the full brace-delimited body
            if body.startswith('{'):
                # Find the position in the full content
                match_offset = m.start('body')
                line_offset = sum(len(lines[i]) + 1 for i in range(line_num - 1))
                abs_pos = line_offset + match_offset
                # Search for the opening brace in content from this line onward
                brace_pos = content.find('{', abs_pos)
                if brace_pos != -1:
                    extracted = _extract_brace_body(content, brace_pos)
                    if extracted is not None:
                        body = extracted
                    else:
                        body = body_start
            else:
                # Single-expression arrow: onClick={() => console.log("x")}
                # or onClick={() => undefined}
                # The captured body extends to end of line; we need to trim
                # the closing JSX expression brace and any trailing JSX.
                # Find the first unbalanced '}' that closes the JSX expression.
                depth = 0
                cut = len(body)
                for idx, ch in enumerate(body):
                    if ch == '{':
                        depth += 1
                    elif ch == '}':
                        if depth == 0:
                            cut = idx
                            break
                        depth -= 1
                body = body[:cut].rstrip()

            is_stub, reason = _is_stub_body(body, is_submit=is_submit)
            if is_stub:
                issues.append(CriticIssue(
                    file=rel_path,
                    line=line_num,
                    severity='warning',
                    category='stub-handler',
                    message=f"Stub event handler: {prop_name} has {reason}.",
                    suggested_fix=f"Implement the {prop_name} handler with actual logic.",
                ))

        # --- Pass 2: Standalone handler declarations ---
        for line_num, line_text in enumerate(lines, start=1):
            # const handleX = (...) => { ... } or const handleX = (...) => expr
            cm = _CONST_HANDLER_RE.search(line_text)
            if cm:
                handler_name = cm.group('name')
                body_start = cm.group('body').strip()
                is_submit = 'submit' in handler_name.lower()

                if body_start.startswith('{'):
                    line_offset = sum(len(lines[i]) + 1 for i in range(line_num - 1))
                    brace_pos = content.find('{', line_offset + cm.start('body'))
                    if brace_pos != -1:
                        extracted = _extract_brace_body(content, brace_pos)
                        if extracted is not None:
                            body = extracted
                        else:
                            continue
                    else:
                        continue
                else:
                    body = body_start.rstrip(';').strip()

                is_stub, reason = _is_stub_body(body, is_submit=is_submit)
                if is_stub:
                    issues.append(CriticIssue(
                        file=rel_path,
                        line=line_num,
                        severity='warning',
                        category='stub-handler',
                        message=f"Stub handler declaration: {handler_name} has {reason}.",
                        suggested_fix=f"Implement the {handler_name} function with actual logic.",
                    ))
                continue

            # function handleX(...) { ... }
            fm = _FUNC_HANDLER_RE.search(line_text)
            if fm:
                handler_name = fm.group('name')
                is_submit = 'submit' in handler_name.lower()

                line_offset = sum(len(lines[i]) + 1 for i in range(line_num - 1))
                brace_pos = content.find('{', line_offset + fm.start())
                if brace_pos != -1:
                    extracted = _extract_brace_body(content, brace_pos)
                    if extracted is not None:
                        body = extracted
                    else:
                        continue
                else:
                    continue

                is_stub, reason = _is_stub_body(body, is_submit=is_submit)
                if is_stub:
                    issues.append(CriticIssue(
                        file=rel_path,
                        line=line_num,
                        severity='warning',
                        category='stub-handler',
                        message=f"Stub handler declaration: {handler_name} has {reason}.",
                        suggested_fix=f"Implement the {handler_name} function with actual logic.",
                    ))

    return issues
