# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for run_tsc_check() and _parse_tsc_output() in code_validator/tsc.py.

run_tsc_check runs only the project's installed compiler
(``<project>/node_modules/.bin/tsc``) with the arguments it always used. It
never builds an npx command: ``npx tsc`` without a local TypeScript downloads
and runs an unrelated registry package.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest


# Ensure backend is on the path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from code_validator import reflection
from code_validator.models import CriticParams
from code_validator.tsc import _parse_tsc_output, run_tsc_check


# ---------------------------------------------------------------------------
# _parse_tsc_output tests
# ---------------------------------------------------------------------------

class TestParseTscOutput:
    def test_standard_error_line(self):
        output = "src/App.tsx(5,10): error TS2305: Module '\"./UserCard\"' has no exported member 'UserCard'."
        result = _parse_tsc_output(output)
        assert len(result) == 1
        assert result[0]['file'] == 'src/App.tsx'
        assert result[0]['line'] == 5
        assert "TS2305" in result[0]['message']

    def test_multiple_errors(self):
        output = (
            "src/App.tsx(5,10): error TS2305: Missing export\n"
            "src/index.ts(12,3): error TS2307: Cannot find module './missing'\n"
        )
        result = _parse_tsc_output(output)
        assert len(result) == 2
        assert result[0]['file'] == 'src/App.tsx'
        assert result[0]['line'] == 5
        assert result[1]['file'] == 'src/index.ts'
        assert result[1]['line'] == 12

    def test_empty_output(self):
        assert _parse_tsc_output("") == []

    def test_non_matching_lines_ignored(self):
        output = "Some random info line\nAnother line without error format\n"
        assert _parse_tsc_output(output) == []

    def test_mixed_matching_and_non_matching(self):
        output = (
            "Version 5.0.0\n"
            "src/Foo.tsx(1,1): error TS1234: Something broke\n"
            "\n"
            "Found 1 error.\n"
        )
        result = _parse_tsc_output(output)
        assert len(result) == 1
        assert result[0]['file'] == 'src/Foo.tsx'
        assert result[0]['line'] == 1

    def test_windows_style_path(self):
        output = "src\\components\\Button.tsx(10,5): error TS2322: Type mismatch"
        result = _parse_tsc_output(output)
        assert len(result) == 1
        assert result[0]['file'] == 'src\\components\\Button.tsx'
        assert result[0]['line'] == 10


# ---------------------------------------------------------------------------
# run_tsc_check tests
# ---------------------------------------------------------------------------

def _install_tsc(root: Path, windows: bool = False) -> Path:
    """Lay out node_modules like npm does and return the .bin entry."""
    bin_dir = root / 'node_modules' / '.bin'
    bin_dir.mkdir(parents=True)
    if windows:
        tsc = bin_dir / 'tsc.cmd'
        tsc.write_text('@echo off\r\n', encoding='utf-8')
        return tsc
    real = root / 'node_modules' / 'typescript' / 'bin' / 'tsc'
    real.parent.mkdir(parents=True)
    real.write_text('#!/bin/sh\n', encoding='utf-8')
    tsc = bin_dir / 'tsc'
    tsc.symlink_to(Path('..') / 'typescript' / 'bin' / 'tsc')
    return tsc


def _argvs(mock_run) -> list[list[str]]:
    return [call.args[0] for call in mock_run.call_args_list]


