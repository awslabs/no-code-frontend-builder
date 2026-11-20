# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /api/projects/<id>/design-critique serves the last saved review."""

import json

import pytest

import project_files


@pytest.fixture
def project(tmp_path, monkeypatch, fresh_app_state):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    fresh_app_state.set_project('proj', {'id': 'proj', 'name': 'proj', 'path': str(root), 'status': 'built', 'has_conversation': False})
    return root


def test_no_review_yet_is_404(client, project):
    r = client.get('/api/projects/proj/design-critique')
    assert r.status_code == 404


def test_the_saved_review_is_returned(client, project):
    finding = {'severity': 'low', 'category': 'spacing', 'title': 'Tight', 'description': 'd', 'file': 'src/App.tsx', 'fix': 'Add p-4.'}
    (project / 'ncfb').mkdir()
    (project / 'ncfb' / 'design-critique.json').write_text(json.dumps({'findings': [finding], 'created_at': '2026-10-07T12:00:00Z'}))
    r = client.get('/api/projects/proj/design-critique')
    assert r.status_code == 200
    assert r.get_json() == {'findings': [finding], 'created_at': '2026-10-07T12:00:00Z'}


def test_unknown_project_is_404(client, project):
    assert client.get('/api/projects/nope/design-critique').status_code == 404
