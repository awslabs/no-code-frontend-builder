# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""TypeScript compile check: tsc output parsing and the whole-project tsc run."""

import logging
import re
import subprocess
from pathlib import Path

from validation import validate_path_within_directory

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# tsc output parser
# ---------------------------------------------------------------------------

# Matches lines like: src/App.tsx(5,10): error TS2305: Module '"./UserCard"' ...
_TSC_ERROR_RE = re.compile(
    r'^(?P<file>.+?)\((?P<line>\d+),\d+\):\s*(?P<message>.+)$'
)


def _parse_tsc_output(output: str) -> list[dict]:
    """Parse tsc stderr/stdout into a list of ``{'file', 'line', 'message'}`` dicts.

    Each tsc error line looks like:
        src/App.tsx(5,10): error TS2305: Module '"./UserCard"' has no exported member 'UserCard'.

    Lines that don't match the pattern are ignored.
    """
    errors: list[dict] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = _TSC_ERROR_RE.match(line)
        if m:
            errors.append({
                'file': m.group('file'),
                'line': int(m.group('line')),
                'message': m.group('message'),
            })
    return errors


# ---------------------------------------------------------------------------
# run_tsc_check
# ---------------------------------------------------------------------------

def _project_tsc(project_path: str) -> Path | None:
    """The project's own installed compiler, or None.

    Only ``<project>/node_modules/.bin/tsc`` (``tsc.cmd`` on Windows) is
    used, and only when it resolves inside the project. There is no npx or
    registry fallback: ``npx tsc`` without a local TypeScript downloads and
    runs an unrelated package.
    """
    # Deferred on purpose: tests monkeypatch platform_utils.IS_WINDOWS on its
    # home module.
    from platform_utils import IS_WINDOWS

    if not project_path:
        return None
    root = Path(project_path)
    tsc = root / 'node_modules' / '.bin' / ('tsc.cmd' if IS_WINDOWS else 'tsc')
    if not tsc.is_file() or not validate_path_within_directory(tsc, root):
        return None
    return tsc


def run_tsc_check(project_path: str, build_scope: str) -> dict:
    """Run the project's ``tsc --noEmit`` in the project root and return parsed results.

    Returns::

        {'success': bool, 'errors': [{'file': str, 'line': int|None, 'message': str}, ...]}

    plus ``'checked': False`` and a ``'reason'`` when the compiler is not
    installed or could not run. That is "not checked", never a pass:
    ``success`` is False and no issue is invented for Kiro to fix. A
    compiler that fails without naming a source location also carries a
    ``'reason'`` and no errors. Each reason completes the sentence
    "Validation incomplete: ...".
    """
    tsc = _project_tsc(project_path)
    if tsc is None:
        return {'success': False, 'checked': False, 'errors': [],
                'reason': "the project's TypeScript compiler was not found"}

    try:
        result = subprocess.run(
            [str(tsc), '--noEmit'],
            cwd=project_path,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return {
            'success': False,
            'errors': [{'file': '', 'line': None, 'message': 'tsc timed out after 60s'}],
        }
    except OSError as exc:
        logger.warning("tsc could not run: %s", exc)
        return {'success': False, 'checked': False, 'errors': [],
                'reason': "the project's TypeScript compiler could not run"}

    if result.returncode == 0:
        return {'success': True, 'errors': []}

    errors = _parse_tsc_output(result.stdout + result.stderr)
    if not errors:
        # A configuration or environment error (TS5xxx, a missing type
        # library) has no file(line,col) location: nothing for Kiro to fix.
        logger.warning("tsc exited %s without a source error", result.returncode)
        return {'success': False, 'errors': [],
                'reason': ("the project's TypeScript compiler failed without "
                           "reporting an error in a source file")}
    return {'success': False, 'errors': errors}
