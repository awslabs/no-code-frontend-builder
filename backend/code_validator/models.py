# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data models for the Code Validator and the ModifiedFileTracker.

Shared by every diagnostic check and by the reflection loop; also the
home of ModifiedFileTracker, which kiro_integration uses directly.
"""

import dataclasses
from dataclasses import dataclass


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class CriticIssue:
    """A single issue found by the Code Validator."""

    file: str
    line: int | None           # None for file-level issues
    severity: str                 # 'error' | 'warning'
    category: str                 # 'typescript' | 'import-export' | 'route' | 'mock-data' | 'diagnostic' | 'stub-handler'
    message: str
    suggested_fix: str | None = None


@dataclass
class CheckResult:
    """Result record for one of the 6 diagnostic checks."""

    check: str                    # 'tsc' | 'diagnostics' | 'import-export' | 'routes' | 'mock-data' | 'stub-handlers'
    passed: bool
    issue_count: int
    duration_ms: float            # milliseconds


@dataclass
class CriticVerdict:
    """Structured validation result returned by run_code_validation."""

    status: str                   # 'pass' | 'fail'
    issues: list[CriticIssue]
    summary: str
    checks_run: list[CheckResult]
    timestamp: str                # ISO-8601
    iteration_number: int


@dataclass
class CriticParams:
    """Input parameters for run_code_validation."""

    modified_files: list[str]
    project_path: str
    build_scope: str              # retained for prompt compatibility; OSS v1 is UI-only
    iteration: int
    previous_verdict: dict | None = None


def verdict_to_dict(verdict: CriticVerdict) -> dict:
    """Serialize a CriticVerdict to a plain dict (for JSON / SSE)."""
    return dataclasses.asdict(verdict)


# ---------------------------------------------------------------------------
# ModifiedFileTracker
# ---------------------------------------------------------------------------

class ModifiedFileTracker:
    """Tracks file paths from parse_kiro_output file_write / file_edit events.

    Deduplicates automatically via an internal set.
    """

    def __init__(self, initial_files: list[str] | None = None):
        self._files: set[str] = set(initial_files or [])

    def track(self, filepath: str) -> None:
        """Add a filepath to the tracked set."""
        self._files.add(filepath)

    def get_modified_files(self) -> list[str]:
        """Return the unique list of tracked file paths."""
        return list(self._files)

    def reset(self) -> None:
        """Clear all tracked paths."""
        self._files.clear()