class TestRunTscCheck:
    @patch('code_validator.tsc.subprocess.run')
    def test_missing_compiler_is_not_checked_and_never_a_pass(self, mock_run, tmp_path):
        # npm is on the machine, but the project has no TypeScript: the old
        # code ran `npx tsc` here, which fetched a package from the registry.
        with patch('platform_utils.find_npm_executable', return_value='/usr/local/bin/npm'):
            result = run_tsc_check(str(tmp_path), 'ui-only')
        assert result['success'] is False
        assert result['checked'] is False
        assert result['errors'] == []
        assert result['reason'] == "the project's TypeScript compiler was not found"
        mock_run.assert_not_called()

    @patch('code_validator.tsc.subprocess.run')
    def test_no_project_path_is_not_checked(self, mock_run):
        result = run_tsc_check('', 'ui-only')
        assert (result['success'], result['checked']) == (False, False)
        mock_run.assert_not_called()

    @patch('code_validator.tsc.subprocess.run')
    def test_present_compiler_is_used_with_the_same_arguments(self, mock_run, tmp_path):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        tsc = _install_tsc(tmp_path)
        with patch('platform_utils.IS_WINDOWS', False):
            result = run_tsc_check(str(tmp_path), 'ui-only')
        assert result == {'success': True, 'errors': []}
        call_args = mock_run.call_args
        assert call_args[0][0] == [str(tsc), '--noEmit']
        assert call_args[1]['cwd'] == str(tmp_path)
        assert call_args[1]['timeout'] == 60

    @patch('code_validator.tsc.subprocess.run')
    def test_no_npx_argv_is_ever_built(self, mock_run, tmp_path):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        missing = tmp_path / 'missing'
        missing.mkdir()
        present = tmp_path / 'present'
        present.mkdir()
        _install_tsc(present)
        with patch('platform_utils.find_npm_executable', return_value='/usr/local/bin/npm'), \
             patch('platform_utils.IS_WINDOWS', False):
            run_tsc_check(str(missing), 'ui-only')
            run_tsc_check(str(present), 'ui-only')
        argvs = _argvs(mock_run)
        assert len(argvs) == 1
        assert not any('npx' in Path(arg).name for argv in argvs for arg in argv)

    @patch('code_validator.tsc.subprocess.run')
    def test_tsc_fails_with_errors(self, mock_run, tmp_path):
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout="src/App.tsx(3,1): error TS2304: Cannot find name 'foo'\n",
            stderr='',
        )
        _install_tsc(tmp_path)
        with patch('platform_utils.IS_WINDOWS', False):
            result = run_tsc_check(str(tmp_path), 'ui-only')
        assert result['success'] is False
        assert len(result['errors']) == 1
        assert result['errors'][0]['file'] == 'src/App.tsx'
        assert result['errors'][0]['line'] == 3

    @patch('code_validator.tsc.subprocess.run')
    def test_failure_without_a_source_error_has_no_issue_and_a_reason(self, mock_run, tmp_path):
        # A configuration error has no file(line,col): nothing to fix, and
        # not a pass.
        mock_run.return_value = MagicMock(
            returncode=2, stdout="error TS5083: Cannot read file 'tsconfig.app.json'.\n", stderr='')
        _install_tsc(tmp_path)
        with patch('platform_utils.IS_WINDOWS', False):
            result = run_tsc_check(str(tmp_path), 'ui-only')
        assert (result['success'], result['errors']) == (False, [])
        assert result['reason'] == ("the project's TypeScript compiler failed without "
                                    "reporting an error in a source file")

    @patch('code_validator.tsc.subprocess.run')
    def test_unknown_build_scope_defaults_to_project_root(self, mock_run, tmp_path):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        _install_tsc(tmp_path)
        with patch('platform_utils.IS_WINDOWS', False):
            run_tsc_check(str(tmp_path), 'unknown-scope')
        assert mock_run.call_args[1]['cwd'] == str(tmp_path)

    @patch('code_validator.tsc.subprocess.run', side_effect=subprocess.TimeoutExpired(cmd='tsc', timeout=60))
    def test_timeout_returns_error(self, mock_run, tmp_path):
        _install_tsc(tmp_path)
        with patch('platform_utils.IS_WINDOWS', False):
            result = run_tsc_check(str(tmp_path), 'ui-only')
        assert result['success'] is False
        assert 'timed out' in result['errors'][0]['message']

    @patch('code_validator.tsc.subprocess.run', side_effect=FileNotFoundError)
    def test_compiler_that_cannot_run_is_not_checked(self, mock_run, tmp_path):
        _install_tsc(tmp_path)
        with patch('platform_utils.IS_WINDOWS', False):
            result = run_tsc_check(str(tmp_path), 'ui-only')
        assert (result['success'], result['checked'], result['errors']) == (False, False, [])
        assert result['reason'] == "the project's TypeScript compiler could not run"

    @patch('code_validator.tsc.subprocess.run')
    def test_windows_uses_the_project_tsc_cmd(self, mock_run, tmp_path):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        tsc = _install_tsc(tmp_path, windows=True)
        with patch('platform_utils.IS_WINDOWS', True):
            run_tsc_check(str(tmp_path), 'ui-only')
        assert mock_run.call_args[0][0] == [str(tsc), '--noEmit']

    @patch('code_validator.tsc.subprocess.run')
    def test_compiler_link_leaving_the_project_is_not_used(self, mock_run, tmp_path):
        project = tmp_path / 'project'
        bin_dir = project / 'node_modules' / '.bin'
        bin_dir.mkdir(parents=True)
        outside = tmp_path / 'outside-tsc'
        outside.write_text('#!/bin/sh\n', encoding='utf-8')
        (bin_dir / 'tsc').symlink_to(outside)
        with patch('platform_utils.IS_WINDOWS', False):
            result = run_tsc_check(str(project), 'ui-only')
        assert result['checked'] is False
        mock_run.assert_not_called()


