# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the shared project-path resolver."""

from pathlib import Path

import project_files
from project_files import resolve_project_path
from state import AppState


def test_unregistered_project_falls_back_to_projects_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    assert resolve_project_path('demo') == tmp_path / 'projects' / 'demo'


def test_registered_project_uses_entry_path(tmp_path, monkeypatch):
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    state = AppState()
    state.set_project('demo', {'id': 'demo', 'path': str(tmp_path / 'projects' / 'demo')})
    assert resolve_project_path('demo', app_state=state) == tmp_path / 'projects' / 'demo'


def test_linked_import_path_outside_projects_dir_is_used(tmp_path, monkeypatch):
    """Linked imports register an external directory; the resolver must
    return it, not PROJECTS_DIR / id."""
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    external = tmp_path / 'elsewhere' / 'my-app'
    state = AppState()
    state.set_project('my-app', {'id': 'my-app', 'path': str(external), 'is_symlink': True})
    assert resolve_project_path('my-app', app_state=state) == external


def test_prefetched_project_entry_wins_over_app_state(tmp_path, monkeypatch):
    """Callers that already hold the entry pass it directly; app_state is
    not consulted."""
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    entry = {'id': 'demo', 'path': str(tmp_path / 'entry-path')}

    class ExplodingState:
        def get_project(self, project_id):
            raise AssertionError('app_state must not be consulted')

    assert resolve_project_path('demo', app_state=ExplodingState(),
                                project=entry) == tmp_path / 'entry-path'


def test_no_state_and_no_project_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    assert resolve_project_path('x', app_state=None, project=None) == tmp_path / 'projects' / 'x'


def test_registered_state_lookup_with_missing_entry_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    assert resolve_project_path('ghost', app_state=AppState()) == tmp_path / 'projects' / 'ghost'


def test_entry_without_path_key_falls_back(tmp_path, monkeypatch):
    """Every set_project payload includes 'path'; a malformed entry falls
    back to the conventional location instead of raising."""
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    assert resolve_project_path('demo', project={'id': 'demo'}) == tmp_path / 'projects' / 'demo'


def test_returns_path_object():
    assert isinstance(resolve_project_path('demo'), Path)
