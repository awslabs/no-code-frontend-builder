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


@pytest.mark.parametrize(('settings', 'default_name'), [
    ({'agent': 'custom'}, None), ({'tool_trust': 'all_tools'}, ''),
    ({'tool_trust': 'unknown'}, ''), ({}, 'custom-default'), ({}, 'kiro_default'),
    ({'model': '--flag'}, ''), ({'model': ['model-a']}, ''),
])
def test_incompatible_settings_do_not_prepare_a_profile(roots, settings, default_name, monkeypatch):
    project, _ = roots
    monkeypatch.setattr(pa, 'load_global_agent', lambda *_: pytest.fail('must not load a base agent'))
    assert pa.ensure_v3_generation_agent(project, settings, default_agent_name=default_name) is None
    assert not (project / '.kiro').exists()


@pytest.mark.parametrize('fields', [
    {},
    {'description': 'Example', 'prompt': '', 'excludedTools': [], 'permissions': {'rules': []},
     'toolsSettings': {'shell': {'deniedCommands': ['sample'], 'allowedCommands': ['example']}}},
])
def test_compatible_implicit_default_is_verified_not_inherited(roots, fields, monkeypatch):
    project, agents = roots
    source = agents / 'plain.json'
    original = json.dumps({'name': 'plain', 'tools': ['*'], **fields}).encode()
    source.write_bytes(original)
    other = agents / 'different.json'
    other.write_text('{"tools":["read"]}', encoding='utf-8')
    reads: list[Path] = []
    read_text = Path.read_text

    def record_read(path, *args, **kwargs):
        if path.parent == agents:
            reads.append(path)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', record_read)
    monkeypatch.setattr(pa, 'load_global_agent', lambda _: pytest.fail('no second scan'))
    assert pa.v3_default_agent_compatible('plain')
    assert sorted(reads) == sorted([source, other])
    name = pa.ensure_v3_generation_agent(project, {'model': 'model-a'}, default_agent_name='plain')
    assert name == 'ncfb-demo-ui-v3-generated'
    rendered = json.loads((project / pa.AGENT_DIR / f'{name}.json').read_text(encoding='utf-8'))
    assert rendered['model'] == 'model-a' and '*' not in rendered['tools']
    assert 'toolsSettings' not in rendered and 'prompt' not in rendered
    assert pa.ensure_v3_generation_agent(project, {'agent': 'plain'}, default_agent_name='plain') is None
    assert sorted(reads) == sorted([source, other] * 2) and source.read_bytes() == original


@pytest.mark.parametrize('change', [
    {'tools': []}, {'tools': ['read']}, {'tools': ['*', 'shell']}, {'excludedTools': ['fs_write']},
    {'permissions': {'rules': [{'capability': 'fs_read', 'effect': 'ask'}]}},
    {'permissions': {'policies': []}}, {'policies': ['read-workspace']},
    {'toolsSettings': {'write': {'allowedPaths': ['./src/**']}}},
    {'toolsSettings': {'read': {'deniedPaths': ['notes']}}}, {'toolsSettings': {'fs_write': {}}},
    {'toolsSettings': {'shell': {'unknownPolicy': False}}}, {'toolsSettings': {'shell': {'deniedCommands': 1}}},
    {'allowedTools': ['read']}, {'includePowers': True}, {'mcpServers': {'example': {}}},
    {'prompt': 'Keep the documentation unchanged.'}, {'resources': ['file://notes.md']},
    {'hooks': [{'name': 'review'}]}, {'futurePermissions': {}}, {'model': 'specific-model'},
])
def test_uncertain_or_constrained_default_is_not_substituted(roots, change):
    project, agents = roots
    source = agents / 'plain.json'
    original = json.dumps({'tools': ['*'], **change}).encode()
    source.write_bytes(original)
    assert not pa.v3_default_agent_compatible('plain')
    assert pa.ensure_v3_generation_agent(project, {}, default_agent_name='plain') is None
    assert not (project / '.kiro').exists() and source.read_bytes() == original


