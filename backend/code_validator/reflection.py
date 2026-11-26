# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reflection loop: runs the diagnostic checks, dedupes issues, and drives fix passes.

Holds run_code_validation (the five-check orchestrator), the issue
de-duplication and fix-prompt helpers, and run_reflection_loop, which
yields structured SSE events into the build/chat streams.
"""

import logging
import time as _time
from datetime import datetime, UTC
from collections.abc import Callable, Generator
from sse import sse_event
from code_validator.models import (
    CheckResult,
    CriticIssue,
    CriticParams,
    CriticVerdict,
    ModifiedFileTracker,
    verdict_to_dict,
)
import dataclasses
from pathlib import Path

from validation import validate_unlinked_project_path
from code_validator.tsc import run_tsc_check
from code_validator.imports import check_import_export_consistency
from code_validator.routes import validate_route_definitions
from code_validator.mock_data import validate_mock_data_shapes
from code_validator.stub_handlers import detect_stub_handlers

logger = logging.getLogger(__name__)



# ---------------------------------------------------------------------------
# Category specificity ranking (more specific = higher value)
# ---------------------------------------------------------------------------

_CATEGORY_SPECIFICITY: dict[str, int] = {
    'typescript': 1,
    'diagnostic': 1,
    'import-export': 2,
    'route': 2,
    'mock-data': 2,
    'stub-handler': 2,
}


# ---------------------------------------------------------------------------
# deduplicate_issues
# ---------------------------------------------------------------------------

def deduplicate_issues(issues: list[CriticIssue]) -> list[CriticIssue]:
    """Remove duplicate issues (same file + line + message).

    When merging, keeps the entry with the more specific category
    and a non-null suggested_fix if one exists.
    Returns errors before warnings.
    """
    seen: dict[tuple[str, int | None, str], CriticIssue] = {}

    for issue in issues:
        key = (issue.file, issue.line, issue.message)
        if key not in seen:
            seen[key] = issue
        else:
            existing = seen[key]
            # Keep the more specific category
            existing_spec = _CATEGORY_SPECIFICITY.get(existing.category, 0)
            new_spec = _CATEGORY_SPECIFICITY.get(issue.category, 0)
            if new_spec > existing_spec:
                merged = CriticIssue(
                    file=issue.file,
                    line=issue.line,
                    severity=existing.severity,
                    category=issue.category,
                    message=issue.message,
                    suggested_fix=existing.suggested_fix or issue.suggested_fix,
                )
                seen[key] = merged
            else:
                # Keep existing category but adopt suggested_fix if missing
                if existing.suggested_fix is None and issue.suggested_fix is not None:
                    seen[key] = CriticIssue(
                        file=existing.file,
                        line=existing.line,
                        severity=existing.severity,
                        category=existing.category,
                        message=existing.message,
                        suggested_fix=issue.suggested_fix,
                    )

    deduped = list(seen.values())
    # Errors before warnings
    deduped.sort(key=lambda i: (0 if i.severity == 'error' else 1))
    return deduped


# ---------------------------------------------------------------------------
# build_fix_prompt
# ---------------------------------------------------------------------------

_MAX_PROMPT_CHARS = 8000


def build_fix_prompt(verdict: dict, iteration: int) -> str:
    """Construct a targeted fix prompt from a CriticVerdict dict.

    Groups issues by file, errors before warnings within each group.
    Includes suggested_fix when available.
    Truncates to 8000 chars if needed, dropping warnings before errors.
    """
    issues = verdict.get('issues', [])

    # Separate errors and warnings
    errors = [i for i in issues if i.get('severity') == 'error']
    warnings = [i for i in issues if i.get('severity') == 'warning']

    # Build header
    parts: list[str] = []
    parts.append(
        "Fix ONLY the issues listed below. Do not restructure, rename, "
        "or reorganize any other code.\n"
    )

    if iteration > 1:
        parts.append(
            f"This is fix attempt {iteration}. Previous attempts did not "
            "resolve all issues. Focus on the remaining problems.\n"
        )

    # Render a group of issues into text lines
    def _render_issues(issue_list: list[dict]) -> list[str]:
        grouped: dict[str, list[dict]] = {}
        for issue in issue_list:
            fp = issue.get('file', '<unknown>')
            grouped.setdefault(fp, []).append(issue)

        lines: list[str] = []
        for fp, file_issues in grouped.items():
            lines.append(f"\n## {fp}")
            for iss in file_issues:
                line_num = iss.get('line')
                loc = f"line {line_num}" if line_num else "file-level"
                sev = iss.get('severity', 'error').upper()
                lines.append(f"- [{sev}] ({loc}) {iss.get('message', '')}")
                sf = iss.get('suggested_fix')
                if sf:
                    lines.append(f"  Suggested fix: {sf}")
        return lines

    error_lines = _render_issues(errors)
    warning_lines = _render_issues(warnings)

    # Assemble full prompt, then truncate if needed
    header = "\n".join(parts)
    error_block = "\n".join(error_lines)
    warning_block = "\n".join(warning_lines)

    full_prompt = header + "\n" + error_block
    if warning_block:
        full_prompt += "\n" + warning_block

    if len(full_prompt) <= _MAX_PROMPT_CHARS:
        return full_prompt

    # Truncate: drop warnings first, then trim error block
    truncated = header + "\n" + error_block
    if len(truncated) > _MAX_PROMPT_CHARS:
        truncated = truncated[:_MAX_PROMPT_CHARS]
    return truncated


# ---------------------------------------------------------------------------
# Verdict Summary Builder
# ---------------------------------------------------------------------------


def _build_summary(issues: list[CriticIssue], checks_run: list[CheckResult]) -> str:
    """Build a human-readable summary string from issues and check results."""
    error_count = sum(1 for i in issues if i.severity == 'error')
    warning_count = sum(1 for i in issues if i.severity == 'warning')
    passed_count = sum(1 for c in checks_run if c.passed)
    total_checks = len(checks_run)

    parts: list[str] = []
    if error_count == 0 and warning_count == 0 and passed_count == total_checks:
        parts.append(f"All {total_checks} checks passed with no issues.")
    else:
        # Also reached when a check crashed or failed without producing an
        # issue: the summary must not claim a check passed when checks_run
        # records it as failed.
        parts.append(f"{passed_count}/{total_checks} checks passed.")
        if error_count:
            parts.append(f"{error_count} error{'s' if error_count != 1 else ''}.")
        if warning_count:
            parts.append(f"{warning_count} warning{'s' if warning_count != 1 else ''}.")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Code Validation Orchestrator
# ---------------------------------------------------------------------------


def contained_modified_files(paths: list[str], project_path: str) -> list[str]:
    """Keep only scraped paths that name a file inside the project.

    The list comes from ``[tool] Editing <token>`` lines in kiro-cli output,
    which whoever steers the agent controls. A token starting with ``-``
    became a ``tsc`` option, and an absolute or ``..`` path made the checks
    read a host file (pathlib drops the base for an absolute right operand).
    """
    root = Path(project_path)
    kept = []
    for raw in paths:
        # ':' covers Windows drive paths (C:/x) on every host; kiro_parse
        # already strips `:line` suffixes, so a real project path has none.
        if not isinstance(raw, str) or not raw or raw.startswith('-') or '\0' in raw or ':' in raw:
            continue
        rel = Path(raw.replace('\\', '/'))
        if rel.is_absolute() or rel.drive or '..' in rel.parts:
            continue
        if validate_unlinked_project_path(root / rel, root):
            kept.append(raw)
    return kept


def _crashed_check(check: str, t0: float) -> CheckResult:
    """The record for a check that raised: failed, and reached no result."""
    return CheckResult(
        check=check, passed=False, issue_count=0,
        duration_ms=(_time.monotonic() - t0) * 1000,
        not_checked=f'the {check} check stopped with an internal error',
    )


def run_code_validation(params: CriticParams) -> CriticVerdict:
    """Run the full 5-check diagnostic suite and return a structured verdict.

    This function is read-only — it never creates, modifies, or deletes files.
    Each check is wrapped in try/except so one failure doesn't block others.
    Always returns exactly 5 CheckResult entries.

    The status is ``'fail'`` when any error was found, else ``'incomplete'``
    when a check reached no result (no compiler, a crash), else ``'pass'``.

    There is no per-file ``tsc`` check: it ran ``npx tsc <files>`` outside
    the project, where npx downloads an unrelated package, and a file list
    makes tsc ignore the project's configuration anyway.
    """
    params = dataclasses.replace(
        params, modified_files=contained_modified_files(params.modified_files, params.project_path))
    issues: list[CriticIssue] = []
    checks_run: list[CheckResult] = []

    # CHECK 1: TypeScript Compilation via subprocess
    t0 = _time.monotonic()
    try:
        tsc_result = run_tsc_check(params.project_path, params.build_scope)
        tsc_errors = tsc_result.get('errors', [])
        tsc_passed = tsc_result.get('success', False)
        tsc_not_checked = None
        if not tsc_passed and not tsc_errors:
            # Not checked (no compiler, or it could not run), or failed without
            # naming a source error: not a pass, but nothing for a fix pass to
            # act on, so no issue is recorded and the verdict is incomplete.
            tsc_not_checked = tsc_result.get('reason') or 'the TypeScript check reached no result'
            logger.warning("tsc not checked: %s", tsc_not_checked)
        checks_run.append(CheckResult(
            check='tsc',
            passed=tsc_passed,
            issue_count=len(tsc_errors),
            duration_ms=(_time.monotonic() - t0) * 1000,
            not_checked=tsc_not_checked,
        ))
        for e in tsc_errors:
            issues.append(CriticIssue(
                file=e.get('file', ''),
                line=e.get('line'),
                severity='error',
                category='typescript',
                message=e.get('message', ''),
                suggested_fix=None,
            ))
    except Exception:
        logger.exception("tsc check failed unexpectedly")
        checks_run.append(_crashed_check('tsc', t0))

    # CHECK 2: Import/Export Consistency
    t0 = _time.monotonic()
    try:
        ie_issues = check_import_export_consistency(
            params.modified_files, params.project_path,
        )
        checks_run.append(CheckResult(
            check='import-export',
            passed=len(ie_issues) == 0,
            issue_count=len(ie_issues),
            duration_ms=(_time.monotonic() - t0) * 1000,
        ))
        issues.extend(ie_issues)
    except Exception:
        logger.exception("import/export check failed unexpectedly")
        checks_run.append(_crashed_check('import-export', t0))

    # CHECK 3: Route Definition Validation
    t0 = _time.monotonic()
    try:
        route_files = [
            f for f in params.modified_files
            if 'route' in f.lower() or 'router' in f.lower() or 'App.tsx' in f
        ]
        route_issues = (
            validate_route_definitions(route_files, params.project_path)
            if route_files else []
        )
        checks_run.append(CheckResult(
            check='routes',
            passed=len(route_issues) == 0,
            issue_count=len(route_issues),
            duration_ms=(_time.monotonic() - t0) * 1000,
        ))
        issues.extend(route_issues)
    except Exception:
        logger.exception("route validation check failed unexpectedly")
        checks_run.append(_crashed_check('routes', t0))

    # CHECK 4: Mock Data Shape Validation
    t0 = _time.monotonic()
    try:
        mock_files = [
            f for f in params.modified_files
            if 'mock' in f.lower() or 'data' in f.lower() or 'fixture' in f.lower()
        ]
        mock_issues = (
            validate_mock_data_shapes(mock_files, params.project_path)
            if mock_files else []
        )
        checks_run.append(CheckResult(
            check='mock-data',
            passed=len(mock_issues) == 0,
            issue_count=len(mock_issues),
            duration_ms=(_time.monotonic() - t0) * 1000,
        ))
        issues.extend(mock_issues)
    except Exception:
        logger.exception("mock data shape check failed unexpectedly")
        checks_run.append(_crashed_check('mock-data', t0))

    # CHECK 5: Stub/Empty Handler Detection
    t0 = _time.monotonic()
    try:
        tsx_files = [
            f for f in params.modified_files
            if f.endswith('.tsx') or f.endswith('.ts')
        ]
        stub_issues = (
            detect_stub_handlers(tsx_files, params.project_path)
            if tsx_files else []
        )
        checks_run.append(CheckResult(
            check='stub-handlers',
            passed=len(stub_issues) == 0,
            issue_count=len(stub_issues),
            duration_ms=(_time.monotonic() - t0) * 1000,
        ))
        issues.extend(stub_issues)
    except Exception:
        logger.exception("stub handler check failed unexpectedly")
        checks_run.append(_crashed_check('stub-handlers', t0))

    # Deduplicate (checks may report the same error)
    deduped = deduplicate_issues(issues)
    if any(i.severity == 'error' for i in deduped):
        status = 'fail'
    elif any(c.not_checked for c in checks_run):
        status = 'incomplete'
    else:
        status = 'pass'

    return CriticVerdict(
        status=status,
        issues=deduped,
        summary=_build_summary(deduped, checks_run),
        checks_run=checks_run,
        timestamp=datetime.now(UTC).isoformat(),
        iteration_number=params.iteration,
    )


# ---------------------------------------------------------------------------
# Reflection Loop Orchestrator
# ---------------------------------------------------------------------------


def run_reflection_loop(
    project_path: str,
    build_scope: str,
    modified_files: list[str],
    max_iterations: int,
    app_state,
    model: str = '',
    settings: dict | None = None,
    resume_id: str | None = None,
    owns_project: Callable[[], bool] | None = None,
) -> Generator[str, None, None]:
    """Yield SSE-formatted strings for the generate → validate → fix loop.

    ``settings`` (see settings_service) selects model/effort/agent/tool trust
    for the fix passes; ``model`` is the legacy single-field override.
    ``resume_id`` is the project's conversation (see kiro_thread): the fix
    passes continue it so Kiro knows what it just wrote. Without one, each
    pass runs in a conversation of its own.

    ``owns_project`` (a first build passes one) is asked before every
    validation and every fix pass. Validation runs the project's own
    compiler and a fix pass runs Kiro in the folder, so once it returns
    False (the folder was removed or replaced) the loop stops without either,
    and the caller's own ownership check reports why.

    Integrates into the existing build_project_stream / chat_with_project
    generator pattern. Each yield is ``f"data: {json.dumps(event)}\\n\\n"``.

    The loop runs at most *max_iterations* fix passes.  It exits early when:
    - The validator returns "pass"
    - The validator returns "incomplete": no error to fix, but a check (such
      as a missing project compiler) reached no result. No fix pass runs and
      the event says "Validation incomplete", never "Validation passed".
    - A fix attempt introduces more issues than the previous iteration
    - An unhandled exception occurs (graceful degradation)

    If *modified_files* is empty the loop is skipped entirely.
    """
    # Deferred on purpose: kiro_integration imports this package at call time
    # (cycle), and the suites monkeypatch kiro_integration.run_kiro_stream and
    # kiro_integration.parse_kiro_output.
    from kiro_integration import parse_kiro_output, run_kiro_stream

    # Skip if nothing was modified during generation
    if not modified_files:
        return

    try:
        tracker = ModifiedFileTracker(modified_files)
        previous_verdict: CriticVerdict | None = None

        yield sse_event({"status": "reflecting", "message": "Validating generated code..."})

        for iteration in range(1, max_iterations + 2):
            # STEP 1: Run the diagnostic suite
            params = CriticParams(
                modified_files=tracker.get_modified_files(),
                project_path=project_path,
                build_scope=build_scope,
                iteration=iteration,
                previous_verdict=(
                    verdict_to_dict(previous_verdict) if previous_verdict else None
                ),
            )
            if owns_project is not None and not owns_project():
                logger.warning("The project changed during reflection; stopping before validation")
                return
            verdict = run_code_validation(params)

            # STEP 2: Pass → done
            if verdict.status == "pass":
                yield sse_event({
                    "status": "reflecting",
                    "message": "Validation passed",
                    "iteration": iteration,
                })
                return

            # STEP 2b: Incomplete → done, with no fix pass: nothing was found
            # to repair, but validation did not finish either.
            if verdict.status == "incomplete":
                reasons = [c.not_checked for c in verdict.checks_run if c.not_checked]
                yield sse_event({
                    "status": "reflecting",
                    "message": "Validation incomplete: " + (
                        "; ".join(reasons) or "a check reached no result"),
                    "iteration": iteration,
                })
                return

            # STEP 3: Max iterations exhausted → graceful degradation
            if iteration > max_iterations:
                logger.warning(
                    "Critic still failing after %d fix attempts, proceeding",
                    max_iterations,
                )
                yield sse_event({
                    "status": "reflecting",
                    "message": (
                        f"{len(verdict.issues)} issues remain after "
                        f"{max_iterations} fix attempts, proceeding"
                    ),
                    "iteration": iteration,
                    "totalIssues": len(verdict.issues),
                })
                return

            # STEP 4: Monotonic progress check
            if (
                previous_verdict is not None
                and len(verdict.issues) > len(previous_verdict.issues)
            ):
                logger.warning(
                    "Fix attempt introduced more issues than it resolved, stopping"
                )
                yield sse_event({
                    "status": "reflecting",
                    "message": (
                        "Fix attempt introduced new issues, "
                        "proceeding with best result"
                    ),
                    "iteration": iteration,
                    "totalIssues": len(verdict.issues),
                })
                return

            # STEP 5: Build fix prompt, invoke LLM in the project's conversation
            if owns_project is not None and not owns_project():
                logger.warning("The project changed during reflection; stopping before a fix pass")
                return
            yield sse_event({
                "status": "reflecting",
                "message": (
                    f"Found {len(verdict.issues)} issues, "
                    f"fixing (attempt {iteration} of {max_iterations})..."
                ),
                "iteration": iteration,
                "totalIssues": len(verdict.issues),
            })

            fix_prompt = build_fix_prompt(verdict_to_dict(verdict), iteration)

            # Reset tracker so we only track files touched by the fix pass
            tracker.reset()

            for line in run_kiro_stream(
                fix_prompt, project_path, app_state, resume_id=resume_id, model=model,
                settings=settings,
            ):
                parsed = parse_kiro_output(line)
                if parsed:
                    if parsed.get("type") in ("file_write", "file_edit"):
                        tracker.track(
                            parsed.get("path", parsed.get("file", ""))
                        )
                    yield sse_event(parsed)

            previous_verdict = verdict

    except Exception:
        logger.exception("Reflection loop failed unexpectedly, proceeding")
        yield sse_event({
            "status": "reflecting",
            "message": "Validation encountered an error, proceeding",
        })
