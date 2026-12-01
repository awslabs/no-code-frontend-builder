# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the _handle_result helper and route completeness."""

import io
from unittest.mock import patch

from errors import InvalidRequest


class TestHandleResult:
    """Verify _handle_result correctly maps service return conventions to HTTP responses."""

    def test_none_returns_404(self, client):
        with patch('app.project_service.get_project', return_value=None):
            r = client.get('/api/projects/x')
            assert r.status_code == 404
            assert r.get_json()['error'] == 'Project not found'

    def test_dict_returns_200_json(self, client):
        with patch('app.project_service.get_project', return_value={'id': 'x', 'name': 'x'}):
            r = client.get('/api/projects/x')
            assert r.status_code == 200
            assert r.get_json()['id'] == 'x'

    def test_tuple_dict_int_returns_error(self, client):
        with patch('app.project_service.delete_project', return_value=({'error': 'bad'}, 400)):
            r = client.delete('/api/projects/x')
            assert r.status_code == 400

    def test_callable_returns_sse_stream(self, client):
        def gen():
            yield "data: {}\n\n"
        with patch('app.kiro_integration.generate_spec', return_value=gen):
            r = client.post('/api/projects/p1/generate-spec', json={})
            assert r.status_code == 200
            assert r.content_type.startswith('text/event-stream')

    def test_bytesio_tuple_returns_zip(self, client):
        buf = io.BytesIO(b'PK\x03\x04')
        buf.seek(0)
        with patch('app.export_service.export_project_zip', return_value=(buf, 'test.zip')):
            r = client.get('/api/projects/p1/export-zip')
            assert r.status_code == 200
            assert r.content_type == 'application/zip'

    def test_missing_message_returns_400(self, client):
        # chat_with_project used to return the sentinel string 'no_message',
        # which _handle_result mapped to this response; it now raises
        # InvalidRequest and the ApiError handler produces the same response.
        with patch('app.kiro_integration.chat_with_project',
                   side_effect=InvalidRequest('Message is required')):
            r = client.post('/api/projects/p1/chat', json={})
            assert r.status_code == 400
            assert 'Message is required' in r.get_json()['error']

    def test_plain_string_is_content_not_a_sentinel(self, client):
        # With the sentinel gone, a bare string from a service is only ever
        # the architecture-text convention.
        with patch('app.kiro_integration.chat_with_project', return_value='no_message'):
            r = client.post('/api/projects/p1/chat', json={})
            assert r.status_code == 200
            assert r.get_json() == {'content': 'no_message'}


class TestRouteCompleteness:
    """Verify all expected routes are registered."""

    EXPECTED_ROUTES = [
        '/api/health',
        '/api/logs/download',
        '/api/kiro/agents',
        '/api/kiro/engine-capabilities',
        '/api/kiro/ide-status',
        '/api/settings',
        '/api/projects/<project_id>/settings',
        '/api/starters',
        '/api/starters/<starter_id>',
        '/api/design-systems',
        '/api/design-systems/<system_id>',
        '/api/projects/<project_id>/design-systems/save-as',
        '/api/projects',
        '/api/projects/<project_id>',
        '/api/projects/bulk-delete',
        '/api/projects/analyze',
        '/api/projects/import',
        '/api/projects/<project_id>/start',
        '/api/projects/<project_id>/start-legacy',
        '/api/projects/<project_id>/stop',
        '/api/projects/<project_id>/open-in-kiro',
        '/api/projects/<project_id>/export-zip',
        '/api/projects/<project_id>/generate-handoff',
        '/api/projects/<project_id>/design-critique',
        '/api/projects/<project_id>/history',
        '/api/projects/<project_id>/history/<timestamp>/restore',
        '/api/projects/<project_id>/history/<timestamp>/diff',
        '/api/projects/<project_id>/history/<timestamp>/preview',
        '/api/projects/<project_id>/history/<timestamp>',
        '/api/projects/<project_id>/transcript',
        '/api/projects/<project_id>/mock-data',
        '/api/projects/<project_id>/mock-data/find',
    '/api/projects/<project_id>/mock-data/<path:data_file>',
    '/api/projects/<project_id>/files',
    '/api/projects/<project_id>/files/<path:file_path>',
    '/api/projects/<project_id>/source/context',
    '/api/projects/<project_id>/source/text',
    '/api/projects/<project_id>/screenshots/bulk',
    '/api/projects/<project_id>/screenshots/<filename>',
    '/api/projects/<project_id>/exports',
        '/api/projects/<project_id>/screenshot',
        '/api/projects/<project_id>/screenshots',
        '/api/projects/<project_id>/screenshots-zip',
        '/api/projects/<project_id>/reference-images',
        '/api/projects/<project_id>/reference-images/<filename>',
        '/api/projects/<project_id>/chat',
        '/api/projects/<project_id>/ask',
        '/api/projects/<project_id>/generate-spec',
        '/api/backwards/stream',
        '/api/build/stream',
        '/api/projects/<project_id>/architecture',
        '/api/projects/<project_id>/architecture/generate',
        '/api/projects/<project_id>/routes',
    '/api/projects/<project_id>/navigation-map',
        '/api/projects/<project_id>/components',
        '/api/projects/<project_id>/design-critique',
    ]

    def test_all_routes_registered(self, client):
        from app import app
        registered = {r.rule for r in app.url_map.iter_rules()
                      if r.rule != '/static/<path:filename>'}
        for route in self.EXPECTED_ROUTES:
            assert route in registered, f"Missing route: {route}"

    def test_route_count(self, client):
        """Pin the route count so adding or dropping a route is deliberate."""
        from app import app
        registered = [r.rule for r in app.url_map.iter_rules()
                      if r.rule != '/static/<path:filename>']
        # 68 after mock-props was removed, +1 for GET design-critique (the
        # saved review; POST on the same path runs a new one), +1 for the
        # debug-mode log download, -1 for the removed standalone HTML export,
        # +1 for authenticated desktop shutdown cleanup and +1 for the
        # on-demand generation engine capability probe.
        assert len(registered) == 71

    def test_mock_props_route_is_gone(self, client):
        # The builder's Components panel no longer previews with generated
        # props (it asks Kiro to explain the component instead), so the
        # endpoint that ran Kiro to invent props was removed.
        from app import app
        assert not any('mock-props' in r.rule for r in app.url_map.iter_rules())
