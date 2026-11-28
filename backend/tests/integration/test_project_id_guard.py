# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Route-boundary rejection of path-traversal project ids.

Every service falls back to ``PROJECTS_DIR / project_id`` when the project is
not registered, so ids like ``..`` must be rejected before any handler runs.
"""

from unittest.mock import patch


class TestProjectIdGuard:
    def test_dotdot_rejected(self, client):
        r = client.get('/api/projects/%2e%2e/settings')
        assert r.status_code == 400
        assert 'Invalid project id' in r.get_json()['error']

    def test_dotdot_rejected_on_post(self, client):
        r = client.post('/api/projects/%2e%2e/start')
        assert r.status_code == 400

    def test_nested_dotdot_rejected(self, client):
        r = client.get('/api/projects/a%2e%2eb/export-zip')
        assert r.status_code == 400

    def test_hidden_dir_rejected(self, client):
        r = client.get('/api/projects/.hidden/export-zip')
        assert r.status_code == 400

    def test_backslash_rejected(self, client):
        r = client.get('/api/projects/a%5Cb/export-zip')
        assert r.status_code == 400

    def test_normal_id_passes_through(self, client):
        with patch('app.export_service.export_project_zip', return_value=None):
            r = client.get('/api/projects/my-project-2/export-zip')
            assert r.status_code == 404  # reached the handler, project just missing
