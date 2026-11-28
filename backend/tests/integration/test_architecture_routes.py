# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for architecture routes."""

import json
from unittest.mock import patch


class TestGetArchitecture:
    def test_with_content(self, client):
        with patch('app.architecture_service.get_architecture', return_value='# Architecture\nOverview'):
            r = client.get('/api/projects/p1/architecture')
            assert r.status_code == 200
            data = r.get_json()
            assert data['content'] == '# Architecture\nOverview'

    def test_no_content(self, client):
        with patch('app.architecture_service.get_architecture', return_value=None):
            r = client.get('/api/projects/p1/architecture')
            assert r.status_code == 200
            data = r.get_json()
            assert data['content'] is None


class TestGenerateArchitecture:
    def test_success_streaming(self, client):
        def gen():
            yield f"data: {json.dumps({'text': '# Arch'})}\n\n"
            yield f"data: {json.dumps({'done': True})}\n\n"
        with patch('app.architecture_service.generate_architecture', return_value=gen):
            r = client.post('/api/projects/p1/architecture/generate', json={})
            assert r.status_code == 200
            assert r.content_type.startswith('text/event-stream')

    def test_not_found(self, client):
        with patch('app.architecture_service.generate_architecture', return_value=None):
            r = client.post('/api/projects/nonexistent/architecture/generate', json={})
            assert r.status_code == 404
