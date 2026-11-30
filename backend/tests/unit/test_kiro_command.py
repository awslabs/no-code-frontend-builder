# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for structured Kiro CLI process invocation."""

import subprocess
from unittest.mock import patch

import kiro_cli


def test_non_wsl_kiro_command_uses_an_argument_array(monkeypatch):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/usr/local/bin/kiro-cli')

    command, shell = kiro_cli.build_kiro_command(['chat', '--model', 'safe-model'])

    assert command == ['/usr/local/bin/kiro-cli', 'chat', '--model', 'safe-model']
    assert shell is False


def test_wsl_kiro_command_uses_stdin_without_a_shell_pipe(monkeypatch):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/home/user/.local/bin/kiro-cli')
    monkeypatch.setattr(kiro_cli, 'windows_to_wsl_path', lambda value: '/mnt/c/project')

    command, shell = kiro_cli.build_kiro_command(['chat', '--no-interactive'], cwd='C:\\project')

    # bash is started by wsl.exe itself, with a fixed script; the folder, the
    # executable and its arguments follow as separate argv elements.
    assert command[:4] == ['wsl.exe', '--exec', 'bash', '-lc']
    assert command[5:] == [kiro_cli._WSL_SCRIPT_NAME, '/mnt/c/project',
                           '/home/user/.local/bin/kiro-cli', 'chat', '--no-interactive']
    assert 'cat ' not in command[4]
    assert shell is False


def test_kiro_auth_check_executes_without_a_shell(monkeypatch):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/usr/local/bin/kiro-cli')
    kiro_cli._kiro_auth_cache['result'] = None
    kiro_cli._kiro_auth_cache['at'] = 0
    completed = subprocess.CompletedProcess(
        args=['kiro-cli', 'whoami'],
        returncode=0,
        stdout='signed-in-user\n',
        stderr='',
    )

    with patch('kiro_cli.subprocess.run', return_value=completed) as run:
        assert kiro_cli.check_kiro_auth()['logged_in'] is True

    assert run.call_args.kwargs['shell'] is False


def test_capture_session_model_reads_last_model_id(tmp_path, monkeypatch):
    """The real model id is the last "modelId" in the newest session jsonl
    touched during the run."""
    sessions = tmp_path / 'sessions' / 'cli'
    sessions.mkdir(parents=True)
    (sessions / 's1.jsonl').write_text(
        '{"modelId":"claude-opus-4.8"}\n{"modelId":"claude-opus-4.8"}\n', encoding='utf-8')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, '_kiro_sessions_dir', lambda: sessions)

    assert kiro_cli._capture_session_model(0) == 'claude-opus-4.8'


def test_capture_session_model_none_when_nothing_recent(tmp_path, monkeypatch):
    sessions = tmp_path / 'sessions' / 'cli'
    sessions.mkdir(parents=True)
    (sessions / 's1.jsonl').write_text('{"modelId":"claude-opus-4.8"}\n', encoding='utf-8')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, '_kiro_sessions_dir', lambda: sessions)

    # A start time in the far future means no session was touched during the run.
    import time
    assert kiro_cli._capture_session_model(time.time() + 10_000) is None


def test_capture_session_model_none_under_wsl(tmp_path, monkeypatch):
    """On Windows the session log is Linux-side; capture is skipped."""
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    assert kiro_cli._capture_session_model(0) is None
