# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import errno

import pytest

import errors
import kiro_cli

@pytest.mark.parametrize(('version', 'choices', 'available'), [
    ('3.8.0', 'v2, v3', True), ('3.8.0', 'v2', False), ('3.8.0', 'v3', True),
    ('2.31.0', '', False), ('4.0.0', 'v3', True), ('', '', False), ('', 'v3', True),
])
def test_generation_capabilities(monkeypatch, version, choices, available):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', lambda **kw: pytest.fail('not a capability probe'))
    def probe(args):
        if args == ['--version']:
            return f'kiro-cli {version}'
        assert args == ['chat', '--help']
        if not choices:
            return None
        return f'      --agent-engine <ENGINE>\n          [possible values: {choices}]'
    monkeypatch.setattr(kiro_cli, '_run_kiro_probe', probe)
    assert kiro_cli.generation_engine_capabilities() == {'v3': available, 'version': version or None}


def test_wsl_does_not_probe_or_offer_the_experimental_engine(monkeypatch):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    monkeypatch.setattr(kiro_cli, '_run_kiro_probe', lambda args: pytest.fail('unexpected probe'))
    assert not kiro_cli.generation_engine_capabilities()['v3']

@pytest.mark.parametrize('kwargs', [{'read_only': True}, {'resume_id': 'existing'}])
def test_generation_cannot_handle_a_read_only_run_or_resume(tmp_path, kwargs):
    with pytest.raises(kiro_cli.KiroCliIncompatible, match='new build'):
        list(kiro_cli.run_kiro_stream('hello', str(tmp_path), v3_generation=True, **kwargs))


def test_only_named_v3_profile_reaches_cli(monkeypatch, tmp_path):
    import project_agent
    monkeypatch.setattr(kiro_cli, 'generation_engine_capabilities', lambda: {'v3': True, 'version': '3.8.0'})
    monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', lambda **kw: pytest.fail('V2-only lookup'))
    settings = {'agent': 'reviewer', 'tool_trust': 'all_tools', 'effort': 'high'}
    def prepare(path, preferences):
        assert path == tmp_path and preferences == settings
        return 'ncfb-demo-v3-generated'
    monkeypatch.setattr(project_agent, 'ensure_v3_generation_agent', prepare)
    monkeypatch.setattr(kiro_cli, 'ensure_project_agent', lambda *a, **kw: pytest.fail('unexpected V2 profile'))
    monkeypatch.setattr(kiro_cli, '_write_prompt_tempfile', lambda prompt: tmp_path / 'qa-prompt')
    (tmp_path / 'qa-prompt').write_text('hello', encoding='utf-8')
    monkeypatch.setattr(kiro_cli, 'build_kiro_command', lambda args, cwd: (args, False))
    calls = []

    def stop(argv, **kwargs):
        calls.append((argv, kwargs['shell']))
        raise OSError('fixture stopped before execution')
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', stop)
    with pytest.raises(OSError, match='fixture stopped'):
        list(kiro_cli.run_kiro_stream('hello', str(tmp_path), settings=settings, v3_generation=True))
    assert calls == [(['chat', '--agent-engine', 'v3', '--agent', 'ncfb-demo-v3-generated',
                       '--no-interactive', '--effort', 'high'], False)]


@pytest.mark.parametrize(('exc', 'message'), [
    (PermissionError(errno.EACCES, 'Permission denied', '/Users/someone/.local/bin/kiro-cli'),
     'Kiro could not be started: kiro-cli could not be run (permission denied).'),
    (FileNotFoundError(errno.ENOENT, 'No such file or directory', '/Users/someone/.local/bin/kiro-cli'),
     'Kiro could not be started: kiro-cli was not found.'),
], ids=['not-executable', 'missing'])
def test_a_kiro_cli_that_cannot_be_started_is_named_not_reported_as_a_write_problem(monkeypatch, tmp_path, exc, message):
    """A spawn's EACCES is about the program. Before, it reached
    client_error_message as an OSError and became the project-files
    write-permission advice."""
    monkeypatch.setattr(kiro_cli, 'ensure_project_agent', lambda *a, **kw: 'ncfb-project')
    monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', lambda **kw: '')
    monkeypatch.setattr(kiro_cli, '_write_prompt_tempfile', lambda prompt: tmp_path / 'qa-prompt')
    (tmp_path / 'qa-prompt').write_text('hello', encoding='utf-8')
    monkeypatch.setattr(kiro_cli, 'build_kiro_command', lambda args, cwd: (['/Users/someone/.local/bin/kiro-cli', *args], False))

    def fail(argv, **kwargs):
        raise exc
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', fail)
    with pytest.raises(kiro_cli.KiroCliNotStarted) as raised:
        list(kiro_cli.run_kiro_stream('hello', str(tmp_path), settings={'agent': '', 'tool_trust': 'files'}))
    assert raised.value.message == message and raised.value.errno == exc.errno
    assert isinstance(raised.value, OSError) and raised.value.__cause__ is exc
    assert errors.client_error_message(raised.value, 'fallback') == message
    assert not (tmp_path / 'qa-prompt').exists(), 'the prompt file is still removed'
