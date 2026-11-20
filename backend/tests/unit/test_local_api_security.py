# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the Electron-to-Flask local API boundary."""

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
    ``Origin: null`` on its loopback fetches; that origin must stay allowed.
    The credential check, not the CORS allowlist, keeps other opaque-origin
    pages out."""
    monkeypatch.setattr(app, 'API_TOKEN', '')

    with flask_app.test_client() as client:
        trusted = client.options('/api/health', headers={
            'Origin': 'null',
            'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': app.API_AUTH_HEADER_NAME,
        })
        untrusted = client.options('/api/health', headers={
            'Origin': 'https://example.com',
            'Access-Control-Request-Method': 'GET',
        })

    assert trusted.headers.get('Access-Control-Allow-Origin') == 'null'
    assert app.API_AUTH_HEADER_NAME.lower() in trusted.headers.get('Access-Control-Allow-Headers', '').lower()
    assert untrusted.headers.get('Access-Control-Allow-Origin') is None
