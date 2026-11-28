# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for screenshot routes."""

import io
from unittest.mock import patch


class TestSaveScreenshot:
    def test_success(self, client):
        mock_result = {'status': 'saved', 'screenshot': {'filename': 'screenshot_manual_123.png'}}
        with patch('app.screenshot_service.save_screenshot', return_value=mock_result):
            r = client.post('/api/projects/p1/screenshot',
                            json={'image': 'data:image/png;base64,iVBOR', 'description': 'test', 'source': 'manual'})
            assert r.status_code == 200
            assert r.get_json()['status'] == 'saved'

    def test_not_found(self, client):
        with patch('app.screenshot_service.save_screenshot', return_value=None):
            r = client.post('/api/projects/nonexistent/screenshot', json={'image': 'data'})
            assert r.status_code == 404

    def test_no_image(self, client):
        mock_result = ({'error': 'No image data provided'}, 400)
        with patch('app.screenshot_service.save_screenshot', return_value=mock_result):
            r = client.post('/api/projects/p1/screenshot', json={})
            assert r.status_code == 400


class TestListScreenshots:
    def test_success(self, client):
        mock_result = {'screenshots': [{'filename': 'screenshot_manual_1.png', 'source': 'manual'}], 'count': 1, 'manualCount': 1}
        with patch('app.screenshot_service.list_screenshots', return_value=mock_result):
            r = client.get('/api/projects/p1/screenshots')
            assert r.status_code == 200
            assert r.get_json()['count'] == 1
            assert r.get_json()['manualCount'] == 1

    def test_not_found(self, client):
        with patch('app.screenshot_service.list_screenshots', return_value=None):
            r = client.get('/api/projects/nonexistent/screenshots')
            assert r.status_code == 404


class TestDeleteScreenshots:
    def test_success(self, client):
        mock_result = {'status': 'ok', 'deleted': 3}
        with patch('app.screenshot_service.delete_screenshots', return_value=mock_result):
            r = client.delete('/api/projects/p1/screenshots')
            assert r.status_code == 200
            assert r.get_json()['deleted'] == 3

    def test_not_found(self, client):
        with patch('app.screenshot_service.delete_screenshots', return_value=None):
            r = client.delete('/api/projects/nonexistent/screenshots')
            assert r.status_code == 404


class TestExportScreenshotsZip:
    def test_success(self, client):
        buf = io.BytesIO(b'PK\x03\x04fake-zip')
        buf.seek(0)
        mock_result = (buf, 'p1-mockups.zip')
        with patch('app.screenshot_service.export_screenshots_zip', return_value=mock_result):
            r = client.get('/api/projects/p1/screenshots-zip')
            assert r.status_code == 200
            assert r.content_type == 'application/zip'

    def test_not_found(self, client):
        with patch('app.screenshot_service.export_screenshots_zip', return_value=None):
            r = client.get('/api/projects/nonexistent/screenshots-zip')
            assert r.status_code == 404

    def test_no_screenshots(self, client):
        mock_result = ({'error': 'No manual screenshots found'}, 404)
        with patch('app.screenshot_service.export_screenshots_zip', return_value=mock_result):
            r = client.get('/api/projects/p1/screenshots-zip')
            assert r.status_code == 404
