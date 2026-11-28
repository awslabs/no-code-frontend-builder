# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for /api/projects/* CRUD routes."""

from unittest.mock import patch


class TestListProjects:
    def test_returns_list(self, client):
        mock_result = [{'id': 'p1', 'name': 'p1', 'status': 'built'}]
        with patch('app.project_service.list_projects', return_value=mock_result):
            r = client.get('/api/projects')
            assert r.status_code == 200
            data = r.get_json()
            assert isinstance(data, list)
            assert data[0]['id'] == 'p1'

    def test_returns_empty_list(self, client):
        with patch('app.project_service.list_projects', return_value=[]):
            r = client.get('/api/projects')
            assert r.status_code == 200
            assert r.get_json() == []


class TestGetProject:
    def test_found(self, client):
        mock_result = {'id': 'p1', 'name': 'p1', 'status': 'built'}
        with patch('app.project_service.get_project', return_value=mock_result):
            r = client.get('/api/projects/p1')
            assert r.status_code == 200
            assert r.get_json()['id'] == 'p1'

    def test_not_found(self, client):
        with patch('app.project_service.get_project', return_value=None):
            r = client.get('/api/projects/nonexistent')
            assert r.status_code == 404
            assert 'error' in r.get_json()


class TestDeleteProject:
    def test_success(self, client):
        mock_result = {'status': 'deleted', 'project_id': 'p1'}
        with patch('app.project_service.delete_project', return_value=mock_result):
            r = client.delete('/api/projects/p1')
            assert r.status_code == 200

    def test_not_found(self, client):
        with patch('app.project_service.delete_project', return_value=None):
            r = client.delete('/api/projects/nonexistent')
            assert r.status_code == 404


class TestBulkDelete:
    def test_success(self, client):
        mock_result = {'deleted': ['p1', 'p2'], 'failed': []}
        with patch('app.project_service.bulk_delete_projects', return_value=mock_result):
            r = client.post('/api/projects/bulk-delete', json={'project_ids': ['p1', 'p2']})
            assert r.status_code == 200
            assert r.get_json()['deleted'] == ['p1', 'p2']

    def test_empty_ids(self, client):
        r = client.post('/api/projects/bulk-delete', json={'project_ids': []})
        assert r.status_code == 400
        assert 'error' in r.get_json()

    def test_missing_ids(self, client):
        r = client.post('/api/projects/bulk-delete', json={})
        assert r.status_code == 400

    def test_hostile_ids_rejected_before_service(self, client):
        """Body-supplied ids bypass the URL id guard, so the route must apply
        validate_project_id itself. Regression: an absolute or traversing id
        reached PROJECTS_DIR / id and was rmtree'd."""
        hostile = ['/tmp/victim', '..', '.', '../..', 'ok/../../etc', '.hidden']  # nosec B108 - hostile ids under test that must be rejected, not a temp path
        with patch('app.project_service.bulk_delete_projects') as svc:
            for pid in hostile:
                r = client.post('/api/projects/bulk-delete',
                                json={'project_ids': ['legit', pid]})
                assert r.status_code == 400, pid
                assert r.get_json()['error'] == 'Invalid project id'
            svc.assert_not_called()

    def test_non_list_and_non_string_ids_rejected(self, client):
        with patch('app.project_service.bulk_delete_projects') as svc:
            as_string = client.post('/api/projects/bulk-delete',
                                    json={'project_ids': 'p1'})
            as_dict = client.post('/api/projects/bulk-delete',
                                  json={'project_ids': {'id': 'p1'}})
            non_string = client.post('/api/projects/bulk-delete',
                                     json={'project_ids': ['p1', 42]})
            assert as_string.status_code == 400
            assert as_dict.status_code == 400
            assert non_string.status_code == 400
            svc.assert_not_called()

    def test_oversized_id_list_rejected(self, client):
        import app as app_module
        too_many = [f'p{i}' for i in range(app_module.BULK_DELETE_MAX_IDS + 1)]
        with patch('app.project_service.bulk_delete_projects') as svc:
            r = client.post('/api/projects/bulk-delete', json={'project_ids': too_many})
            assert r.status_code == 400
            svc.assert_not_called()


class TestAnalyzeProject:
    def test_success(self, client):
        mock_result = {'type': 'react', 'framework': 'vite'}
        with patch('app.project_service.analyze_project', return_value=mock_result):
            r = client.post('/api/projects/analyze', json={'path': '/some/path'})
            assert r.status_code == 200
            assert r.get_json()['type'] == 'react'

    def test_error(self, client):
        mock_result = ({'error': 'Path not found'}, 400)
        with patch('app.project_service.analyze_project', return_value=mock_result):
            r = client.post('/api/projects/analyze', json={'path': '/bad'})
            assert r.status_code == 400


class TestImportProject:
    def test_success(self, client):
        mock_result = {'id': 'imported', 'status': 'imported'}
        with patch('app.project_service.import_project', return_value=mock_result):
            r = client.post('/api/projects/import', json={'path': '/some/project'})
            assert r.status_code == 200
            assert r.get_json()['id'] == 'imported'

    def test_error(self, client):
        mock_result = ({'error': 'Invalid path'}, 400)
        with patch('app.project_service.import_project', return_value=mock_result):
            r = client.post('/api/projects/import', json={'path': '/bad'})
            assert r.status_code == 400
