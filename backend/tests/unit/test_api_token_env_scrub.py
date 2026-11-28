# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The per-launch API token must not reach any child process.

config.py reads NO_CODE_FRONTEND_BUILDER_API_TOKEN once and removes it from
os.environ, so kiro-cli, npm and project dev servers (which run agent-authored
or imported code) cannot read it from an inherited environment. Run in a fresh
interpreter so the import-time behaviour is exercised for real.
"""
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]

_PROBE = r'''
import os, subprocess, sys
import config
assert config.API_TOKEN == "probe-secret", config.API_TOKEN
assert "NO_CODE_FRONTEND_BUILDER_API_TOKEN" not in os.environ
# Implicit inheritance (no env=) and an explicit os.environ.copy() both miss it.
implicit = subprocess.run(
    [sys.executable, "-c",
     "import os; print(os.environ.get('NO_CODE_FRONTEND_BUILDER_API_TOKEN', 'ABSENT'))"],
    capture_output=True, text=True, check=True).stdout.strip()
explicit = subprocess.run(
    [sys.executable, "-c",
     "import os; print(os.environ.get('NO_CODE_FRONTEND_BUILDER_API_TOKEN', 'ABSENT'))"],
    capture_output=True, text=True, check=True, env=os.environ.copy()).stdout.strip()
print(implicit, explicit)
'''


def test_token_is_read_then_removed_from_child_environments(tmp_path):
    env = dict(os.environ)
    env['NO_CODE_FRONTEND_BUILDER_API_TOKEN'] = 'probe-secret'
    env['HOME'] = str(tmp_path)  # config writes its log under HOME
    result = subprocess.run(
        [sys.executable, '-c', _PROBE],
        cwd=BACKEND, env=env, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == 'ABSENT ABSENT'
