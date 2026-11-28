# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared fixtures for integration tests."""

import sys
from pathlib import Path

# Ensure backend/ is on sys.path so imports work
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest
from state import AppState


@pytest.fixture(autouse=True)
def signed_in_kiro(monkeypatch):
    """Keep route tests focused on routing; auth behavior has dedicated tests."""
    import kiro_cli
    monkeypatch.setattr(
        kiro_cli,
        'check_kiro_auth',
        lambda: {'installed': True, 'logged_in': True, 'detail': ''},
    )


@pytest.fixture(autouse=True)
def allow_unauthenticated_local_api(monkeypatch):
    """The local API fails closed; route tests opt into the credential-free
    source-development mode explicitly (see backend/conftest.py), which
    admits the Flask test client's ``Host: localhost`` only by this addition."""
    import app
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', True)
    monkeypatch.setattr(app, 'API_DEV_ALLOWED_HOSTS', (*app.API_DEV_ALLOWED_HOSTS, 'localhost'))


@pytest.fixture
def fresh_app_state(monkeypatch):
    """Replace the global app_state singleton with a fresh instance per test."""
    fresh = AppState()
    # Patch it everywhere it's imported
    import state
    monkeypatch.setattr(state, 'app_state', fresh)
    import app as app_module
    monkeypatch.setattr(app_module, 'app_state', fresh)
    return fresh


@pytest.fixture
def client(fresh_app_state, flask_app):
    """Flask test client with isolated state."""
    with flask_app.test_client() as c:
        yield c
