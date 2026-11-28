# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The backend log is bounded and owner-only."""
import os
import stat
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]

_PROBE = r'''
import logging, os, stat
import config
handler = next(h for h in logging.getLogger().handlers if hasattr(h, 'maxBytes'))
print(handler.maxBytes, handler.backupCount)
handler.maxBytes = 2000                    # force rotation quickly
for i in range(200):
    config.logger.info("x" * 50)
for name in sorted(os.listdir(os.environ["HOME"])):
    if name.startswith("no-code-frontend-builder-build.log"):
        mode = stat.S_IMODE(os.stat(os.path.join(os.environ["HOME"], name)).st_mode)
        print(name, oct(mode))
'''


def test_log_rotates_and_every_file_is_0600(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path))
    # Pre-create the log world-readable, as an existing install would have it.
    (tmp_path / 'no-code-frontend-builder-build.log').write_text('old\n')
    os.chmod(tmp_path / 'no-code-frontend-builder-build.log', 0o644)
    out = subprocess.run([sys.executable, '-c', _PROBE], cwd=BACKEND, env=env,
                         capture_output=True, text=True, timeout=60, check=True).stdout
    assert '5242880 3' in out
    files = [ln for ln in out.splitlines() if ln.startswith('no-code-frontend-builder-build.log')]
    assert len(files) >= 2, out            # rotation happened
    assert len(files) <= 4                  # current + 3 backups
    assert all(ln.endswith('0o600') for ln in files), files
    assert stat.S_IMODE((tmp_path / 'no-code-frontend-builder-build.log').stat().st_mode) == 0o600