@pytest.mark.parametrize(('other', 'content'), [
    ('plain.json', 'invalid json'), ('plain.json', '{"tools":["read"],"tools":["*"]}'),
    ('other.json', '{"name":"plain","tools":["read"]}'), ('plain.md', 'Example'),
])
def test_unreadable_or_ambiguous_identity_refused(roots, other, content):
    _, agents = roots
    (agents / 'plain.json').write_text('{"tools":["*"]}', encoding='utf-8')
    (agents / other).write_text(content, encoding='utf-8')
    assert not pa.v3_default_agent_compatible('plain')


def test_global_preflight_refuses_hooks_unknown_environment_or_read_error(roots, monkeypatch):
    _, agents = roots
    (agents / 'plain.json').write_text('{"tools":["*"]}', encoding='utf-8')
    assert pa.v3_default_agent_compatible('') and not pa.v3_default_agent_compatible('absent')
    hooks = agents.parent / 'hooks'
    hooks.mkdir()
    marker = hooks / 'example.json'
    marker.write_text('{}', encoding='utf-8')
    assert not pa.v3_default_agent_compatible('') and not pa.v3_default_agent_compatible('plain')
    marker.unlink()
    monkeypatch.setenv('KIRO_AGENT_CONFIG_DIR', str(agents.parent / 'other'))
    assert not pa.v3_default_agent_compatible('plain')
    monkeypatch.delenv('KIRO_AGENT_CONFIG_DIR')

    def unavailable(*args, **kwargs):
        raise PermissionError('unavailable')

    monkeypatch.setattr(Path, 'read_text', unavailable)
    assert not pa.v3_default_agent_compatible('plain')
    monkeypatch.setattr(pa, 'USE_WSL', True)
    assert not pa.v3_default_agent_compatible('')


@pytest.mark.skipif(os.name == 'nt', reason='symlink creation needs privileges on Windows')
def test_linked_or_special_global_profile_refused_before_loader(roots, monkeypatch):
    project, agents = roots
    marker = project / 'example.json'
    marker.write_text('{"tools":["*"]}', encoding='utf-8')
    profile = agents / 'plain.json'
    profile.symlink_to(marker)
    monkeypatch.setattr(pa, 'load_global_agent', lambda _: pytest.fail('unsafe global scan'))
    assert not pa.v3_default_agent_compatible('plain')
    profile.unlink()
    os.mkfifo(profile)
    assert not pa.v3_default_agent_compatible('plain')


def test_render_rechecks_implicit_default_after_preflight(roots):
    project, agents = roots
    source = agents / 'plain.json'
    source.write_text('{"tools":["*"]}', encoding='utf-8')
    assert pa.v3_default_agent_compatible('plain')
    source.write_text('{"tools":["read_file"]}', encoding='utf-8')
    assert pa.ensure_v3_generation_agent(project, {}, default_agent_name='plain') is None
    assert not (project / '.kiro').exists()


@pytest.mark.parametrize('scope', ['global', 'workspace'])
def test_standalone_hooks_refuse_before_profile_write(roots, scope):
    project, global_agents = roots
    hooks = (global_agents.parent if scope == 'global' else project / '.kiro') / 'hooks'
    hooks.mkdir(parents=True)
    (hooks / 'example.json').write_text('{}', encoding='utf-8')
    assert pa.ensure_v3_generation_agent(project, {}) is None
    assert not (project / pa.AGENT_DIR).exists()


def test_refuses_missing_root_global_destination_or_ambiguous_home(roots, monkeypatch):
    project, global_agents = roots
    missing = project / 'absent'
    assert pa.ensure_v3_generation_agent(missing, {}) is None and not missing.exists()
    assert pa.ensure_v3_generation_agent(global_agents.parent.parent, {}) is None
    assert list(global_agents.iterdir()) == []
    monkeypatch.setenv('KIRO_HOME', str(project / 'another-home'))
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
