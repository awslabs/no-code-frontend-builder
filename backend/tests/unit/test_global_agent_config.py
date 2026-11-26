# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Discovery and model overrides must read the same native or WSL configs."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

import global_agent_config as agents
import kiro_cli
import kiro_integration
import project_agent


@pytest.fixture(autouse=True)
def isolated_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, 'USE_WSL', False)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'native-home')
    monkeypatch.setattr(kiro_cli, '_kiro_agents_cache', {'result': None, 'at': 0.0})
    monkeypatch.setattr(kiro_cli, '_kiro_default_agent_name', lambda: 'restricted')
    # ensure_project_agent never creates the project root itself.
    (tmp_path / 'project').mkdir()


def write_agent(home, name, config):
    directory = home / '.kiro' / 'agents'
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f'{name}.json').write_text(json.dumps(config))
    return directory


def test_native_home_discovery_and_read_share_config_names(tmp_path, monkeypatch):
    write_agent(Path.home(), 'filename', {'name': 'restricted', 'tools': [], 'description': ' Mine '})
    run = Mock(side_effect=AssertionError('Native agent reads must not invoke WSL'))
    monkeypatch.setattr(agents.subprocess, 'run', run)

    assert kiro_integration.list_kiro_agents() == {'agents': [{
        'name': 'restricted', 'scope': 'Global', 'description': 'Mine', 'default': True,
    }]}
    project = tmp_path / 'project'
    project_agent.ensure_project_agent(project, {'model': 'model-a', 'agent': 'restricted'})
    assert json.loads(project_agent.agent_file_for(project).read_text())['tools'] == []
    run.assert_not_called()


def test_wsl_discovery_and_rendering_ignore_windows_home(tmp_path, monkeypatch):
    native_home = Path.home()
    write_agent(native_home, 'restricted', {'tools': ['*'], 'prompt': 'Windows config'})
    linux_config = {'tools': [], 'prompt': 'Linux config', 'description': 'WSL agent'}
    wsl_directory = write_agent(tmp_path / 'linux-home', 'restricted', linux_config)
    monkeypatch.setattr(agents, 'USE_WSL', True)
    run = Mock(return_value=subprocess.CompletedProcess(
        [], 0, stdout=f'{wsl_directory}\r\n', stderr='',
    ))
    monkeypatch.setattr(agents.subprocess, 'run', run)
    monkeypatch.setattr(Path, 'home', lambda: pytest.fail('WSL must not read Windows Path.home()'))

    assert kiro_integration.list_kiro_agents()['agents'] == [{
        'name': 'restricted', 'scope': 'Global', 'description': 'WSL agent', 'default': True,
    }]
    project = tmp_path / 'project'
    project_agent.ensure_project_agent(project, {'model': 'model-a', 'agent': 'restricted'})
    rendered = json.loads(project_agent.agent_file_for(project).read_text())
    assert rendered['tools'] == []
    assert rendered['prompt'] == 'Linux config'
    assert run.call_count == 2
    for call in run.call_args_list:
        assert call.args[0] == ['wsl.exe', 'bash', '-lc', 'wslpath -w "$HOME/.kiro/agents"']
        assert call.kwargs['shell'] is False
        assert call.kwargs['timeout'] == 15
    assert json.loads((native_home / '.kiro/agents/restricted.json').read_text())['tools'] == ['*']


@pytest.mark.parametrize('result', [
    subprocess.CompletedProcess([], 1, stdout='', stderr='WSL unavailable'),
    subprocess.CompletedProcess([], 0, stdout='', stderr=''),
    subprocess.CompletedProcess([], 0, stdout='unexpected\noutput\n', stderr=''),
    subprocess.TimeoutExpired('wsl.exe', 15),
    FileNotFoundError('wsl.exe'),
])
def test_wsl_lookup_failure_never_falls_back_to_windows_home(tmp_path, monkeypatch, result):
    write_agent(Path.home(), 'restricted', {'tools': ['*']})
    monkeypatch.setattr(agents, 'USE_WSL', True)
    run = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
    monkeypatch.setattr(agents.subprocess, 'run', run)

    assert kiro_integration.list_kiro_agents() == {'agents': []}
    project = tmp_path / 'project'
    with pytest.raises(agents.AgentConfigError, match='WSL'):
        project_agent.ensure_project_agent(project, {'model': 'model-a', 'agent': 'restricted'})
    assert not project_agent.agent_file_for(project).exists()


def test_missing_wsl_config_never_uses_matching_windows_agent(tmp_path, monkeypatch):
    write_agent(Path.home(), 'restricted', {'tools': ['*']})
    monkeypatch.setattr(agents, 'USE_WSL', True)
    monkeypatch.setattr(agents.subprocess, 'run', Mock(return_value=subprocess.CompletedProcess(
        [], 0, stdout=str(tmp_path / 'missing-linux-agents'), stderr='',
    )))

    assert kiro_integration.list_kiro_agents() == {'agents': []}
    with pytest.raises(agents.AgentConfigError, match='selected Kiro agent'):
        agents.load_global_agent('restricted')


def test_malformed_configs_do_not_break_discovery():
    write_agent(Path.home(), 'restricted', {'tools': [], 'description': {'invalid': True}})
    write_agent(Path.home(), 'array', [])
    write_agent(Path.home(), 'number', 42)
    write_agent(Path.home(), 'bad-name', {'name': ['not', 'a', 'string']})
    write_agent(Path.home(), 'unsafe', {'name': '--flag'})

    assert kiro_integration.list_kiro_agents() == {'agents': [{
        'name': 'restricted', 'scope': 'Global', 'description': '', 'default': True,
    }]}


def test_discovery_cache_does_not_hide_deleted_selected_config(tmp_path):
    directory = write_agent(Path.home(), 'restricted', {'tools': []})
    assert kiro_integration.list_kiro_agents()['agents']
    (directory / 'restricted.json').unlink()

    with pytest.raises(agents.AgentConfigError, match='selected Kiro agent'):
        project_agent.ensure_project_agent(
            tmp_path / 'project', {'model': 'model-a', 'agent': 'restricted'},
        )
