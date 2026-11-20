# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for frontend dev server start/stop/legacy routes."""

from unittest.mock import patch


class TestStartProject:
    def test_success(self, client):
        mock_result = {'port': 3000, 'url': 'http://localhost:3000', 'type': 'frontend'}
        with patch('app.process_manager.start_project_dev_server_v2', return_value=mock_result):
            r = client.post('/api/projects/p1/start')
            assert r.status_code == 200
            assert r.get_json()['port'] == 3000

    def test_not_found(self, client):
        mock_result = ({'error': 'Project directory not found'}, 404)
        with patch('app.process_manager.start_project_dev_server_v2', return_value=mock_result):
            r = client.post('/api/projects/nonexistent/start')
            assert r.status_code == 404


class TestStartProjectLegacy:
    def test_delegates_to_v2(self, client):
        mock_result = {'port': 3001, 'url': 'http://localhost:3001'}
        with patch('app.process_manager.start_project_dev_server_v2', return_value=mock_result) as m:
            r = client.post('/api/projects/p1/start-legacy')
            assert r.status_code == 200
            m.assert_called_once()


class TestStopProject:
    def test_success(self, client):
        mock_result = {'status': 'stopped'}
        with patch('app.process_manager.stop_project_dev_server', return_value=mock_result):
            r = client.post('/api/projects/p1/stop')
            assert r.status_code == 200
            assert r.get_json()['status'] == 'stopped'

    def test_not_found(self, client):
        mock_result = ({'error': 'Project not found'}, 404)
        with patch('app.process_manager.stop_project_dev_server', return_value=mock_result):
            r = client.post('/api/projects/nonexistent/stop')
            assert r.status_code == 404
