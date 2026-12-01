# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json
import os
from pathlib import Path

import pytest

import project_agent as pa


@pytest.fixture
def roots(tmp_path, monkeypatch):
    project = tmp_path / 'Demo [UI]'
    project.mkdir()
    global_agents = tmp_path / 'home' / '.kiro' / 'agents'
    global_agents.mkdir(parents=True)
    monkeypatch.setattr(pa, 'USE_WSL', False)
    monkeypatch.setattr(pa, 'global_agent_directory', lambda: global_agents)
    monkeypatch.delenv('KIRO_HOME', raising=False)
    monkeypatch.delenv('KIRO_AGENT_CONFIG_DIR', raising=False)
    return project, global_agents


def test_native_files_only_profile(roots):
    project, _ = roots
    name = pa.ensure_v3_generation_agent(project, {'model': 'claude-sonnet-4.6'})
    assert name == 'ncfb-demo-ui-v3-generated'
    path = project / pa.AGENT_DIR / f'{name}.json'
    assert pa.is_generated_agent_file(path.relative_to(project))
    agent = json.loads(path.read_text(encoding='utf-8'))
    assert set(agent) == {
        'name', 'description', 'model', 'tools', 'permissions', 'includeMcpJson', 'includePowers',
    }
    assert agent['name'] == name and agent['model'] == 'claude-sonnet-4.6'
    assert not agent['includeMcpJson'] and not agent['includePowers']
    assert agent['tools'] == ['read_file', 'list_directory', 'fs_write', 'str_replace']
    rules = agent['permissions']['rules']
    for cap in ('fs_read', 'fs_write'):
        assert {'capability': cap, 'effect': 'allow', 'match': ['./**']} in rules
        assert {'capability': cap, 'effect': 'deny', 'exclude': ['./**']} in rules
    assert {'capability': 'fs_write', 'effect': 'deny', 'match': ['./.kiro/**']} in rules
    blocked = {r['capability'] for r in rules if r == {'capability': r['capability'], 'effect': 'deny'}}
    assert blocked == {'shell', 'web_search', 'web_fetch', 'mcp', 'power', 'subagent',
                       'skill', 'context', 'diagnostics', 'sandbox_network'}
    assert len(rules) == 5 + len(blocked)


def test_preserves_other_agents_and_only_rewrites_on_change(roots, monkeypatch):
    project, global_agents = roots
    other_files = [pa.agent_file_for(project), pa.agent_file_for(project, read_only=True),
                   global_agents / 'personal.json']
    other_files[0].parent.mkdir(parents=True)
    for path in other_files:
        path.write_text('{}\n', encoding='utf-8')
    writes = []
    atomic = pa.write_text_atomic

    def record(path, text, *, root):
        writes.append((path, root))
        atomic(path, text, root=root)

    monkeypatch.setattr(pa, 'write_text_atomic', record)
    name = pa.ensure_v3_generation_agent(project, {})
    profile = project / pa.AGENT_DIR / f'{name}.json'
    assert 'model' not in json.loads(profile.read_text(encoding='utf-8'))
    assert pa.ensure_v3_generation_agent(project, {}) == name
    assert writes == [(profile, project)]
    assert pa.ensure_v3_generation_agent(project, {'model': 'model-a'}) == name
    assert writes == [(profile, project)] * 2
    assert all(path.read_text(encoding='utf-8') == '{}\n' for path in other_files)


@pytest.mark.parametrize('model', ['--flag', ['model-a']])
def test_invalid_model_does_not_prepare_a_profile(roots, model):
    project, _ = roots
    assert pa.ensure_v3_generation_agent(project, {'model': model}) is None
    assert not (project / '.kiro').exists()


