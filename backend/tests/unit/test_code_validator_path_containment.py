# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Paths scraped from kiro-cli stdout must stay inside the project.

`[tool] Editing <token>` is agent-controlled text: a token starting with `-`
became a `tsc` option, and an absolute or `..` path made the checks read
host files.
"""
from unittest.mock import patch

from code_validator import reflection
from code_validator.models import CriticParams
from code_validator.tsc import get_diagnostics_batch


def test_only_contained_relative_paths_survive(tmp_path):
    (tmp_path / 'src').mkdir()
    (tmp_path / 'src' / 'App.tsx').write_text('x')
    outside = tmp_path.parent / 'secret.ts'
    outside.write_text('s')
    (tmp_path / 'src' / 'Link.tsx').symlink_to(outside)
    raw = ['src/App.tsx', '--outFile=/tmp/x', '-p', str(outside), '../secret.ts',
           'src/../../secret.ts', 'src/Link.tsx', '', 'C:/Windows/x.ts', 'src/New.tsx']
    assert reflection.contained_modified_files(raw, str(tmp_path)) == ['src/App.tsx', 'src/New.tsx']


def test_run_code_validation_hands_only_filtered_paths_to_every_check(tmp_path):
    (tmp_path / 'src').mkdir()
    seen = {}

    def spy(name):
        def inner(files, *a, **k):
            seen[name] = list(files)
            return []
        return inner

    params = CriticParams(modified_files=['src/routes.tsx', '--declaration', '/etc/passwd'],
                          project_path=str(tmp_path), build_scope='ui', iteration=1)
    with patch.object(reflection, 'run_tsc_check', return_value={'success': True, 'errors': []}), \
         patch.object(reflection, 'get_diagnostics_batch', side_effect=spy('diag')), \
         patch.object(reflection, 'check_import_export_consistency', side_effect=spy('imports')), \
         patch.object(reflection, 'validate_route_definitions', side_effect=spy('routes')):
        reflection.run_code_validation(params)
    assert seen['diag'] == ['src/routes.tsx']
    assert seen['imports'] == ['src/routes.tsx']
    assert seen['routes'] == ['src/routes.tsx']


def test_diagnostics_batch_never_builds_an_option_argument():
    with patch('code_validator.tsc.subprocess.run') as run, \
         patch('platform_utils.find_npm_executable', return_value='/usr/bin/npm'):
        assert get_diagnostics_batch(['--outFile=/tmp/pwn', '-p']) == []
    run.assert_not_called()
