# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The per-project agent: carries the selected model and confines the file
tools to the project directory."""

import json
from pathlib import Path

import pytest

import global_agent_config
import project_agent as pa
import settings_service
from project_files import is_excluded, iter_project_files, project_fingerprint
from settings_service import BUILTIN_DEFAULTS, kiro_chat_args


@pytest.fixture(autouse=True)
def native_agent_home(tmp_path, monkeypatch):
    monkeypatch.setattr(global_agent_config, 'USE_WSL', False)
    monkeypatch.setattr(pa, 'USE_WSL', False)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'home')
    # ensure_project_agent never creates the project root itself.
    (tmp_path / 'proj').mkdir()


def _scope(project: Path) -> str:
    return str(project.resolve()).replace('\\', '/') + '/**'


def _rendered(project: Path) -> dict:
    return json.loads(pa.agent_file_for(project).read_text(encoding='utf-8'))


def test_agent_name_is_slugged_from_the_folder(tmp_path):
    assert pa.agent_name_for(tmp_path / 'My Shop (v2)') == 'ncfb-my-shop-v2'
    assert pa.agent_name_for(tmp_path / 'acme_portal') == 'ncfb-acme_portal'
    assert pa.agent_name_for(tmp_path / '---') == 'ncfb-project'


# ---------------------------------------------------------------------------
# Scope: file tools are confined to the project directory
# ---------------------------------------------------------------------------

def test_agent_is_rendered_even_without_a_model(tmp_path):
    project = tmp_path / 'proj'
    name = pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'agent': ''})
    assert name == 'ncfb-proj'
    data = _rendered(project)
    assert 'model' not in data, 'no selection means kiro-cli picks its own default model'
    assert data['tools'] == ['*']
    assert data['toolsSettings']['write'] == {'allowedPaths': [_scope(project)]}


def test_file_tools_are_scoped_to_the_absolute_project_path(tmp_path):
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'model': 'claude-sonnet-5'})
    data = _rendered(project)
    scope = _scope(project)
    assert scope.startswith('/') or scope[1:3] == ':/', 'the scope is absolute, not cwd-relative'
    for tool in ('read', 'write', 'glob', 'grep'):
        assert data['toolsSettings'][tool] == {'allowedPaths': [scope]}, tool
    assert data['toolsSettings']['shell']['allowedCommands'] == ['.*']
    shell_denied = data['toolsSettings']['shell']['deniedCommands']
    assert any('sudo' in c for c in shell_denied)
    assert any('git' in c and 'push' in c for c in shell_denied)
    assert any(r'rm\s' in c for c in shell_denied)
    assert '**' not in [p for t in ('read', 'write', 'glob', 'grep') for p in data['toolsSettings'][t]['allowedPaths']]
    assert 'trustAllTools' not in data
    assert 'allowedTools' not in data
    assert 'permissions' not in data, 'the V3 block is ignored by kiro-cli 2.x and must not suggest otherwise'
    assert 'scope the file tools to this project directory' in data['description']


@pytest.mark.parametrize('read_only', [False, True])
def test_the_description_does_not_promise_that_file_tools_stay_in_the_project(tmp_path, read_only):
    # The folder limit was verified on kiro-cli 2.x only; on 3.x the default
    # --trust-tools may not keep the file tools inside (see SECURITY.md).
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, BUILTIN_DEFAULTS, read_only=read_only)
    description = json.loads(pa.agent_file_for(project, read_only=read_only).read_text(encoding='utf-8'))['description']
    assert 'limited to this project' not in description
    assert ('Its settings scope the file tools to this project directory; '
            'on Kiro CLI 3.x that limit may not hold.') in description
    assert ('Read-only: its only tools are read, glob and grep.' in description) is read_only


def test_blanket_trust_is_stripped_from_a_user_agent(tmp_path):
    # The shape a user's agent typically has: everything pre-approved everywhere.
    agents_dir = Path.home() / '.kiro' / 'agents'
    agents_dir.mkdir(parents=True)
    (agents_dir / 'ankit.json').write_text(json.dumps({
        'name': 'ankit', 'model': 'claude-opus-4.6', 'prompt': 'Be terse.',
        'trustAllTools': True, 'tools': ['*'], 'allowedTools': ['*'],
        'toolsSettings': {'write': {'allowedPaths': ['**']}, 'shell': {'allowedCommands': ['.*']},
                          'subagent': {'availableAgents': ['reviewer']}},
        'useLegacyMcpJson': True, 'hooks': [], 'mcpServers': {'docs': {'command': 'docs-mcp'}},
        'permissions': {'rules': [{'capability': 'fs_write', 'effect': 'allow'}]},
    }))
    project = tmp_path / 'videoplayer-clone'
    project.mkdir()
    # Default preset (files and shell only): no MCP, no blanket trust, no V3 block.
    name = pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'model': 'gpt-5.6-sol', 'agent': 'ankit'})
    assert name == 'ncfb-videoplayer-clone'
    data = _rendered(project)
    # Kept: what makes the agent the user's.
    assert data['prompt'] == 'Be terse.'
    assert data['hooks'] == []
    assert data['tools'] == ['*']
    assert data['toolsSettings']['subagent'] == {'availableAgents': ['reviewer']}
    # Replaced or dropped: identity, model, and everything that widened trust.
    assert data['name'] == 'ncfb-videoplayer-clone' and data['model'] == 'gpt-5.6-sol'
    assert 'trustAllTools' not in data and 'allowedTools' not in data
    assert 'permissions' not in data, 'the V3 capability block must not pass through'
    assert 'mcpServers' not in data and 'useLegacyMcpJson' not in data, \
        'files and shell only starts no MCP servers'
    assert data['toolsSettings']['write'] == {'allowedPaths': [_scope(project)]}
    assert data['toolsSettings']['read'] == {'allowedPaths': [_scope(project)]}
    assert "based on the 'ankit' agent" in data['description']

    # All tools (experimental): the MCP servers are kept and pre-approved by
    # exact name, plus the web tools; still no blanket trust and no V3 block.
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'tool_trust': 'all_tools',
                                      'model': 'gpt-5.6-sol', 'agent': 'ankit'})
    allt = _rendered(project)
    assert allt['mcpServers'] == {'docs': {'command': 'docs-mcp'}}
    assert allt['useLegacyMcpJson'] is True
    assert allt['allowedTools'] == ['@docs', 'web_search', 'web_fetch']
    assert 'trustAllTools' not in allt and 'permissions' not in allt
    assert allt['toolsSettings']['write'] == {'allowedPaths': [_scope(project)]}


def test_user_agent_without_a_model_selection_loses_its_pin(tmp_path):
    agents_dir = Path.home() / '.kiro' / 'agents'
    agents_dir.mkdir(parents=True)
    (agents_dir / 'builder.json').write_text(json.dumps({'name': 'builder', 'model': 'claude-opus-4.6', 'tools': ['read']}))
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'agent': 'builder'})
    data = _rendered(project)
    assert 'model' not in data, "the app's model picker is the one control; empty means kiro-cli's default"
    assert data['tools'] == ['read']


def test_scope_uses_the_wsl_mount_path_on_windows(monkeypatch):
    monkeypatch.setattr(pa, 'USE_WSL', True)
    monkeypatch.setattr(Path, 'resolve', lambda self, strict=False: self)
    assert pa.project_scope_glob(Path(r'C:\Users\ann\Documents\No-Code Frontend Builder\projects\shop')) == \
        '/mnt/c/Users/ann/Documents/No-Code Frontend Builder/projects/shop/**'


def test_scope_has_no_trailing_slash_doubling(tmp_path):
    assert pa.project_scope_glob(tmp_path / 'proj').endswith('proj/**')
    assert '//' not in pa.project_scope_glob(tmp_path / 'proj').lstrip('/')


# ---------------------------------------------------------------------------
# Trust flag: with a project agent the "all_tools" preset emits no --trust-all-tools
# ---------------------------------------------------------------------------

def test_trust_all_flag_is_dropped_when_a_project_agent_carries_the_scope():
    # --trust-all-tools overrides toolsSettings.*.allowedPaths, so passing it
    # would undo the scope the agent file sets. all_tools relies on the agent's
    # own allowedTools instead.
    args = kiro_chat_args({**BUILTIN_DEFAULTS, 'tool_trust': 'all_tools'}, agent_override='ncfb-proj')
    assert args == ['chat', '--agent', 'ncfb-proj', '--no-interactive']
    assert not any(a.startswith('--trust') for a in args)


def test_other_presets_keep_their_flags_with_a_project_agent():
    # --trust-tools=<names> and the Ask-mode set do not override allowedPaths.
    assert kiro_chat_args({**BUILTIN_DEFAULTS, 'tool_trust': 'files_and_shell'}, agent_override='ncfb-proj') == [
        'chat', '--agent', 'ncfb-proj', '--no-interactive', '--trust-tools=read,write,shell,glob,grep,code']
    assert kiro_chat_args(BUILTIN_DEFAULTS, agent_override='ncfb-proj', read_only=True) == [
        'chat', '--agent', 'ncfb-proj', '--no-interactive', '--trust-tools=read,glob,grep']


def test_without_a_project_agent_the_historical_flag_remains():
    # kiro_chat_args itself still emits the preset's flag without an agent;
    # run_kiro_stream and run_kiro_for_json never get that far (see
    # test_unwritable_agent_file_refuses_the_run).
    assert kiro_chat_args(BUILTIN_DEFAULTS) == [
        'chat', '--no-interactive', '--trust-tools=read,write,shell,glob,grep,code']


def test_run_kiro_stream_passes_only_the_scoped_agent(tmp_path, monkeypatch):
    import io
    import kiro_cli
    import kiro_integration
    captured: dict = {}

    class FakeProc:
        stdout = io.StringIO('')
        returncode = 0
        def wait(self):
            return 0
        def poll(self):
            return 0

    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', lambda cmd, **kw: captured.setdefault('cmd', cmd) and FakeProc())
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    list(kiro_integration.run_kiro_stream('hello', str(tmp_path), None, settings=BUILTIN_DEFAULTS))
    agent = 'ncfb-' + tmp_path.name.lower()
    assert captured['cmd'] == ['/bin/kiro-cli', 'chat', '--agent', agent, '--no-interactive',
                               '--trust-tools=read,write,shell,glob,grep,code']
    assert _rendered(tmp_path)['toolsSettings']['write'] == {'allowedPaths': [_scope(tmp_path)]}


@pytest.mark.parametrize('runner', ['stream', 'json'])
def test_unwritable_agent_file_refuses_the_run(tmp_path, monkeypatch, runner):
    # Without the project agent, the run would fall back to the user's agent
    # and the command-line trust flag with no project path limit.
    import kiro_cli
    started: list = []

    def no_mkdir(self, *args, **kwargs):
        raise PermissionError('read-only project')
    monkeypatch.setattr(Path, 'mkdir', no_mkdir)
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', lambda *a, **k: started.append(a))
    monkeypatch.setattr(kiro_cli.subprocess, 'run', lambda *a, **k: started.append(a))
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    if runner == 'stream':
        with pytest.raises(RuntimeError, match='Kiro was not started'):
            list(kiro_cli.run_kiro_stream('hello', str(tmp_path), None, settings=BUILTIN_DEFAULTS))
    else:
        assert kiro_cli.run_kiro_for_json('hello', str(tmp_path), settings=BUILTIN_DEFAULTS) is None
    assert started == []


# ---------------------------------------------------------------------------
# Read-only rendering (Ask mode, design review, import analysis)
# ---------------------------------------------------------------------------

def test_read_only_tools_match_settings_service():
    assert pa.READ_ONLY_TOOLS == settings_service.READ_ONLY_TOOLS


@pytest.mark.parametrize('tool_trust', ['files_and_shell', 'all_tools'])
def test_read_only_agent_has_no_write_shell_or_mcp(tmp_path, tool_trust):
    # A user agent that pre-approves everything, as in the blanket-trust test.
    agents_dir = Path.home() / '.kiro' / 'agents'
    agents_dir.mkdir(parents=True)
    (agents_dir / 'ankit.json').write_text(json.dumps({
        'name': 'ankit', 'prompt': 'Be terse.', 'trustAllTools': True, 'tools': ['*'], 'allowedTools': ['*'],
        'toolsSettings': {'shell': {'allowedCommands': ['.*']}, 'subagent': {'availableAgents': ['x']}},
        'useLegacyMcpJson': True, 'mcpServers': {'docs': {'command': 'docs-mcp'}},
    }))
    project = tmp_path / 'proj'
    settings = {**BUILTIN_DEFAULTS, 'model': 'm', 'agent': 'ankit', 'tool_trust': tool_trust}
    name = pa.ensure_project_agent(project, settings, read_only=True)
    assert name == 'ncfb-proj-readonly'
    data = json.loads(pa.agent_file_for(project, read_only=True).read_text(encoding='utf-8'))
    assert data['name'] == 'ncfb-proj-readonly' and data['model'] == 'm'
    assert data['tools'] == ['read', 'glob', 'grep']
    assert set(data['toolsSettings']) == {'read', 'glob', 'grep'}, 'no write, shell or other tool settings'
    for tool in ('read', 'glob', 'grep'):
        assert data['toolsSettings'][tool] == {'allowedPaths': [_scope(project)]}
    for field in ('allowedTools', 'trustAllTools', 'mcpServers', 'useLegacyMcpJson'):
        assert field not in data, field
    assert data['prompt'] == 'Be terse.'
    assert 'Read-only' in data['description']
    assert not pa.agent_file_for(project).exists(), 'the edit agent is a separate file, left alone'


def test_read_only_agent_file_is_app_internal(tmp_path):
    rel = Path('.kiro/agents/ncfb-proj-readonly.json')
    assert pa.is_generated_agent_file(rel)
    assert is_excluded(rel)


def test_read_only_run_passes_the_read_only_agent(tmp_path, monkeypatch):
    import io
    import kiro_cli
    import kiro_integration
    captured: dict = {}

    class FakeProc:
        stdout = io.StringIO('')
        returncode = 0
        def wait(self):
            return 0
        def poll(self):
            return 0

    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', lambda cmd, **kw: captured.setdefault('cmd', cmd) and FakeProc())
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    list(kiro_integration.run_kiro_stream('q', str(tmp_path), None, settings=BUILTIN_DEFAULTS,
                                          resume_id='f83ccb29-790e-4213-a796-9e19e394b795', read_only=True))
    agent = 'ncfb-' + tmp_path.name.lower() + '-readonly'
    assert captured['cmd'] == ['/bin/kiro-cli', 'chat', '--resume-id', 'f83ccb29-790e-4213-a796-9e19e394b795', '--agent', agent, '--no-interactive',
                               '--trust-tools=read,glob,grep']


@pytest.mark.parametrize('runner', ['stream', 'json'])
def test_read_only_run_never_starts_without_its_agent(tmp_path, monkeypatch, runner):
    import kiro_cli
    started: list = []

    def no_mkdir(self, *args, **kwargs):
        raise PermissionError('read-only project')
    monkeypatch.setattr(Path, 'mkdir', no_mkdir)
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', lambda *a, **k: started.append(a))
    monkeypatch.setattr(kiro_cli.subprocess, 'run', lambda *a, **k: started.append(a))
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    if runner == 'stream':
        with pytest.raises(RuntimeError, match='read-only'):
            list(kiro_cli.run_kiro_stream('q', str(tmp_path), None, settings=BUILTIN_DEFAULTS, read_only=True))
    else:
        assert kiro_cli.run_kiro_for_json('q', str(tmp_path), settings=BUILTIN_DEFAULTS, read_only=True) is None
    assert started == [], 'without the read-only agent the user agent could pre-approve shell'


# ---------------------------------------------------------------------------
# Rendering lifecycle
# ---------------------------------------------------------------------------

def test_model_renders_a_project_local_agent(tmp_path):
    name = pa.ensure_project_agent(tmp_path / 'proj', {**BUILTIN_DEFAULTS, 'model': 'claude-sonnet-5'})
    assert name == 'ncfb-proj'
    data = _rendered(tmp_path / 'proj')
    assert data['name'] == 'ncfb-proj' and data['model'] == 'claude-sonnet-5'
    assert 'no-code-frontend-builder' in data['description']
    assert data['tools'] == ['*'], 'kiro-cli reads a missing tools list as no tools at all'
    assert not (tmp_path / 'home' / '.kiro').exists(), 'never writes into the global agents dir'


def test_user_agent_is_copied_with_identity_model_and_scope_replaced(tmp_path):
    home = tmp_path / 'home'
    (home / '.kiro' / 'agents').mkdir(parents=True)
    (home / '.kiro' / 'agents' / 'builder.json').write_text(json.dumps({
        'name': 'builder', 'model': 'claude-opus-4.6', 'prompt': 'Be terse.',
        'mcpServers': {'docs': {'command': 'docs-mcp'}}, 'tools': ['read', 'write'],
    }))
    name = pa.ensure_project_agent(tmp_path / 'proj', {**BUILTIN_DEFAULTS, 'model': 'gpt-5.6-sol', 'agent': 'builder'})
    data = _rendered(tmp_path / 'proj')
    assert name == 'ncfb-proj'
    assert data['model'] == 'gpt-5.6-sol' and data['name'] == 'ncfb-proj'
    assert data['prompt'] == 'Be terse.'
    assert 'mcpServers' not in data, 'files and shell only (the default) drops MCP servers'
    assert data['tools'] == ['read', 'write']
    assert "based on the 'builder' agent" in data['description']


def test_rerender_follows_settings_and_is_idempotent(tmp_path):
    proj = tmp_path / 'proj'
    pa.ensure_project_agent(proj, {**BUILTIN_DEFAULTS, 'model': 'a'})
    f = proj / '.kiro' / 'agents' / 'ncfb-proj.json'
    first = f.stat().st_mtime_ns
    pa.ensure_project_agent(proj, {**BUILTIN_DEFAULTS, 'model': 'a'})
    assert f.stat().st_mtime_ns == first, 'unchanged settings do not rewrite the file'
    pa.ensure_project_agent(proj, {**BUILTIN_DEFAULTS, 'model': 'b'})
    assert _rendered(proj)['model'] == 'b'
    pa.ensure_project_agent(proj, {**BUILTIN_DEFAULTS, 'model': ''})
    assert 'model' not in _rendered(proj)


def test_rerender_replaces_a_stale_wide_open_rendering(tmp_path):
    # Agents rendered by earlier app versions copied the user's blanket trust
    # into the project. The next run overwrites them with the scoped form.
    proj = tmp_path / 'proj'
    f = pa.agent_file_for(proj)
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({'name': 'ncfb-proj', 'trustAllTools': True, 'tools': ['*'], 'allowedTools': ['*'],
                             'toolsSettings': {'write': {'allowedPaths': ['**']}}, 'model': 'gpt-5.6-sol'}))
    pa.ensure_project_agent(proj, {**BUILTIN_DEFAULTS, 'model': 'gpt-5.6-sol'})
    data = _rendered(proj)
    assert 'trustAllTools' not in data and 'allowedTools' not in data
    assert data['toolsSettings']['write'] == {'allowedPaths': [_scope(proj)]}


def test_generated_agent_is_app_internal_but_steering_is_not(tmp_path):
    proj = tmp_path / 'proj'
    (proj / 'src').mkdir(parents=True)
    (proj / 'src' / 'App.tsx').write_text('x')
    (proj / '.kiro' / 'agents').mkdir(parents=True)
    (proj / '.kiro' / 'agents' / 'ncfb-proj.json').write_text('{}')
    (proj / '.kiro' / 'agents' / 'mine.json').write_text('{}')
    (proj / '.kiro' / 'steering').mkdir()
    (proj / '.kiro' / 'steering' / 'handoff.md').write_text('# steer')
    rels = {rel.as_posix() for _, rel in iter_project_files(proj)}
    assert 'src/App.tsx' in rels and '.kiro/steering/handoff.md' in rels and '.kiro/agents/mine.json' in rels
    assert '.kiro/agents/ncfb-proj.json' not in rels
    assert is_excluded(Path('.kiro/agents/ncfb-proj.json'))
    assert not is_excluded(Path('.kiro/steering/handoff.md'))
    before = project_fingerprint(proj)
    (proj / '.kiro' / 'agents' / 'ncfb-proj.json').write_text('{"model": "other"}')
    assert project_fingerprint(proj) == before


@pytest.mark.parametrize('tool_config', [{'tools': []}, {}])
def test_custom_agent_never_gains_wildcard_tools(tmp_path, tool_config):
    agents_dir = Path.home() / '.kiro' / 'agents'
    agents_dir.mkdir(parents=True)
    (agents_dir / 'restricted.json').write_text(json.dumps({
        'name': 'restricted', 'prompt': 'No tools allowed.', **tool_config,
    }))
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {'model': 'model-a', 'agent': 'restricted'})

    rendered = _rendered(project)
    assert rendered.get('tools') == tool_config.get('tools')
    assert ('tools' in rendered) == ('tools' in tool_config)
    assert rendered['prompt'] == 'No tools allowed.'


@pytest.mark.parametrize('content', [None, b'{broken', b'[]', b'null', b'"text"', b'\xff'])
def test_missing_or_invalid_selected_agent_fails_closed(tmp_path, content):
    if content is not None:
        agents_dir = Path.home() / '.kiro' / 'agents'
        agents_dir.mkdir(parents=True)
        (agents_dir / 'restricted.json').write_bytes(content)
    project = tmp_path / 'proj'

    with pytest.raises(global_agent_config.AgentConfigError, match='selected Kiro agent'):
        pa.ensure_project_agent(project, {'model': 'model-a', 'agent': 'restricted'})

    assert not pa.agent_file_for(project).exists()


def test_unreadable_selected_agent_does_not_replace_existing_rendering(tmp_path, monkeypatch):
    agents_dir = Path.home() / '.kiro' / 'agents'
    agents_dir.mkdir(parents=True)
    source = agents_dir / 'restricted.json'
    source.write_text('{"tools": []}')
    project = tmp_path / 'proj'
    settings = {'model': 'model-a', 'agent': 'restricted'}
    pa.ensure_project_agent(project, settings)
    target = pa.agent_file_for(project)
    previous = target.read_bytes()
    read_text = Path.read_text

    def deny_source(path, *args, **kwargs):
        if path == source:
            raise PermissionError('Access denied')
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', deny_source)
    with pytest.raises(global_agent_config.AgentConfigError, match='selected Kiro agent'):
        pa.ensure_project_agent(project, {**settings, 'model': 'model-b'})

    assert target.read_bytes() == previous


@pytest.mark.parametrize('runner', ['stream', 'json'])
def test_missing_agent_never_starts_kiro_or_creates_prompt_file(tmp_path, monkeypatch, runner):
    import kiro_cli
    import kiro_integration

    def unexpected(*args, **kwargs):
        pytest.fail('Missing agent must fail before creating prompts or spawning Kiro')

    monkeypatch.setattr(kiro_cli, '_write_prompt_tempfile', unexpected)
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', unexpected)
    monkeypatch.setattr(kiro_cli.subprocess, 'run', unexpected)
    settings = {'model': 'model-a', 'agent': 'missing'}
    with pytest.raises(global_agent_config.AgentConfigError):
        if runner == 'stream':
            list(kiro_integration.run_kiro_stream('hello', str(tmp_path), settings=settings))
        else:
            kiro_integration.run_kiro_for_json('hello', str(tmp_path), settings=settings)


# ---------------------------------------------------------------------------
# All tools (experimental): trust MCP servers by name + the web tools
# ---------------------------------------------------------------------------

def test_all_tools_preset_id_matches_settings_service():
    # project_agent keeps a local copy of the id to avoid an import cycle; this
    # guards the two from drifting apart.
    assert pa._ALL_TOOLS_PRESET == settings_service.TOOL_TRUST_ALL == 'all_tools'


def _write_agent(name, config):
    d = Path.home() / '.kiro' / 'agents'
    d.mkdir(parents=True, exist_ok=True)
    (d / f'{name}.json').write_text(json.dumps(config))


def test_all_tools_trusts_each_mcp_server_and_web_by_name(tmp_path):
    _write_agent('multi', {
        'name': 'multi', 'tools': ['*'],
        'mcpServers': {'aws-docs': {'command': 'x'}, 'builder': {'command': 'y'},
                       'builtin': {'command': 'z'}, 'glob*name': {'command': 'w'}},
    })
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'tool_trust': 'all_tools', 'agent': 'multi'})
    data = _rendered(project)
    # Each real server by exact name, plus the web tools. 'builtin' and any
    # name with a glob metacharacter are skipped (they would match built-ins).
    assert data['allowedTools'] == ['@aws-docs', '@builder', 'web_search', 'web_fetch']
    # The file tools stay scoped even though MCP/web are trusted.
    assert data['toolsSettings']['write'] == {'allowedPaths': [_scope(project)]}
    assert 'trustAllTools' not in data


def test_all_tools_reads_mcp_json_servers_when_legacy(tmp_path):
    # Emulated default agent (no agent picked, no kiro-cli default): all tools +
    # useLegacyMcpJson, so the user's mcp.json servers load and are trusted.
    (Path.home() / '.kiro' / 'settings').mkdir(parents=True)
    (Path.home() / '.kiro' / 'settings' / 'mcp.json').write_text(
        json.dumps({'mcpServers': {'global-srv': {'command': 'g'}}}))
    (Path.home() / '.aws' / 'amazonq').mkdir(parents=True)
    (Path.home() / '.aws' / 'amazonq' / 'mcp.json').write_text(
        json.dumps({'mcpServers': {'legacy-srv': {'command': 'l'}}}))
    project = tmp_path / 'proj'
    (project / '.kiro' / 'settings').mkdir(parents=True)
    (project / '.kiro' / 'settings' / 'mcp.json').write_text(
        json.dumps({'mcpServers': {'workspace-srv': {'command': 'w'}}}))
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'tool_trust': 'all_tools', 'agent': ''})
    data = _rendered(project)
    assert data['allowedTools'] == ['@global-srv', '@legacy-srv', '@workspace-srv',
                                    'web_search', 'web_fetch']
    assert data['useLegacyMcpJson'] is True


def test_files_and_shell_adds_no_trust_and_reads_no_mcp_json(tmp_path):
    (Path.home() / '.kiro' / 'settings').mkdir(parents=True)
    (Path.home() / '.kiro' / 'settings' / 'mcp.json').write_text(
        json.dumps({'mcpServers': {'global-srv': {'command': 'g'}}}))
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'tool_trust': 'files_and_shell', 'agent': ''})
    data = _rendered(project)
    assert 'allowedTools' not in data
    assert 'mcpServers' not in data and 'useLegacyMcpJson' not in data


# ---------------------------------------------------------------------------
# No agent picked -> the user's kiro-cli default agent (or an emulation)
# ---------------------------------------------------------------------------

def test_no_agent_falls_back_to_the_kiro_default_agent(tmp_path):
    _write_agent('ankit', {'name': 'ankit', 'prompt': 'From the default agent.',
                           'tools': ['*'], 'mcpServers': {'docs': {'command': 'x'}}})
    project = tmp_path / 'proj'
    # agent='' but the resolved kiro-cli default is 'ankit'.
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'tool_trust': 'all_tools', 'agent': ''},
                            default_agent_name='ankit')
    data = _rendered(project)
    assert data['prompt'] == 'From the default agent.'
    assert data['allowedTools'] == ['@docs', 'web_search', 'web_fetch']
    # The base name is only reflected in the description when the user picked it.
    assert 'based on' not in data['description']


def test_builtin_default_agent_is_emulated(tmp_path):
    # kiro-cli's default is the built-in kiro_default, which has no config file:
    # emulate what it loads (all tools + the user's mcp.json servers).
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'tool_trust': 'all_tools', 'agent': ''},
                            default_agent_name='kiro_default')
    data = _rendered(project)
    assert data['tools'] == ['*']
    assert data['useLegacyMcpJson'] is True
    assert data['allowedTools'] == ['web_search', 'web_fetch']  # no mcp.json present


def test_explicit_agent_still_fails_closed_even_with_a_default(tmp_path):
    # A default name does not rescue an unreadable explicitly-selected agent.
    project = tmp_path / 'proj'
    with pytest.raises(global_agent_config.AgentConfigError, match='selected Kiro agent'):
        pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'agent': 'ghost'},
                                default_agent_name='ankit')


# ---------------------------------------------------------------------------
# Shell block list and carried-over deny rules
# ---------------------------------------------------------------------------

def test_shell_block_list_denies_dangerous_and_merges_base(tmp_path):
    _write_agent('denyer', {'name': 'denyer', 'tools': ['*'],
                            'toolsSettings': {'shell': {'allowedCommands': ['.*'],
                                                        'deniedCommands': ['my-custom-rule']}}})
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'agent': 'denyer'})
    denied = _rendered(project)['toolsSettings']['shell']['deniedCommands']
    assert 'my-custom-rule' in denied
    assert sum('sudo' in c for c in denied) == 1, 'no duplicate built-in patterns'
    assert any('git' in c and 'push' in c for c in denied)
    assert any('npm' in c and 'publish' in c for c in denied)


def test_base_denied_paths_are_carried_into_the_scope(tmp_path):
    _write_agent('pathdeny', {'name': 'pathdeny', 'tools': ['*'],
                              'toolsSettings': {'write': {'allowedPaths': ['**'],
                                                          'deniedPaths': ['**/secrets/**']}}})
    project = tmp_path / 'proj'
    pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'agent': 'pathdeny'})
    write = _rendered(project)['toolsSettings']['write']
    assert write == {'allowedPaths': [_scope(project)], 'deniedPaths': ['**/secrets/**']}
