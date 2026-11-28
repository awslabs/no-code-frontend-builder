# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Flask's TESTING flag is set in one place, and never leaks between tests.

A Semgrep rule (``avoid_hardcoded_config_TESTING``, CWE-489) flagged eight
inline ``app.config['TESTING'] = True`` assignments in test files. Following
its recommendation, the flag lives on ``TestingConfig`` in
``conftest.py`` and is applied by the ``flask_app`` fixture, which restores
the configuration afterwards: the inline assignments also left TESTING on
for every later test in the run.
"""

import re
from pathlib import Path

import app

BACKEND = Path(__file__).resolve().parents[2]
INLINE = re.compile(r"""config\[\s*['"]TESTING['"]\s*\]\s*=|config\.update\([^)]*\bTESTING\s*=""")


def test_no_backend_file_hardcodes_the_testing_flag():
    hits = [
        f'{p.relative_to(BACKEND)}:{n}'
        for p in sorted(BACKEND.rglob('*.py')) if '.venv' not in p.parts
        for n, line in enumerate(p.read_text(encoding='utf-8').splitlines(), 1)
        if INLINE.search(line) and p.name != Path(__file__).name
    ]
    assert hits == [], 'set TESTING via the flask_app fixture instead:\n' + '\n'.join(hits)


def test_the_fixture_turns_testing_on(flask_app):
    assert flask_app is app.app
    assert flask_app.config['TESTING'] is True


def test_testing_is_off_outside_the_fixture():
    # Flask's default. Fails if any earlier test left the flag set.
    assert app.app.config['TESTING'] is False
