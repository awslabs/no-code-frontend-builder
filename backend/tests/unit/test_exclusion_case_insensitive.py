# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The exclusion list must hold on case-insensitive filesystems.

macOS (APFS/HFS+ default) and Windows (NTFS) open `.ENV` and `.env ` as the
real `.env`, so the request-driven resolvers must reject those spellings too.
"""
from pathlib import Path

import pytest

from project_agent import is_generated_agent_file
from project_files import is_excluded, should_exclude


@pytest.mark.parametrize('name', [
    '.env', '.ENV', '.Env', '.env ', '.env.', '.ENV.LOCAL', '.Env.Production',
    'NODE_MODULES', 'Node_Modules', '.GIT', '.HISTORY', 'NCFB', 'Ncfb', 'x.PYC',
    '.DS_Store', '.ds_store', '.DS_STORE',
])
def test_excluded_spellings(name):
    assert should_exclude(Path(name))


@pytest.mark.parametrize('rel', ['.HISTORY/a/b', 'src/.ENV', '.GIT/config', 'NODE_MODULES/x/index.js'])
def test_excluded_anywhere_in_path(rel):
    assert is_excluded(Path(rel))


@pytest.mark.parametrize('name', ['src', 'App.tsx', 'environment.ts', '.envrc-notes.md', 'Readme.md'])
def test_ordinary_names_still_allowed(name):
    assert not should_exclude(Path(name))


def test_generated_agent_file_matches_any_case():
    assert is_generated_agent_file(Path('.kiro/agents/ncfb-demo.json'))
    assert is_generated_agent_file(Path('.KIRO/Agents/NCFB-demo.JSON'))
    assert not is_generated_agent_file(Path('.kiro/steering/project.md'))
