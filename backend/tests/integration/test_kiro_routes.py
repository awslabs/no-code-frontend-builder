# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for Kiro integration routes (chat, spec, build, working-backwards)."""

import json
from unittest.mock import patch

from errors import InvalidRequest


def _make_generator(*events):
    """Create a generator function that yields SSE events."""
    def gen():
        for e in events:
            yield f"data: {json.dumps(e)}\n\n"
    return gen


class TestChatWithProject:
    def test_success_streaming(self, client):
        gen = _make_generator({'status': 'processing'}, {'status': 'complete'})
        with patch('app.kiro_integration.chat_with_project', return_value=gen):
            r = client.post('/api/projects/p1/chat', json={'message': 'hello'})
            assert r.status_code == 200
            assert r.content_type.startswith('text/event-stream')
            data = r.get_data(as_text=True)
            assert 'processing' in data
            assert 'complete' in data

    def test_not_found(self, client):
        with patch('app.kiro_integration.chat_with_project', return_value=None):
            r = client.post('/api/projects/nonexistent/chat', json={'message': 'hi'})
            assert r.status_code == 404

    def test_no_message(self, client):
        with patch('app.kiro_integration.chat_with_project', side_effect=InvalidRequest('Message is required')):
            r = client.post('/api/projects/p1/chat', json={})
            assert r.status_code == 400
            assert 'Message is required' in r.get_json()['error']


class TestAskProject:
    def test_success_streaming(self, client):
        gen = _make_generator({'status': 'processing', 'mode': 'ask'}, {'status': 'complete', 'answer': 'It is blue.'})
        with patch('app.kiro_integration.ask_project', return_value=gen):
            r = client.post('/api/projects/p1/ask', json={'message': 'what color?'})
            assert r.status_code == 200
            assert r.content_type.startswith('text/event-stream')
            assert 'It is blue.' in r.get_data(as_text=True)

    def test_not_found_and_no_message(self, client):
        with patch('app.kiro_integration.ask_project', return_value=None):
            assert client.post('/api/projects/nonexistent/ask', json={'message': 'hi'}).status_code == 404
        with patch('app.kiro_integration.ask_project', side_effect=InvalidRequest('Message is required')):
            assert client.post('/api/projects/p1/ask', json={}).status_code == 400


class TestGenerateSpec:
    def test_success_streaming(self, client):
        gen = _make_generator({'text': '# Spec\n'}, {'done': True})
        with patch('app.kiro_integration.generate_spec', return_value=gen):
            r = client.post('/api/projects/p1/generate-spec', json={})
            assert r.status_code == 200
            assert r.content_type.startswith('text/event-stream')

    def test_not_found(self, client):
        with patch('app.kiro_integration.generate_spec', return_value=None):
            r = client.post('/api/projects/nonexistent/generate-spec', json={})
            assert r.status_code == 404


class TestWorkingBackwardsStream:
    def test_success_streaming(self, client):
        gen = _make_generator({'text': 'response\n'}, {'done': True})
        with patch('app.kiro_integration.working_backwards_stream', return_value=gen):
            r = client.post('/api/backwards/stream', json={'input': 'test'})
            assert r.status_code == 200
            assert r.content_type.startswith('text/event-stream')


class TestBuildProjectStream:
    def test_success_streaming(self, client):
        gen = _make_generator({'status': 'building'}, {'status': 'complete'})
        with patch('app.kiro_integration.build_project_stream', return_value=gen):
            r = client.post('/api/build/stream', json={'name': 'test-app'})
            assert r.status_code == 200
            assert r.content_type.startswith('text/event-stream')
            data = r.get_data(as_text=True)
            assert 'building' in data


class TestKiroIdeStatus:
    def test_status_shape(self, client):
        with patch('app.kiro_ide.kiro_ide_status', return_value={'installed': False, 'launcher': None, 'message': 'Please install Kiro IDE from https://kiro.dev/ and restart No-Code Frontend Builder', 'install_url': 'https://kiro.dev/'}):
            r = client.get('/api/kiro/ide-status')
        assert r.status_code == 200
        body = r.get_json()
        assert body['installed'] is False
        assert 'kiro.dev' in body['message']

    def test_open_in_kiro_not_installed(self, client):
        with patch('app.export_service.open_in_kiro', return_value=({'error': 'Please install Kiro IDE', 'installed': False}, 409)):
            r = client.post('/api/projects/p1/open-in-kiro')
        assert r.status_code == 409
        assert r.get_json()['installed'] is False


class TestEmptyMessageThroughRealService:
    """The empty-message check runs before any Kiro invocation, so the real
    chat_with_project / ask_project can be driven end to end: this pins the
    response the removed 'no_message' sentinel used to produce."""

    @staticmethod
    def _register(fresh_app_state, tmp_path):
        project = tmp_path / 'proj'
        project.mkdir()
        fresh_app_state.set_project('proj', {
            'id': 'proj', 'path': str(project), 'status': 'built', 'has_conversation': False,
        })

    def test_chat_empty_message(self, client, fresh_app_state, tmp_path):
        self._register(fresh_app_state, tmp_path)
        r = client.post('/api/projects/proj/chat', json={'message': ''})
        assert r.status_code == 400
        assert r.get_json() == {'error': 'Message is required'}

    def test_ask_blank_message(self, client, fresh_app_state, tmp_path):
        self._register(fresh_app_state, tmp_path)
        r = client.post('/api/projects/proj/ask', json={'message': '   '})
        assert r.status_code == 400
        assert r.get_json() == {'error': 'Message is required'}
