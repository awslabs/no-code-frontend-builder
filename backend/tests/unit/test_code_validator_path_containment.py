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
         patch.object(reflection, 'check_import_export_consistency', side_effect=spy('imports')), \
         patch.object(reflection, 'validate_route_definitions', side_effect=spy('routes')):
        reflection.run_code_validation(params)
    assert seen['imports'] == ['src/routes.tsx']
    assert seen['routes'] == ['src/routes.tsx']


def test_scraped_paths_never_reach_the_tsc_argv(tmp_path):
    """The only compiler call is ``<project>/node_modules/.bin/tsc --noEmit``:
    no scraped token can become a tsc option or input file."""
    bin_dir = tmp_path / 'node_modules' / '.bin'
    bin_dir.mkdir(parents=True)
    (bin_dir / 'tsc').write_text('#!/bin/sh\n')
    params = CriticParams(modified_files=['src/App.tsx', '--outFile=/tmp/pwn', '-p'],
                          project_path=str(tmp_path), build_scope='ui', iteration=1)
    with patch('code_validator.tsc.subprocess.run') as run, \
         patch('platform_utils.IS_WINDOWS', False):
        run.return_value.returncode = 0
        reflection.run_code_validation(params)
    (argv,), _kw = run.call_args
    assert argv == [str(bin_dir / 'tsc'), '--noEmit']
