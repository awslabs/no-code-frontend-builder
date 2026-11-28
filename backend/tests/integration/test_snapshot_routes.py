# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for snapshot/history routes."""

from unittest.mock import patch


class TestGetProjectHistory:
    def test_success(self, client):
        mock_result = {'snapshots': [{'timestamp': '20250101_120000', 'message': 'test'}]}
        with patch('app.snapshot_service.get_project_history', return_value=mock_result):
            r = client.get('/api/projects/p1/history')
            assert r.status_code == 200
            assert len(r.get_json()['snapshots']) == 1

    def test_not_found(self, client):
        with patch('app.snapshot_service.get_project_history', return_value=None):
            r = client.get('/api/projects/nonexistent/history')
            assert r.status_code == 404


class TestRestoreSnapshot:
    def test_success(self, client):
        mock_result = {'status': 'restored', 'timestamp': '20250101_120000'}
        with patch('app.snapshot_service.restore_project_snapshot', return_value=mock_result) as m:
            r = client.post('/api/projects/p1/history/20250101_120000/restore')
            assert r.status_code == 200
            assert r.get_json()['status'] == 'restored'
            m.assert_called_once_with('p1', '20250101_120000', m.call_args[0][2])

    def test_not_found(self, client):
        with patch('app.snapshot_service.restore_project_snapshot', return_value=None):
            r = client.post('/api/projects/nonexistent/history/ts/restore')
            assert r.status_code == 404

    def test_snapshot_not_found(self, client):
        mock_result = ({'error': 'Snapshot not found'}, 404)
        with patch('app.snapshot_service.restore_project_snapshot', return_value=mock_result):
            r = client.post('/api/projects/p1/history/bad_ts/restore')
            assert r.status_code == 404


class TestDeleteSnapshot:
    def test_success(self, client):
        mock_result = {'status': 'deleted', 'timestamp': '20250101_120000'}
        with patch('app.snapshot_service.delete_project_snapshot', return_value=mock_result):
            r = client.delete('/api/projects/p1/history/20250101_120000')
            assert r.status_code == 200

    def test_not_found(self, client):
        with patch('app.snapshot_service.delete_project_snapshot', return_value=None):
            r = client.delete('/api/projects/nonexistent/history/ts')
            assert r.status_code == 404

    def test_snapshot_not_found(self, client):
        mock_result = ({'error': 'Snapshot not found'}, 404)
        with patch('app.snapshot_service.delete_project_snapshot', return_value=mock_result):
            r = client.delete('/api/projects/p1/history/bad_ts')
            assert r.status_code == 404
