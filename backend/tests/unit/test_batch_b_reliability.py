# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Batch B reliability fixes: noise-filter anchoring, kiro exit handling,
early stream-close cleanup, and .env variant exclusion."""

import sys
import time
from pathlib import Path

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
