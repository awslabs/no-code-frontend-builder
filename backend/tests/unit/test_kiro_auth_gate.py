# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the public Kiro CLI authentication boundary."""

import subprocess
from unittest.mock import patch

import app
import kiro_cli


def setup_function():
    kiro_cli._kiro_auth_cache['result'] = None
    kiro_cli._kiro_auth_cache['at'] = 0


def test_check_kiro_auth_reports_signed_in():
    result = subprocess.CompletedProcess(
        args=['kiro-cli', 'whoami'],
        returncode=0,
        stdout='signed-in-user\n',
        stderr='',
    )
    with patch('kiro_cli.build_kiro_command', return_value=(['kiro-cli', 'whoami'], False)), \
         patch('kiro_cli.subprocess.run', return_value=result):
        status = kiro_cli.check_kiro_auth()

    assert status == {
        'installed': True,
        'logged_in': True,
        'detail': 'signed-in-user',
    }


def test_check_kiro_auth_distinguishes_signed_out_from_missing():
    signed_out = subprocess.CompletedProcess(
        args=['kiro-cli', 'whoami'],
        returncode=1,
        stdout='',
        stderr='not logged in',
    )
    missing = subprocess.CompletedProcess(
        args=['kiro-cli', 'whoami'],
        returncode=127,
        stdout='',
        stderr='kiro-cli: command not found',
    )

    with patch('kiro_cli.build_kiro_command', return_value=(['kiro-cli', 'whoami'], False)), \
         patch('kiro_cli.subprocess.run', side_effect=[signed_out, missing]):
        signed_out_status = kiro_cli.check_kiro_auth()
        missing_status = kiro_cli.check_kiro_auth()

    assert signed_out_status['installed'] is True
    assert signed_out_status['logged_in'] is False
    assert missing_status['installed'] is False
    assert missing_status['logged_in'] is False


def test_check_kiro_auth_handles_timeout():
    with patch('kiro_cli.build_kiro_command', return_value=(['kiro-cli', 'whoami'], False)), \
         patch('kiro_cli.subprocess.run', side_effect=subprocess.TimeoutExpired('whoami', 15)):
        status = kiro_cli.check_kiro_auth()

    assert status['installed'] is True
    assert status['logged_in'] is False
    assert 'timed out' in status['detail']


def test_check_kiro_auth_keeps_launch_error_text_out_of_the_response():
    """A launch failure's text names local paths; the response carries a
    fixed detail and the exception goes to the log."""
    missing = FileNotFoundError(2, 'No such file or directory', '/Users/someone/.local/bin/kiro-cli')
    denied = PermissionError(13, 'Permission denied', '/Users/someone/.local/bin/kiro-cli')
    with patch('kiro_cli.build_kiro_command', return_value=(['kiro-cli', 'whoami'], False)), \
         patch('kiro_cli.subprocess.run', side_effect=[missing, denied]):
        missing_status = kiro_cli.check_kiro_auth()
        denied_status = kiro_cli.check_kiro_auth()

    assert missing_status == {'installed': False, 'logged_in': False, 'detail': 'kiro-cli was not found'}
    assert denied_status == {'installed': False, 'logged_in': False, 'detail': 'kiro-cli whoami could not run'}


def test_auth_gate_allows_signed_in_requests():
    with patch('app.kiro_cli.check_kiro_auth', return_value={
        'installed': True,
        'logged_in': True,
        'detail': '',
    }):
        assert app._kiro_auth_gate() is None


def test_auth_gate_returns_actionable_signed_out_error():
    with patch('app.kiro_cli.check_kiro_auth', return_value={
        'installed': True,
        'logged_in': False,
        'detail': '',
    }):
        gate = app._kiro_auth_gate()

    event = ''.join(gate())
    assert 'Kiro CLI is not signed in' in event
    assert 'kiro_auth' in event
    assert 'kiro-cli login' in event


def test_auth_gate_returns_actionable_missing_cli_error():
    with patch('app.kiro_cli.check_kiro_auth', return_value={
        'installed': False,
        'logged_in': False,
        'detail': '',
    }):
        gate = app._kiro_auth_gate()

    event = ''.join(gate())
    assert 'Kiro CLI was not found' in event
    assert 'Install kiro-cli' in event
