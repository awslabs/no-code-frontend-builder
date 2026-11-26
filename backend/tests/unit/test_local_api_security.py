# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the Electron-to-Flask local API boundary."""

from unittest.mock import patch

import pytest

import app


def test_api_token_blocks_missing_and_incorrect_requests(monkeypatch, flask_app):
    monkeypatch.setattr(app, 'API_TOKEN', 'expected-token')

    with flask_app.test_client() as client:
        missing = client.get('/api/health')
        incorrect = client.get('/api/health', headers={
            app.API_AUTH_HEADER_NAME: 'incorrect-token',
        })
        authorized = client.get('/api/health', headers={
            app.API_AUTH_HEADER_NAME: 'expected-token',
        })

    assert missing.status_code == 401
    assert incorrect.status_code == 401
    assert authorized.status_code == 200


def test_missing_token_fails_closed_by_default(monkeypatch, flask_app):
    """No token configured and no explicit opt-in must reject every request.

    Regression for the fail-open branch: a packaging or launch regression that
    forgot to inject the per-launch token used to expose the whole API.
    """
    monkeypatch.setattr(app, 'API_TOKEN', '')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', False)

    with flask_app.test_client() as client:
        health = client.get('/api/health')
        with_stale_header = client.get('/api/health', headers={
            app.API_AUTH_HEADER_NAME: 'anything',
        })

    assert health.status_code == 401
    assert with_stale_header.status_code == 401


def test_missing_token_allowed_only_with_explicit_opt_in(monkeypatch, flask_app):
    monkeypatch.setattr(app, 'API_TOKEN', '')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', True)

    with flask_app.test_client() as client:
        health = client.get('/api/health')

    assert health.status_code == 200


def test_opt_in_does_not_bypass_a_configured_token(monkeypatch, flask_app):
    """The opt-in only covers the no-token case; a configured token still binds."""
    monkeypatch.setattr(app, 'API_TOKEN', 'expected-token')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', True)

    with flask_app.test_client() as client:
        missing = client.get('/api/health')

    assert missing.status_code == 401


def test_cors_rejects_untrusted_origins(monkeypatch, flask_app):
    """The packaged renderer is a file:// document, so Chromium sends
    ``Origin: null`` on its loopback fetches; that origin must stay allowed
    in the token-protected packaged mode. The credential check, not the CORS
    allowlist, keeps other opaque-origin pages out there."""
    monkeypatch.setattr(app, 'API_TOKEN', 'expected-token')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', False)
    token = {app.API_AUTH_HEADER_NAME: 'expected-token'}

    with flask_app.test_client() as client:
        trusted = client.options('/api/health', headers={
            'Origin': 'null',
            'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': app.API_AUTH_HEADER_NAME,
            **token,
        })
        untrusted = client.options('/api/health', headers={
            'Origin': 'https://example.com',
            'Access-Control-Request-Method': 'GET',
            **token,
        })

    assert trusted.status_code == 200
    assert trusted.headers.get('Access-Control-Allow-Origin') == 'null'
    assert app.API_AUTH_HEADER_NAME.lower() in trusted.headers.get('Access-Control-Allow-Headers', '').lower()
    assert untrusted.headers.get('Access-Control-Allow-Origin') is None


# ---------------------------------------------------------------------------
# Credential-free browser development: only the local Vite renderer
# ---------------------------------------------------------------------------

DEV_API = 'http://127.0.0.1:5050'


@pytest.fixture
def dev_mode(monkeypatch):
    """The README "Browser Development" mode, with the real Host allowlist
    (the shared fixture adds the test client's bare ``localhost``)."""
    monkeypatch.setattr(app, 'API_TOKEN', '')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', True)
    monkeypatch.setattr(app, 'API_DEV_ALLOWED_HOSTS', ('127.0.0.1:5050', 'localhost:5050'))


def test_dev_mode_allows_the_vite_renderer(dev_mode, flask_app):
    with flask_app.test_client() as client:
        same_host = client.get('/api/health', base_url=DEV_API,
                               headers={'Origin': 'http://localhost:5173'})
        other_spelling = client.get('/api/health', base_url='http://localhost:5050',
                                    headers={'Origin': 'http://127.0.0.1:5173'})
        no_origin = client.get('/api/health', base_url=DEV_API)
        preflight = client.options('/api/projects/import', base_url=DEV_API, headers={
            'Origin': 'http://localhost:5173',
            'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'Content-Type',
        })

    assert same_host.status_code == 200
    assert other_spelling.status_code == 200
    assert no_origin.status_code == 200, 'images and other no-Origin loads from the renderer'
    assert preflight.status_code == 200
    assert preflight.headers.get('Access-Control-Allow-Origin') == 'http://localhost:5173'


@pytest.mark.parametrize('origin', [
    'null', 'file://', 'https://attacker.example', 'http://localhost:5174',
    'http://localhost:5173.attacker.example', '',
])
def test_dev_mode_rejects_other_origins_before_any_route(dev_mode, flask_app, origin):
    with patch('app.project_service.import_project') as import_project, \
            flask_app.test_client() as client:
        simple = client.post('/api/projects/import', base_url=DEV_API, json={'path': '~/.ssh'},
                             headers={'Origin': origin})
        preflight = client.options('/api/projects/import', base_url=DEV_API, headers={
            'Origin': origin,
            'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'Content-Type',
        })

    assert simple.status_code == 403
    assert preflight.status_code == 403, 'a failed preflight stops the browser request'
    import_project.assert_not_called()


@pytest.mark.parametrize('host', [
    'attacker.example:5050',       # DNS rebinding to 127.0.0.1
    '127.0.0.1:5051',
    'localhost',
    '127.0.0.1',
    '[::1]:5050',
    '127.0.0.1:5050.attacker.example',
])
def test_dev_mode_rejects_unexpected_hosts_before_any_route(dev_mode, flask_app, host):
    with patch('app.project_service.get_project') as get_project, \
            flask_app.test_client() as client:
        simple = client.get('/api/projects/x', headers={'Host': host, 'Origin': 'http://localhost:5173'})
        no_origin = client.get('/api/projects/x', headers={'Host': host})
        preflight = client.options('/api/projects/x', headers={
            'Host': host,
            'Origin': 'http://localhost:5173',
            'Access-Control-Request-Method': 'GET',
        })

    assert (simple.status_code, no_origin.status_code, preflight.status_code) == (403, 403, 403)
    get_project.assert_not_called()


def test_dev_mode_rejects_a_missing_host(dev_mode, flask_app):
    with flask_app.test_client() as client:
        response = client.get('/api/health', environ_overrides={'HTTP_HOST': ''})
    assert response.status_code == 403


def test_packaged_token_mode_keeps_its_origin_and_host_handling(monkeypatch, flask_app):
    """The Host and Origin limits belong to the credential-free mode only;
    the packaged app's token check is unchanged."""
    monkeypatch.setattr(app, 'API_TOKEN', 'expected-token')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', True)
    monkeypatch.setattr(app, 'API_DEV_ALLOWED_HOSTS', ('127.0.0.1:5050', 'localhost:5050'))
    token = {app.API_AUTH_HEADER_NAME: 'expected-token'}

    with flask_app.test_client() as client:
        missing = client.get('/api/health', base_url=DEV_API, headers={'Origin': 'null'})
        valid = client.get('/api/health', base_url=DEV_API, headers={'Origin': 'null', **token})
        any_host = client.get('/api/health', headers={'Host': 'localhost', **token})

    assert missing.status_code == 401
    assert valid.status_code == 200
    assert valid.headers.get('Access-Control-Allow-Origin') == 'null'
    assert any_host.status_code == 200
