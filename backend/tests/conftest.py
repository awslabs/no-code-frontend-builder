# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared fixtures for the backend unit tests.

The local API fails closed: with no per-launch token configured, every
``/api/*`` request is rejected unless ``API_ALLOW_UNAUTHENTICATED`` is set.
Route-level tests exercise handlers, not the credential check, so they opt
into the credential-free mode here — the same opt-in a developer makes with
``NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED=1``. Tests of the auth
boundary itself (``test_local_api_security.py``) override this fixture.

Flask's test configuration lives on ``TestingConfig`` and is applied only by
the ``flask_app`` fixture, which restores the previous values afterwards, so
no test hardcodes ``app.config['TESTING']`` or leaks it into the next one.
"""

import pytest


@pytest.fixture(autouse=True)
def allow_unauthenticated_local_api(monkeypatch):
    import app
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', True)


@pytest.fixture(autouse=True)
def _stub_kiro_default_agent(monkeypatch):
    """No unit or route test should shell out to resolve the user's kiro-cli
    default agent. Builds now fall back to it when no agent is picked; the
    default-agent-fallback tests override this stub with a concrete name."""
    import kiro_cli
    monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', lambda: '', raising=False)


@pytest.fixture(autouse=True)
def _stub_kiro_default_effort(monkeypatch):
    """Finishing a build looks up kiro-cli's per-model default effort for
    metadata.effort_used; no test should shell out for it. Tests of the
    lookup itself (``test_kiro_default_effort.py``) override this fixture."""
    import kiro_cli
    monkeypatch.setattr(kiro_cli, '_kiro_default_effort_for_model', lambda model_id: '',
                        raising=False)


@pytest.fixture(autouse=True)
def _stub_kiro_session_listing(monkeypatch):
    """Builds and new-thread edits list kiro-cli's sessions to record the
    project's conversation; no test should shell out for it. Thread tests
    (``test_kiro_thread.py``) install their own fake listing."""
    import kiro_cli
    monkeypatch.setattr(kiro_cli, 'list_kiro_sessions', lambda cwd: [], raising=False)


@pytest.fixture(autouse=True)
def _skip_design_system_seeding(monkeypatch):
    """Listing design systems seeds the starter defaults into the real store
    once per process; no route test should write there. Seeding tests in
    ``test_starter_service.py`` redirect the store and clear this flag."""
    import starter_service
    monkeypatch.setattr(starter_service, '_seed_done', True)


class TestingConfig:
    """Flask configuration for tests that use the test client."""

    __test__ = False  # not a pytest test class
    TESTING = True


@pytest.fixture
def flask_app():
    """The Flask app with ``TestingConfig`` applied for one test."""
    from app import app
    keys = [k for k in vars(TestingConfig) if k.isupper()]
    missing = object()
    saved = {k: app.config.get(k, missing) for k in keys}
    app.config.from_object(TestingConfig)
    try:
        yield app
    finally:
        for k, v in saved.items():
            if v is missing:
                app.config.pop(k, None)
            else:
                app.config[k] = v
