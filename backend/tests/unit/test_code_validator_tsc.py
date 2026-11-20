# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for run_tsc_check() and _parse_tsc_output() in code_validator/tsc.py."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock


# Ensure backend is on the path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from code_validator.models import CriticIssue
from code_validator.tsc import _parse_tsc_output, run_tsc_check, get_diagnostics_batch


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

class TestRunTscCheck:
    @patch('code_validator.tsc.subprocess.run')
    def test_npm_not_found_returns_error(self, mock_run):
        with patch('platform_utils.find_npm_executable', return_value=None):
            result = run_tsc_check('/project', 'ui-only')
        assert result['success'] is False
        assert len(result['errors']) == 1
        assert 'npm not found' in result['errors'][0]['message']
        mock_run.assert_not_called()

    @patch('code_validator.tsc.subprocess.run')
    def test_tsc_passes(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='/usr/local/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = run_tsc_check('/project', 'ui-only')
        assert result == {'success': True, 'errors': []}
        # Verify npx was called with correct args
        call_args = mock_run.call_args
        assert call_args[0][0] == ['/usr/local/bin/npx', 'tsc', '--noEmit']
        assert call_args[1]['cwd'] == '/project'
        assert call_args[1]['timeout'] == 60

    @patch('code_validator.tsc.subprocess.run')
    def test_tsc_fails_with_errors(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout="src/App.tsx(3,1): error TS2304: Cannot find name 'foo'\n",
            stderr='',
        )
        with patch('platform_utils.find_npm_executable', return_value='/usr/local/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = run_tsc_check('/project', 'ui-only')
        assert result['success'] is False
        assert len(result['errors']) == 1
        assert result['errors'][0]['file'] == 'src/App.tsx'
        assert result['errors'][0]['line'] == 3

    @patch('code_validator.tsc.subprocess.run')
    def test_cwd_ui_only(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                run_tsc_check('/my/project', 'ui-only')
        assert mock_run.call_args[1]['cwd'] == '/my/project'

    @patch('code_validator.tsc.subprocess.run')
    def test_unknown_build_scope_defaults_to_project_root(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                run_tsc_check('/my/project', 'unknown-scope')
        assert mock_run.call_args[1]['cwd'] == '/my/project'

    @patch('code_validator.tsc.subprocess.run', side_effect=subprocess.TimeoutExpired(cmd='tsc', timeout=60))
    def test_timeout_returns_error(self, mock_run):
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = run_tsc_check('/project', 'ui-only')
        assert result['success'] is False
        assert 'timed out' in result['errors'][0]['message']

    @patch('code_validator.tsc.subprocess.run', side_effect=FileNotFoundError)
    def test_file_not_found_returns_error(self, mock_run):
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = run_tsc_check('/project', 'ui-only')
        assert result['success'] is False
        assert 'not available' in result['errors'][0]['message']

    @patch('code_validator.tsc.subprocess.run')
    def test_windows_uses_npx_cmd(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='C:\\Program Files\\nodejs\\npm.cmd'):
            with patch('platform_utils.IS_WINDOWS', True):
                run_tsc_check('/project', 'ui-only')
        call_args = mock_run.call_args[0][0]
        assert call_args[0].endswith('npx.cmd')


# ---------------------------------------------------------------------------
# Imports for get_diagnostics_batch tests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# get_diagnostics_batch tests
# ---------------------------------------------------------------------------

class TestGetDiagnosticsBatch:
    def test_empty_file_list_returns_empty(self):
        result = get_diagnostics_batch([])
        assert result == []

    @patch('code_validator.tsc.subprocess.run')
    def test_npm_not_found_returns_empty(self, mock_run):
        with patch('platform_utils.find_npm_executable', return_value=None):
            result = get_diagnostics_batch(['src/App.tsx'])
        assert result == []
        mock_run.assert_not_called()

    @patch('code_validator.tsc.subprocess.run')
    def test_clean_files_return_empty(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = get_diagnostics_batch(['src/App.tsx'], '/project')
        assert result == []

    @patch('code_validator.tsc.subprocess.run')
    def test_returns_critic_issues_on_errors(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout="src/App.tsx(3,1): error TS2304: Cannot find name 'foo'\n",
            stderr='',
        )
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = get_diagnostics_batch(['src/App.tsx'], '/project')
        assert len(result) == 1
        assert isinstance(result[0], CriticIssue)
        assert result[0].file == 'src/App.tsx'
        assert result[0].line == 3
        assert result[0].severity == 'error'
        assert result[0].category == 'diagnostic'
        assert 'TS2304' in result[0].message

    @patch('code_validator.tsc.subprocess.run')
    def test_multiple_files_passed_to_tsc(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        files = ['src/A.tsx', 'src/B.tsx', 'src/C.tsx']
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                get_diagnostics_batch(files, '/project')
        cmd = mock_run.call_args[0][0]
        # Files should be appended to the tsc command
        assert cmd[-3:] == files

    @patch('code_validator.tsc.subprocess.run')
    def test_uses_correct_timeout(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                get_diagnostics_batch(['src/App.tsx'], '/project')
        assert mock_run.call_args[1]['timeout'] == 10

    @patch('code_validator.tsc.subprocess.run',
           side_effect=subprocess.TimeoutExpired(cmd='tsc', timeout=10))
    def test_timeout_returns_empty_and_logs(self, mock_run):
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = get_diagnostics_batch(['src/App.tsx'], '/project')
        assert result == []

    @patch('code_validator.tsc.subprocess.run', side_effect=FileNotFoundError)
    def test_file_not_found_returns_empty(self, mock_run):
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = get_diagnostics_batch(['src/App.tsx'], '/project')
        assert result == []

    @patch('code_validator.tsc.subprocess.run', side_effect=OSError("disk error"))
    def test_os_error_returns_empty(self, mock_run):
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = get_diagnostics_batch(['src/App.tsx'], '/project')
        assert result == []

    @patch('code_validator.tsc.subprocess.run')
    def test_uses_project_path_as_cwd(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                get_diagnostics_batch(['src/App.tsx'], '/my/project')
        assert mock_run.call_args[1]['cwd'] == '/my/project'

    @patch('code_validator.tsc.subprocess.run')
    def test_empty_project_path_uses_none_cwd(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                get_diagnostics_batch(['src/App.tsx'])
        assert mock_run.call_args[1]['cwd'] is None

    @patch('code_validator.tsc.subprocess.run')
    def test_windows_uses_npx_cmd(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout='', stderr='')
        with patch('platform_utils.find_npm_executable', return_value='C:\\nodejs\\npm.cmd'):
            with patch('platform_utils.IS_WINDOWS', True):
                get_diagnostics_batch(['src/App.tsx'], '/project')
        cmd = mock_run.call_args[0][0]
        assert cmd[0].endswith('npx.cmd')

    @patch('code_validator.tsc.subprocess.run')
    def test_multiple_errors_across_files(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout=(
                "src/A.tsx(1,1): error TS1234: Error in A\n"
                "src/B.tsx(5,2): error TS5678: Error in B\n"
            ),
            stderr='',
        )
        with patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
            with patch('platform_utils.IS_WINDOWS', False):
                result = get_diagnostics_batch(['src/A.tsx', 'src/B.tsx'], '/project')
        assert len(result) == 2
        assert result[0].file == 'src/A.tsx'
        assert result[1].file == 'src/B.tsx'
        assert all(i.category == 'diagnostic' for i in result)