@pytest.mark.parametrize('alternate_home', [False, True])
def test_v3_ignores_global_default_hooks_and_v2_preferences(roots, monkeypatch, alternate_home):
    project, agents = roots
    home = project.parent / 'alternate' if alternate_home else agents.parent
    if alternate_home:
        monkeypatch.setenv('KIRO_HOME', str(home))
    files = {
        home / 'settings' / 'cli.json': b'{"chat.defaultAgent":"reviewer"}',
        home / 'agents' / 'reviewer.json': b'{"name":"reviewer","tools":["read"],"prompt":"Review notes."}',
        home / 'hooks' / 'note.json': b'{"name":"note","enabled":false}',
    }
    name = pa.ensure_v3_generation_agent(project, {'model': 'model-a'})
    assert name == 'ncfb-demo-ui-v3-generated'
    target = project / pa.AGENT_DIR / f'{name}.json'
    expected = target.read_bytes()
    target.unlink()
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    with monkeypatch.context() as patch:
        def local_only(method):
            def guarded(path, *args, **kwargs):
                assert not path.is_relative_to(home), 'V3 must not scan global configuration'
                return method(path, *args, **kwargs)
            return guarded
        patch.setattr(pa, 'load_global_agent', lambda *_: pytest.fail('V3 must not load a base agent'))
        patch.setattr(Path, 'iterdir', local_only(Path.iterdir))
        patch.setattr(Path, 'read_text', local_only(Path.read_text))
        assert pa.ensure_v3_generation_agent(project, {
            'agent': 'reviewer', 'tool_trust': 'all_tools', 'model': 'model-a',
        }) == name
    assert target.read_bytes() == expected
    assert all(path.read_bytes() == content for path, content in files.items())


def test_workspace_hooks_refuse_before_profile_write(roots):
    project, _ = roots
    hooks = project / '.kiro' / 'hooks'
    hooks.mkdir(parents=True)
    (hooks / 'example.json').write_text('{}', encoding='utf-8')
    assert pa.ensure_v3_generation_agent(project, {}) is None
    assert not (project / pa.AGENT_DIR).exists()


def test_refuses_missing_root_and_global_destination(roots):
    project, global_agents = roots
    missing = project / 'absent'
    assert pa.ensure_v3_generation_agent(missing, {}) is None and not missing.exists()
    assert pa.ensure_v3_generation_agent(global_agents.parent.parent, {}) is None
    assert list(global_agents.iterdir()) == []
    assert pa.ensure_v3_generation_agent(global_agents, {}) is None
    assert list(global_agents.iterdir()) == []


def test_effective_global_agent_directory_must_not_overlap_the_project(roots, monkeypatch):
    project, _ = roots
    monkeypatch.setenv('KIRO_HOME', str(project / '.kiro'))
    assert pa.ensure_v3_generation_agent(project, {}) is None
    assert not (project / '.kiro').exists()
    nested = project.parent / 'alternate' / 'agents' / 'nested'
    nested.mkdir(parents=True)
    monkeypatch.setenv('KIRO_HOME', str(nested.parent.parent))
    assert pa.ensure_v3_generation_agent(nested, {}) is None
    assert not (nested / '.kiro').exists()


def test_global_destination_is_refused_under_an_alternate_spelling(roots):
    _, agents = roots
    home = agents.parent.parent
    alias = home.with_name(home.name.upper())
    if not alias.exists() or not alias.samefile(home):
        pytest.skip('requires a case-insensitive filesystem')
    assert pa.ensure_v3_generation_agent(alias, {}) is None
    assert list(agents.iterdir()) == []


def test_wsl_remains_unsupported_without_global_lookup(roots, monkeypatch):
    project, _ = roots
    monkeypatch.setattr(pa, 'USE_WSL', True)
    monkeypatch.setattr(pa, 'global_agent_directory', lambda: pytest.fail('must not start WSL'))
    assert pa.ensure_v3_generation_agent(project, {}) is None
    assert not (project / '.kiro').exists()


def test_agent_lookup_override_must_still_select_project_directory(roots, monkeypatch):
    project, global_agents = roots
    monkeypatch.setenv('KIRO_AGENT_CONFIG_DIR', str(global_agents))
    assert pa.ensure_v3_generation_agent(project, {}) is None
    assert not (project / '.kiro').exists() and not list(global_agents.iterdir())
    monkeypatch.setenv('KIRO_AGENT_CONFIG_DIR', str(project / pa.AGENT_DIR))
    assert pa.ensure_v3_generation_agent(project, {}) == 'ncfb-demo-ui-v3-generated'


@pytest.mark.skipif(os.name == 'nt', reason='symlink creation needs privileges on Windows')
@pytest.mark.parametrize('entry', ['.kiro', '.kiro/agents', '.kiro/agents/ncfb-demo-ui-v3-generated.json'])
def test_linked_profile_path_is_refused(roots, entry):
    project, global_agents = roots
    path = project / entry
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == '.json':
        dest = global_agents / 'marker.txt'
        dest.write_bytes(b'unchanged')
    else:
        dest = global_agents
    path.symlink_to(dest, target_is_directory=dest.is_dir())
    assert pa.ensure_v3_generation_agent(project, {}) is None
    assert path.is_symlink()
    if dest.is_file():
        assert dest.read_bytes() == b'unchanged'
    else:
        assert list(dest.iterdir()) == []
