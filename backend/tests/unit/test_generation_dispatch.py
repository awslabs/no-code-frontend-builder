# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import pytest

import kiro_cli

_DEFAULT_AGENT = kiro_cli._kiro_default_agent_name


@pytest.mark.parametrize(('version', 'choices', 'available'), [
    ('3.8.0', 'v2, v3', True), ('3.8.0', 'v2', False), ('3.8.0', 'v3', False),
    ('2.31.0', 'v2, v3', False), ('4.0.0', 'v2, v3', False), ('', '', False),
])
def test_generation_capabilities(monkeypatch, version, choices, available):
    import project_agent
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(project_agent, 'v3_default_agent_compatible', lambda name: True)
    def probe(args):
        if args == ['--version']:
            return f'kiro-cli {version}'
        assert args == ['chat', '--help'] and version.startswith('3.')
        return f'      --agent-engine <ENGINE>\n          [possible values: {choices}]'
    monkeypatch.setattr(kiro_cli, '_run_kiro_probe', probe)
    assert kiro_cli.generation_engine_capabilities() == {'v3': available, 'version': version or None}


@pytest.mark.parametrize('settings', [{'agent': 'custom'}, {'tool_trust': 'all_tools'}])
def test_generation_conflicts_refuse_before_probing(monkeypatch, settings):
    monkeypatch.setattr(kiro_cli, '_run_kiro_probe', lambda args: pytest.fail('unexpected probe'))
    with pytest.raises(kiro_cli.KiroCliIncompatible, match='default agent'):
        kiro_cli.require_v3_generation(settings)


@pytest.mark.parametrize(('rc', 'out', 'err', 'outcome'), [
    (1, '', 'error: No value associated with chat.defaultAgent\n', 'ok'),
    (0, 'my-agent (global)', '', 'cannot preserve'),
    (0, 'my-agent (workspace)', '', 'workspace-specific'),
    (0, '', '', 'Cannot verify'),
    (0, 'unknown-scope', '', 'Cannot verify'),
    (1, '', 'settings unreadable', 'Could not check'),
])
def test_preserve_configured_agent_or_refuse_on_lookup_error(monkeypatch, rc, out, err, outcome):
    import subprocess
    import project_agent
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, '_run_kiro_probe', lambda args: '3.8.0' if args == ['--version'] else
                        '  --agent-engine <ENGINE>\n    [possible values: v2, v3]')
    monkeypatch.setattr(project_agent, 'v3_default_agent_compatible', lambda name: not name)
    monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', _DEFAULT_AGENT)
    monkeypatch.setattr(kiro_cli.subprocess, 'run', lambda args, **kw: subprocess.CompletedProcess(args, rc, out, err))
    if outcome == 'ok':
        kiro_cli.require_v3_generation({})
    else:
        with pytest.raises(kiro_cli.KiroCliIncompatible, match=outcome):
            kiro_cli.require_v3_generation({})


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
    def workspace_default(*, strict, cwd):
        assert strict and cwd == str(tmp_path)
        return 'named-default'
    monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', workspace_default)
    def prepare(path, settings, *, default_agent_name):
        assert path == tmp_path and default_agent_name == 'named-default'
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
        list(kiro_cli.run_kiro_stream('hello', str(tmp_path), settings={'effort': 'high'}, v3_generation=True))
    assert calls == [(['chat', '--agent-engine', 'v3', '--agent', 'ncfb-demo-v3-generated',
                       '--no-interactive', '--effort', 'high'], False)]
