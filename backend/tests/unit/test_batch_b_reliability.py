# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Batch B reliability fixes: noise-filter anchoring, kiro exit handling,
early stream-close cleanup, and .env variant exclusion."""

import sys
import time
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import pytest

import kiro_cli
from kiro_integration import parse_kiro_output, run_kiro_stream
from project_files import is_excluded


class TestNoiseFilterAnchoring:
    def test_real_content_with_everyday_words_passes(self):
        for line in (
            'I added a new button to the header.',
            'The form is trusted by the validation layer.',
            'Error: the widget name you chose already exists.',
            'Time tracking is shown on the dashboard.',
            'You need a confirmation dialog before deleting.',
        ):
            parsed = parse_kiro_output(line)
            assert parsed and parsed.get('text'), line

    def test_cli_noise_still_filtered(self):
        for line in (
            'Model: claude-sonnet-4',
            '/model to change the model',
            'All tools are now trusted (!)',
            'npm fund for details',
            'added 57 packages, and audited 200 packages in 3s',
            'Welcome to Kiro CLI',
        ):
            assert parse_kiro_output(line) is None, line


class TestRunKiroStreamLifecycle:
    @pytest.mark.parametrize(
        ('cancel', 'tree_stops_launcher', 'expected'),
        [(True, True, ['tree']), (True, False, ['tree', 'terminate']), (False, False, [])],
    )
    def test_windows_wsl_tree_is_stopped_before_launcher(self, monkeypatch, tmp_path,
                                                         cancel, tree_stops_launcher, expected):
        import process_manager

        events = []
        proc = Mock(stdout=StringIO('working\n'), returncode=None)
        proc.poll.side_effect = lambda: proc.returncode
        proc.wait.side_effect = lambda **_: setattr(proc, 'returncode', 0)
        proc.terminate.side_effect = lambda: events.append('terminate')

        def stop_tree(owned):
            assert owned is proc and owned.poll() is None
            events.append('tree')
            if tree_stops_launcher:
                proc.returncode = -1

        monkeypatch.setattr(kiro_cli, 'IS_WINDOWS', True)
        monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
        monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', lambda: '')
        monkeypatch.setattr(kiro_cli, 'ensure_project_agent', lambda *a, **kw: None)
        monkeypatch.setattr(kiro_cli, 'build_kiro_command', lambda *a, **kw: (['wsl.exe'], False))
        monkeypatch.setattr(kiro_cli.subprocess, 'Popen', lambda *a, **kw: proc)
        monkeypatch.setattr(process_manager, 'kill_process_tree', stop_tree)
        gen = run_kiro_stream('prompt', str(tmp_path))
        assert next(gen) == 'working'
        if cancel:
            gen.close()
        else:
            assert list(gen) == []
        assert events == expected

    def test_exit_info_reports_nonzero_code(self, monkeypatch, tmp_path):
        monkeypatch.setattr(kiro_cli, 'build_kiro_command',
                            lambda args, cwd=None: ([sys.executable, '-c', 'print("hi"); raise SystemExit(3)'], None))
        monkeypatch.setattr(kiro_cli, 'ensure_project_agent', lambda *a, **k: None, raising=False)
        info: dict = {}
        lines = list(run_kiro_stream('prompt', str(tmp_path), exit_info=info))
        assert 'hi' in lines
        assert info['code'] == 3

    def test_early_close_kills_child(self, monkeypatch, tmp_path):
        pid_file = tmp_path / 'pid.txt'
        prog = (
            "import os,sys,time\n"
            f"open({str(pid_file)!r},'w').write(str(os.getpid()))\n"
            "print('line1', flush=True)\n"
            "time.sleep(60)\n"
        )
        monkeypatch.setattr(kiro_cli, 'build_kiro_command',
                            lambda args, cwd=None: ([sys.executable, '-u', '-c', prog], None))
        import tempfile
        monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
        gen = run_kiro_stream('prompt', str(tmp_path))
        first = next(gen)
        assert first == 'line1'
        gen.close()  # simulates the SSE client disconnecting
        deadline = time.time() + 5
        pid = int(pid_file.read_text())
        while time.time() < deadline:
            try:
                import os
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            raise AssertionError('child kiro process survived generator close')
        # per-run prompt temp file cleaned up too
        assert not list(tmp_path.glob('ncfb-kiro-prompt-*'))


class TestEnvVariantExclusion:
    def test_env_variants_excluded(self):
        for p in ('.env', '.env.local', '.env.production', 'src/.env.development'):
            assert is_excluded(Path(p)), p

    def test_similar_names_not_excluded(self):
        for p in ('environment.ts', 'src/env.ts', 'envelope.tsx'):
            assert not is_excluded(Path(p)), p