def _tree(root: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            st = path.lstat()
            out[str(path.relative_to(root))] = (st.st_size, st.st_mtime_ns)
    return out


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX shell stub compiler')
def test_real_process_validation_runs_the_project_compiler_and_writes_nothing(tmp_path):
    """Real subprocess: a stub compiler at node_modules/.bin/tsc reports one
    error. run_code_validation must run exactly that binary in the project
    root with ``--noEmit``, surface its error, and leave the tree unchanged."""
    project = tmp_path / 'project'
    (project / 'src').mkdir(parents=True)
    (project / 'src' / 'App.tsx').write_text('export default function App() { return null }\n',
                                             encoding='utf-8')
    (project / 'tsconfig.json').write_text('{"files": [], "references": []}\n', encoding='utf-8')
    record = tmp_path / 'argv.txt'  # outside the project
    tsc = _install_tsc(project)
    (project / 'node_modules' / 'typescript' / 'bin' / 'tsc').write_text(
        '#!/bin/sh\n'
        f'printf "%s\\n" "$PWD" "$@" > "{record}"\n'
        "echo \"src/App.tsx(1,1): error TS2322: Type 'x' is not assignable.\"\n"
        'exit 2\n', encoding='utf-8')
    os.chmod(project / 'node_modules' / 'typescript' / 'bin' / 'tsc', 0o755)
    before = _tree(project)

    with patch('platform_utils.IS_WINDOWS', False):
        verdict = reflection.run_code_validation(CriticParams(
            modified_files=['src/App.tsx'], project_path=str(project), build_scope='ui-only', iteration=1))

    lines = record.read_text(encoding='utf-8').splitlines()
    assert Path(lines[0]).resolve() == project.resolve()
    assert lines[1:] == ['--noEmit']
    assert tsc.exists()
    assert [c.check for c in verdict.checks_run][0] == 'tsc'
    assert verdict.checks_run[0].passed is False
    assert [(i.file, i.category) for i in verdict.issues if i.category == 'typescript'] == [
        ('src/App.tsx', 'typescript')]
    assert _tree(project) == before


def _reflect(project: Path) -> list[dict]:
    """Run the real validation and reflection loop; a fix pass is an error."""
    def no_fix_pass(*args, **kwargs):
        raise AssertionError('a fix pass ran')
    with patch('platform_utils.IS_WINDOWS', False), \
         patch('kiro_integration.run_kiro_stream', side_effect=no_fix_pass):
        lines = list(reflection.run_reflection_loop(
            project_path=str(project), build_scope='ui-only', modified_files=['src/App.tsx'],
            max_iterations=3, app_state=object(), settings={}))
    return [json.loads(line[len('data: '):]) for line in lines]


def _clean_project(root: Path) -> Path:
    project = root / 'project'
    (project / 'src').mkdir(parents=True)
    (project / 'src' / 'App.tsx').write_text('export default function App() { return null }\n',
                                             encoding='utf-8')
    return project


def test_missing_compiler_is_reported_incomplete_not_passed(tmp_path):
    """No ``node_modules/.bin/tsc`` and otherwise clean code: the aggregate
    verdict is 'incomplete' (not 'pass', not 'fail'), the stream says so,
    and no fix pass runs just because the compiler is unavailable."""
    project = _clean_project(tmp_path)

    with patch('platform_utils.IS_WINDOWS', False):
        verdict = reflection.run_code_validation(CriticParams(
            modified_files=['src/App.tsx'], project_path=str(project), build_scope='ui-only',
            iteration=1))
    events = _reflect(project)

    assert verdict.status == 'incomplete'
    assert verdict.issues == []
    assert [(c.check, c.passed, c.not_checked) for c in verdict.checks_run][0] == (
        'tsc', False, "the project's TypeScript compiler was not found")
    assert all(c.passed for c in verdict.checks_run[1:])
    assert events == [
        {'status': 'reflecting', 'message': 'Validating generated code...'},
        {'status': 'reflecting',
         'message': "Validation incomplete: the project's TypeScript compiler was not found",
         'iteration': 1},
    ]


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX shell stub compiler')
def test_compiler_failing_without_a_source_error_is_incomplete(tmp_path):
    """Real subprocess: the project compiler exits 2 with a configuration
    error and no file(line,col). Nothing is sent for repair and nothing
    claims a pass."""
    project = _clean_project(tmp_path)
    _install_tsc(project)
    real = project / 'node_modules' / 'typescript' / 'bin' / 'tsc'
    real.write_text('#!/bin/sh\n'
                    "echo \"error TS5083: Cannot read file 'tsconfig.app.json'.\"\n"
                    'exit 2\n', encoding='utf-8')
    os.chmod(real, 0o755)

    with patch('platform_utils.IS_WINDOWS', False):
        verdict = reflection.run_code_validation(CriticParams(
            modified_files=['src/App.tsx'], project_path=str(project), build_scope='ui-only',
            iteration=1))
    events = _reflect(project)

    assert (verdict.status, verdict.issues) == ('incomplete', [])
    assert verdict.checks_run[0].not_checked == (
        "the project's TypeScript compiler failed without reporting an error in a source file")
    assert events[-1] == {
        'status': 'reflecting',
        'message': ("Validation incomplete: the project's TypeScript compiler failed "
                    'without reporting an error in a source file'),
        'iteration': 1,
    }
