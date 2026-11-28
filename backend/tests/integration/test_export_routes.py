# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for export, code viewing, open-in-kiro routes."""

import io
from unittest.mock import patch


class TestOpenInKiro:
    def test_success(self, client):
        mock_result = {'status': 'ok', 'path': '/projects/p1'}
        with patch('app.export_service.open_in_kiro', return_value=mock_result):
            r = client.post('/api/projects/p1/open-in-kiro')
            assert r.status_code == 200
            assert r.get_json()['status'] == 'ok'

    def test_not_found(self, client):
        with patch('app.export_service.open_in_kiro', return_value=None):
            r = client.post('/api/projects/nonexistent/open-in-kiro')
            assert r.status_code == 404

    def test_kiro_not_installed(self, client):
        mock_result = ({'error': 'kiro CLI not found in PATH'}, 500)
        with patch('app.export_service.open_in_kiro', return_value=mock_result):
            r = client.post('/api/projects/p1/open-in-kiro')
            assert r.status_code == 500


class TestExportZip:
    def test_success(self, client):
        buf = io.BytesIO(b'PK\x03\x04fake-zip-content')
        buf.seek(0)
        mock_result = (buf, 'p1.zip')
        with patch('app.export_service.export_project_zip', return_value=mock_result):
            r = client.get('/api/projects/p1/export-zip')
            assert r.status_code == 200
            assert r.content_type == 'application/zip'

    def test_not_found(self, client):
        with patch('app.export_service.export_project_zip', return_value=None):
            r = client.get('/api/projects/nonexistent/export-zip')
            assert r.status_code == 404

    def test_error(self, client):
        mock_result = ({'error': 'Failed to create ZIP: disk full'}, 500)
        with patch('app.export_service.export_project_zip', return_value=mock_result):
            r = client.get('/api/projects/p1/export-zip')
            assert r.status_code == 500


class TestCodeViewFiles:
    def test_tree(self, client):
        mock_result = {'tree': [{'name': 'src', 'path': 'src', 'type': 'dir', 'children': []}], 'dirs': ['src', 'data']}
        with patch('app.code_view_service.list_project_files', return_value=mock_result) as m:
            r = client.get('/api/projects/p1/files')
            assert r.status_code == 200
            assert r.get_json()['tree'][0]['name'] == 'src'
            assert m.call_args.args[0] == 'p1'

    def test_file_content(self, client):
        mock_result = {'path': 'src/App.tsx', 'language': 'tsx', 'content': 'const App = () => {};', 'size': 21, 'truncated': False}
        with patch('app.code_view_service.get_project_file', return_value=mock_result) as m:
            r = client.get('/api/projects/p1/files/src/App.tsx')
            assert r.status_code == 200
            assert r.get_json()['content'] == 'const App = () => {};'
            assert m.call_args[0][1] == 'src/App.tsx'

    def test_not_found(self, client):
        with patch('app.code_view_service.list_project_files', return_value=None):
            assert client.get('/api/projects/nonexistent/files').status_code == 404
        with patch('app.code_view_service.get_project_file', return_value=None):
            assert client.get('/api/projects/nonexistent/files/src/App.tsx').status_code == 404

    def test_legacy_code_route_is_gone(self, client):
        assert client.get('/api/projects/p1/code?file=src/App.tsx').status_code == 404
