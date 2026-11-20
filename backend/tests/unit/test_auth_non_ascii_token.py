# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A non-ASCII token header must be a 401, not a 500.

hmac.compare_digest raises TypeError on non-ASCII str; WSGI decodes header
bytes as latin-1, so any byte >= 0x80 used to crash the auth hook.
"""
import pytest

import app


@pytest.mark.parametrize('value', ['\xff\xfe', 'expected-tokén', '\u00e9' * 64])
def test_non_ascii_token_is_rejected_with_401(monkeypatch, flask_app, value):
    monkeypatch.setattr(app, 'API_TOKEN', 'expected-token')
    with flask_app.test_client() as client:
        r = client.get('/api/health', headers={app.API_AUTH_HEADER_NAME: value})
    assert r.status_code == 401


def test_correct_token_still_accepted(monkeypatch):
    monkeypatch.setattr(app, 'API_TOKEN', 'expected-token')
    with app.app.test_client() as client:
        r = client.get('/api/health', headers={app.API_AUTH_HEADER_NAME: 'expected-token'})
    assert r.status_code == 200
