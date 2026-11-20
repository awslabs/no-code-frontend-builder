# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""TypeScript compile checks: tsc output parsing, whole-project tsc, and per-file diagnostics."""

import logging
import re
import subprocess
from pathlib import Path
from code_validator.models import CriticIssue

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

def run_tsc_check(project_path: str, build_scope: str) -> dict:
    """Run ``tsc --noEmit`` via subprocess and return parsed results.

    Uses ``find_npm_executable()`` from ``platform_utils`` to locate npm,
    then derives the sibling ``npx`` executable path.

    Returns::

        {'success': bool, 'errors': [{'file': str, 'line': int|None, 'message': str}, ...]}
    """
    # Deferred on purpose: tests monkeypatch platform_utils.find_npm_executable
    # and platform_utils.IS_WINDOWS on their home module.
    from platform_utils import find_npm_executable, IS_WINDOWS

    npm_path = find_npm_executable()
    if not npm_path:
        return {
            'success': False,
            'errors': [{'file': '', 'line': None, 'message': 'tsc not available: npm not found'}],
        }

    # Resolve working directory based on build scope
    cwd = project_path

    # Derive npx path from npm path (sibling executable)
    npm_parent = Path(npm_path).parent
    npx_name = 'npx.cmd' if IS_WINDOWS else 'npx'
    npx_path = str(npm_parent / npx_name)

    try:
        result = subprocess.run(
            [npx_path, 'tsc', '--noEmit'],
            cwd=cwd,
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
    except FileNotFoundError:
        return {
            'success': False,
            'errors': [{'file': '', 'line': None, 'message': 'tsc not available'}],
        }

    if result.returncode == 0:
        return {'success': True, 'errors': []}

    errors = _parse_tsc_output(result.stdout + result.stderr)
    return {'success': False, 'errors': errors}


# ---------------------------------------------------------------------------
# get_diagnostics_batch
# ---------------------------------------------------------------------------

_DIAG_BATCH_TIMEOUT = 10  # seconds


def get_diagnostics_batch(
    file_paths: list[str],
    project_path: str = '',
) -> list[CriticIssue]:
    """Run per-file diagnostics on a batch of files (up to 10).

    Uses ``tsc --noEmit`` targeted at specific files to catch per-file
    type and structural issues. The entire batch is run as a single
    subprocess with a timeout of 10 seconds.

    If the batch times out, a warning is logged and partial results
    (an empty list) are returned so that other batches can still
    contribute their findings.

    Returns a list of :class:`CriticIssue` objects with category
    ``"diagnostic"``.
    """
    if not file_paths:
        return []

    # Deferred on purpose: tests monkeypatch platform_utils.find_npm_executable
    # and platform_utils.IS_WINDOWS on their home module.
    from platform_utils import find_npm_executable, IS_WINDOWS

    npm_path = find_npm_executable()
    if not npm_path:
        logger.warning("getDiagnostics: npm not found, skipping batch")
        return []

    npm_parent = Path(npm_path).parent
    npx_name = 'npx.cmd' if IS_WINDOWS else 'npx'
    npx_path = str(npm_parent / npx_name)

    cwd = project_path or None

    # Build command: tsc --noEmit on the specific files in this batch
    # Never let a path become an option (callers already filter; belt and braces).
    files = [f for f in file_paths if isinstance(f, str) and f and not f.startswith('-')]
    if not files:
        return []
    cmd = [npx_path, 'tsc', '--noEmit', '--pretty', 'false'] + files

    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=_DIAG_BATCH_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "getDiagnostics batch timed out after %ds for %d file(s), skipping",
            _DIAG_BATCH_TIMEOUT,
            len(file_paths),
        )
        return []
    except FileNotFoundError:
        logger.warning("getDiagnostics: npx/tsc not found, skipping batch")
        return []
    except OSError as exc:
        logger.warning("getDiagnostics: OS error running tsc: %s", exc)
        return []

    if result.returncode == 0:
        return []

    # Parse tsc output into CriticIssue objects
    raw_errors = _parse_tsc_output(result.stdout + result.stderr)
    issues: list[CriticIssue] = []
    for err in raw_errors:
        issues.append(CriticIssue(
            file=err['file'],
            line=err.get('line'),
            severity='error',
            category='diagnostic',
            message=err['message'],
            suggested_fix=None,
        ))
    return issues
