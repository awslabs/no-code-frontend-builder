# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for route parameters used in local filesystem operations."""

from pathlib import Path

import pytest

import project_files
import snapshot_service
from errors import InvalidRequest
from state import AppState


def _state_with_project(project_id: str, project_path: Path) -> AppState:
    state = AppState()
    state.set_project(project_id, {
        'id': project_id,
        'name': project_id,
        'safe_name': project_id,
        'path': str(project_path),
        'status': 'built',
    })
    return state


def test_restore_rejects_invalid_timestamp_before_creating_snapshot(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    (project / 'src').mkdir(parents=True)
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)

    with pytest.raises(InvalidRequest) as excinfo:
        snapshot_service.restore_project_snapshot(
            'project',
            '../other-project',
            _state_with_project('project', project),
        )

    assert excinfo.value.to_response() == ({'error': 'Invalid snapshot timestamp'}, 400)
    assert not (project / '.history').exists()


def test_delete_rejects_invalid_timestamp_without_touching_neighbor(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    protected = project / 'protected'
    protected.mkdir(parents=True)
    (protected / 'keep.txt').write_text('keep')
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)

    with pytest.raises(InvalidRequest) as excinfo:
        snapshot_service.delete_project_snapshot(
            'project',
            '../protected',
            _state_with_project('project', project),
        )

    assert excinfo.value.to_response() == ({'error': 'Invalid snapshot timestamp'}, 400)
    assert (protected / 'keep.txt').read_text() == 'keep'


def test_history_ignores_directories_without_generated_snapshot_names(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    history = project / '.history'
    versioned = history / '20260903_120000'
    legacy_snapshot = history / '20260903_110000'
    invalid_snapshot = history / 'manual-copy'
    (versioned / 'project').mkdir(parents=True)
    (legacy_snapshot / 'src').mkdir(parents=True)
    invalid_snapshot.mkdir()
    (versioned / 'metadata.json').write_text('{"version": 0, "kind": "build", "message": "Initial build"}')
    (legacy_snapshot / 'metadata.json').write_text('{"timestamp": "20260903_110000"}')
    (invalid_snapshot / 'metadata.json').write_text('{"version": 7, "timestamp": "manual-copy"}')
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)

    result = snapshot_service.get_project_history(
        'project',
        _state_with_project('project', project),
    )

    # Only the versioned entry with a generated directory name is listed; the
    # legacy src-only snapshot and the hand-made directory are ignored.
    assert [v['timestamp'] for v in result['versions']] == ['20260903_120000']
    assert result['versions'][0]['version'] == 0
    assert result['versions'][0]['is_current'] is True
    assert result['current_version'] == 0
