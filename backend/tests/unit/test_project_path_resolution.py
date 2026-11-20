# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for module-level use of resolve_project_path.

Every service that maps a project id to a directory now calls
``project_files.resolve_project_path``. Two failure modes are easy to
introduce and invisible to the rest of the suite:

1. A caller uses the helper without importing it. The route tests patch
   these generators out (``patch('app.kiro_integration.generate_spec')``),
   so a missing import stays a latent NameError until a user hits the
   endpoint.
2. A test isolates itself by patching ``PROJECTS_DIR`` on the *consumer*
   module. That attribute is no longer read for path resolution, so the
   test silently resolves against the real projects directory instead.

These tests exercise the real functions with an unregistered project id,
which is the path that depends on the ``PROJECTS_DIR`` fallback.
"""

import pytest

import kiro_integration
import project_files
from state import AppState


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    """Point the resolver's fallback at a temp directory."""
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return tmp_path


def test_generate_spec_resolves_unregistered_project(projects_dir):
    """generate_spec must import the resolver and honour the fallback."""
    assert kiro_integration.generate_spec('absent', {}, AppState()) is None

    project_path = projects_dir / 'present'
    (project_path / 'src').mkdir(parents=True)
    (project_path / 'src' / 'App.tsx').write_text('export default () => null\n')
    # A generator is returned (not None): the directory was found via the
    # fallback. The generator is never advanced, so no kiro-cli run happens.
    assert kiro_integration.generate_spec('present', {}, AppState()) is not None


def test_ask_project_resolves_unregistered_project(projects_dir):
    assert kiro_integration.ask_project('absent', {'message': 'hi'}, AppState()) is None


def test_resolver_reads_projects_dir_at_call_time(projects_dir):
    """The helper must not capture PROJECTS_DIR at import time."""
    assert project_files.resolve_project_path('x') == projects_dir / 'x'
