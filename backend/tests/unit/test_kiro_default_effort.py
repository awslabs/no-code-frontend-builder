# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""kiro_cli._kiro_default_effort_for_model reads kiro-cli's per-model default
effort from ``kiro-cli settings chat.modelDefaults``.

kiro-cli has no global default-effort setting and the session log never
records effort, so this lookup is how metadata.effort_used is resolved when
the user picked no effort. It must never raise: every failure is ''.
"""

import json
import subprocess

import pytest

import kiro_cli


@pytest.fixture(autouse=True)
def _stub_kiro_default_effort():
    """Override the conftest stub: these tests exercise the real lookup."""


@pytest.fixture
def cli_output(monkeypatch):
    """Point the lookup's subprocess.run at canned kiro-cli output."""
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    calls = []

    def set_output(stdout='', returncode=0, exc=None):
        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if exc is not None:
                raise exc
            return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr='')
        monkeypatch.setattr(kiro_cli.subprocess, 'run', fake_run)
        return calls

    return set_output


MODEL_DEFAULTS = {
    'claude-test-9.9': {'output_config': {'effort': 'high'}},
    'claude-other': {'output_config': {}},
}


def test_returns_the_models_configured_effort(cli_output):
    calls = cli_output(json.dumps(MODEL_DEFAULTS))
    assert kiro_cli._kiro_default_effort_for_model('claude-test-9.9') == 'high'
    assert calls and calls[0][-2:] == ['settings', 'chat.modelDefaults']


def test_strips_ansi_and_scope_suffix(cli_output):
    cli_output('\x1b[32m' + json.dumps(MODEL_DEFAULTS) + '\x1b[0m (global)\n')
    assert kiro_cli._kiro_default_effort_for_model('claude-test-9.9') == 'high'


@pytest.mark.parametrize('model_id', ['claude-unlisted', 'claude-other'])
def test_model_without_a_default_effort_is_empty(cli_output, model_id):
    cli_output(json.dumps(MODEL_DEFAULTS))
    assert kiro_cli._kiro_default_effort_for_model(model_id) == ''


@pytest.mark.parametrize('stdout', [
    '',                                                 # setting unset
    'not json',                                         # unparseable
    '["a list"]',                                       # wrong top-level type
    '{"claude-test-9.9": "high"}',                      # entry not a dict
    '{"claude-test-9.9": {"output_config": "high"}}',   # output_config not a dict
    '{"claude-test-9.9": {"output_config": {"effort": 3}}}',  # effort not a string
])
def test_malformed_settings_are_empty(cli_output, stdout):
    cli_output(stdout)
    assert kiro_cli._kiro_default_effort_for_model('claude-test-9.9') == ''


def test_cli_failure_is_empty(cli_output):
    cli_output(json.dumps(MODEL_DEFAULTS), returncode=1)
    assert kiro_cli._kiro_default_effort_for_model('claude-test-9.9') == ''


@pytest.mark.parametrize('exc', [
    subprocess.TimeoutExpired(cmd='kiro-cli', timeout=10),
    FileNotFoundError('kiro-cli'),
])
def test_cli_errors_are_empty(cli_output, exc):
    cli_output(exc=exc)
    assert kiro_cli._kiro_default_effort_for_model('claude-test-9.9') == ''


def test_no_model_or_wsl_skips_the_cli(cli_output, monkeypatch):
    calls = cli_output(json.dumps(MODEL_DEFAULTS))
    assert kiro_cli._kiro_default_effort_for_model('') == ''
    assert kiro_cli._kiro_default_effort_for_model('   ') == ''
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    assert kiro_cli._kiro_default_effort_for_model('claude-test-9.9') == ''
    assert calls == []
