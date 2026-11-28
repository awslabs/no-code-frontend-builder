# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Pure parsers for kiro-cli output: event classification and JSON extraction.

These functions have no subprocess or application-state dependencies; they
turn raw kiro-cli text into structured data.

- ``parse_kiro_output`` classifies a single output line into a structured
  event (file edits, warnings, tool progress, prose) for the chat/build SSE
  streams, dropping CLI noise.
- ``extract_json_object`` hunts for a JSON object in a captured output blob
  (used by ``kiro_integration.run_kiro_for_json``).
- ``clean_kiro_output`` is the legacy prose-only helper built on
  ``parse_kiro_output``.
- ``discovery_prose`` keeps Markdown lists and indentation outside CLI diffs.

``kiro_output`` is deliberately separate: its charter (see its docstring) is
the shared noise-prefix filter and run-and-collect loop for services that
want Kiro's raw prose. The parsers here apply different, anchored noise rules
tied to event classification.
"""

import re
import json
from collections.abc import Iterable, Iterator

from config import logger
from kiro_output import is_kiro_noise


def extract_json_object(text: str) -> dict | None:
    """Pull a JSON object out of kiro-cli output.

    The output mixes ANSI colour codes, ``[tool] ...`` progress lines,
    ``[warn]`` diagnostics, ``> `` prompt echoes and prose around the JSON,
    which is often wrapped in a ```` ```json ```` fence and pretty-printed
    across lines with arbitrary nesting. Tries, in order: a fenced block, the
    outermost brace span, then each ``{...}`` line.
    """
    lines = []
    for raw in text.split('\n'):
        clean = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', raw).rstrip()
        stripped = clean.lstrip()
        if stripped.startswith('> '):
            stripped = stripped[2:]
        if stripped.startswith('[tool]') or stripped.startswith('[warn]'):
            continue
        lines.append(stripped)
    cleaned = '\n'.join(lines)

    def _load(candidate: str) -> dict | None:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            return None
        return obj if isinstance(obj, dict) else None

    fence = re.search(r'```(?:json)?\s*\n([\s\S]*?)```', cleaned)
    if fence:
        found = _load(fence.group(1))
        if found is not None:
            return found

    first, last = cleaned.find('{'), cleaned.rfind('}')
    if first != -1 and last > first:
        found = _load(cleaned[first:last + 1])
        if found is not None:
            return found

    for line in cleaned.split('\n'):
        line = line.strip()
        if line.startswith('{') and line.endswith('}'):
            found = _load(line)
            if found is not None:
                return found
    return None



def strip_cli_controls(line: str) -> str:
    # Strip ANSI escape codes and control sequences
    clean = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', line)
    clean = re.sub(r'\[\?25[lh]', '', clean)  # cursor show/hide
    clean = re.sub(r'\[1G', '', clean)  # cursor position
    return re.sub(r'\[2K', '', clean)  # clear line


def parse_kiro_output(line: str) -> dict | None:
    """Parse Kiro CLI output into structured data"""
    return _classify_line(strip_cli_controls(line).strip())


def _classify_line(clean: str) -> dict | None:
    # Empty after stripping
    if not clean:
        return None

    # kiro-cli diagnostics ("[warn] failed to set model ...: Method not found",
    # emitted by 2.21.x for every --model value in --no-interactive mode) are
    # surfaced as their own event so callers can log them without showing
    # them as part of the assistant's answer.
    if clean.startswith('[warn]'):
        logger.warning('[KIRO] %s', clean)
        return {'type': 'kiro_warning', 'text': clean}

    # kiro-cli 2.21 reports tool progress as "[tool] <Verb> <path>" lines.
    # Editing/Writing/Creating name a file that changed; everything else
    # ("[tool] Reading App.tsx:1", "[tool] status: Completed") is progress text.
    tool_match = re.match(r'^\[tool\]\s+(Editing|Writing|Creating|Modifying|Appending to)\s+(\S+)', clean)
    if tool_match:
        filepath = tool_match.group(2).rstrip(':').split(':')[0]
        kind = 'file_edit' if tool_match.group(1) in ('Editing', 'Modifying', 'Appending to') else 'file_write'
        return {'type': kind, 'file': filepath.split('/')[-1], 'path': filepath}

    # Detect file operations - Kiro CLI format
    if "I'll create the following file:" in clean:
        file_match = re.search(r"I'll create the following file:\s*(.+?)(?:\s*\(|$)", clean)
        if file_match:
            filepath = file_match.group(1).strip()
            filename = filepath.split('/')[-1]
            return {'type': 'file_write', 'file': filename, 'path': filepath}

    if clean.startswith('📝'):
        filename = clean.replace('📝', '').strip()
        return {'type': 'file_write', 'file': filename}

    if clean.startswith('Creating:'):
        file_match = re.search(r'Creating:\s*(.+)', clean)
        if file_match:
            filepath = file_match.group(1).strip()
            filename = filepath.split('/')[-1]
            return {'type': 'file_write', 'file': filename, 'path': filepath}

    if "I'll edit" in clean.lower() or "I'll modify" in clean.lower():
        file_match = re.search(r"file:\s*(.+?)(?:\s*\(|$)", clean)
        if file_match:
            filepath = file_match.group(1).strip()
            filename = filepath.split('/')[-1]
            return {'type': 'file_edit', 'file': filename, 'path': filepath}

    if clean.startswith('Editing:') or clean.startswith('Modifying:'):
        file_match = re.search(r'(?:Editing|Modifying):\s*(.+)', clean)
        if file_match:
            filepath = file_match.group(1).strip()
            filename = filepath.split('/')[-1]
            return {'type': 'file_edit', 'file': filename, 'path': filepath}

    if 'Reading directory:' in clean or 'Reading file:' in clean:
        return None

    if "I will run the following command:" in clean:
        cmd_match = re.search(r'command:\s*(.+?)(?:\s*\(|$)', clean)
        if cmd_match:
            return {'type': 'shell', 'command': cmd_match.group(1).strip()}

    if 'Completed in' in clean:
        return {'type': 'tool_complete', 'message': clean}

    if '✓' in clean:
        return {'type': 'tool_complete', 'message': clean}

    if clean.startswith(('+', '-', '@@')):
        return None

    if '(using tool:' in clean:
        return None

    if clean.startswith('Purpose:'):
        return None

    # Known CLI noise. Prefixes are anchored to the line start and phrases
    # are multi-word banner fragments — the old single-word substring match
    # ('added', 'trusted', 'Error:', 'Time:') silently dropped legitimate
    # assistant output containing everyday words, including error lines.
    noise_prefixes = (
        'Model:', 'Time:', '▸ Time', '/model', 'Did you know', 'Get notified',
        'Welcome to', 'Successfully read directory', 'launching with',
        '------', 'npm fund', 'found 0 vulnerabilities',
        'All tools are now', 'Agents can sometimes',
    )
    noise_phrases = (
        'Json supplied', 'mcp server', 'TMPDIR', 'kiro-log',
        'settings chat', 'enableNotifications',
        'understand the risks', 'Learn more at', 'https://kiro.dev',
        'resume the last conversation', 'kiro-cli chat --resume',
        'packages are looking for funding',
        'execute tools without confirmation', 'tools are now trusted',
    )
    if clean.startswith(noise_prefixes):
        return None
    for pattern in noise_phrases:
        if pattern in clean:
            return None
    # npm install summary lines ("added 57 packages", "audited 200 packages")
    if re.match(r'^(added|removed|changed|audited) \d+ package', clean):
        return None

    # Lines that are just box drawing, decorations, or ASCII art
    if all(c in '─│╭╮╰╯┌┐└┘├┤┬┴┼⠀⢀⣴⣶⣦⡀⣾⡿⠁⢻⡆⢰⣿⠋⠈⠙⣇⠀⢠⣤⣄⡀⠹⣷⣆⠘⢸⠉⣡⠇⢹⠸⣧⠻⠿⠟ \t' for c in clean):
        return None

    if '⠀' in clean and len(clean) > 20:
        return None

    if clean.startswith('│') or clean.startswith('╭') or clean.startswith('╰'):
        return None

    # Strip leading '>' prompt markers (possibly indented or repeated)
    while clean.startswith('> ') or clean.startswith('>'):
        if clean.startswith('> '):
            clean = clean[2:]
        elif clean == '>':
            clean = ''
        else:
            clean = clean[1:]
        clean = clean.strip()

    if not clean:
        return None

    if clean:
        return {'type': 'output', 'text': clean}

    return None


def clean_kiro_output(line: str) -> str | None:
    """Clean Kiro CLI output, return None if it's noise (legacy helper)"""
    result = parse_kiro_output(line)
    if result and result.get('type') == 'output':
        return result.get('text')
    return None


_DIFF_HUNK = re.compile(r'^@@ -\d+(?:,(\d{1,9}))? \+\d+(?:,(\d{1,9}))? @@')
_LIST_ITEM = re.compile(r'^(?:[-+*]|\d+[.)])[ \t]+\S')


def discovery_prose(lines: Iterable[str]) -> Iterator[str]:
    """Yield Markdown lines, distinguishing list markers from unified diff rows."""
    old = new = 0
    in_tool = False
    seen_prose = pending_blank = False
    for raw in lines:
        line = strip_cli_controls(re.sub(r'\x1b\[\?25[lh]', '', raw)).rstrip()
        text = line.lstrip()
        if text.startswith('>'):
            # The first answer line can carry the CLI prompt marker.
            line = re.sub(r'^(?:[ \t]*> ?)+', '', line)
            text = line.lstrip()
            if not text:
                continue
        if hunk := _DIFF_HUNK.match(text):
            old, new = (int(n or '1') for n in hunk.groups())
            continue
        if text == r'\ No newline at end of file':
            continue
        # Counts end the hunk even when the very next answer line is "- prose".
        # run_kiro_stream rstrips rows, so an empty diff context row arrives as "".
        if old or new:
            marker = line[:1] or ' '
            if marker == ' ' and old and new:
                old -= 1
                new -= 1
                continue
            if marker == '-' and old:
                old -= 1
                continue
            if marker == '+' and new:
                new -= 1
                continue
            old = new = 0
        if not text:
            pending_blank = seen_prose
            continue
        if text.startswith('[tool]') or '(using tool:' in text:
            in_tool = not text.startswith('[tool] status:')
            continue
        if re.match(r'^(?:- |✓ )?Completed in \d+(?:\.\d+)?(?:ms|s)\b', text):
            in_tool = False
            continue
        if in_tool and re.match(r'^[+-]\s+\d+:(?:\s|$)', text):
            continue
        if text.startswith('diff --git ') or re.match(r'^index [0-9a-f]+\.\.[0-9a-f]+\b', text):
            continue
        if not _LIST_ITEM.match(text):
            parsed = _classify_line(text)
            # The build classifier also calls prose containing a check mark
            # or "Completed in" a tool completion. Discovery needs the text.
            prose_completion = (parsed and parsed['type'] == 'tool_complete'
                                and not in_tool and not text.startswith('✓ '))
            if not parsed or (parsed['type'] != 'output' and not prose_completion) or is_kiro_noise(text):
                continue
        in_tool = False
        if pending_blank:
            yield ''
            pending_blank = False
        yield line
        seen_prose = True

