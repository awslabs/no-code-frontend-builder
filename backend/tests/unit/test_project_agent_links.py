# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The project agent file is never created, read or written through a link.

An imported repository (or an earlier agent run) can ship ``.kiro``,
``.kiro/agents`` or the agent file itself as a link to a host file. Writing
the rendered agent through it would overwrite that file (a shell profile, for
example) before the user has even confirmed the import. The project root may
be a link, as a linked import is. When the agent cannot be prepared, no run
starts, normal or read-only.
"""

import json
import os
import sys
from pathlib import Path

import pytest

import global_agent_config
import kiro_cli
import project_agent as pa
from settings_service import BUILTIN_DEFAULTS

pytestmark = pytest.mark.skipif(sys.platform == 'win32',
                                reason='symlink creation needs privileges on Windows')


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setattr(global_agent_config, 'USE_WSL', False)
    monkeypatch.setattr(pa, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'home')
    monkeypatch.setenv('KIRO_HOME', str(tmp_path / 'home' / '.kiro'))


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'package.json').write_text('{"name": "proj"}', encoding='utf-8')
    return root


@pytest.fixture
def outside(tmp_path):
    """Synthetic host files the project must never touch."""
    out = tmp_path / 'outside'
    out.mkdir()
    (out / '.zshrc').write_text('# my shell profile\n', encoding='utf-8')
    (out / 'notes.txt').write_text('keep me\n', encoding='utf-8')
    return out


def _tree(root: Path) -> dict[str, tuple[str, object]]:
    """Every entry under ``root`` with its type and content, for before/after checks."""
    out: dict[str, tuple[str, object]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = ('link', os.readlink(path))
            elif path.is_dir():
                out[rel] = ('dir', None)
            else:
                out[rel] = ('file', path.read_bytes())
    return out


def _plant(project: Path, outside: Path, level: str, *, read_only: bool = False) -> None:
    kiro = project / '.kiro'
    if level == '.kiro':
        kiro.symlink_to(outside, target_is_directory=True)
        return
    kiro.mkdir()
    if level == '.kiro/agents':
        (kiro / 'agents').symlink_to(outside, target_is_directory=True)
        return
    (kiro / 'agents').mkdir()
    target = outside / ('.zshrc' if level == 'file' else 'created-by-link.txt')
    pa.agent_file_for(project, read_only=read_only).symlink_to(target)


LEVELS = ['.kiro', '.kiro/agents', 'file', 'dangling-file']


# ---------------------------------------------------------------------------
# ensure_project_agent
# ---------------------------------------------------------------------------

def test_ordinary_project_gets_a_regular_agent_file(project):
    name = pa.ensure_project_agent(project, BUILTIN_DEFAULTS)
    target = pa.agent_file_for(project)
    assert name == 'ncfb-proj'
    assert target.is_file() and not target.is_symlink()
    assert json.loads(target.read_text(encoding='utf-8'))['name'] == 'ncfb-proj'
    assert sorted(p.name for p in target.parent.iterdir()) == ['ncfb-proj.json'], 'no temporary file left'
    # A rerender with different settings replaces the file in place.
    assert pa.ensure_project_agent(project, {**BUILTIN_DEFAULTS, 'model': 'model-b'}) == 'ncfb-proj'
    assert json.loads(target.read_text(encoding='utf-8'))['model'] == 'model-b'
    assert sorted(p.name for p in target.parent.iterdir()) == ['ncfb-proj.json']


def test_a_linked_project_root_is_allowed(tmp_path):
    source = tmp_path / 'source-repo'
    source.mkdir()
    (tmp_path / 'projects').mkdir()
    linked = tmp_path / 'projects' / 'linked'
    linked.symlink_to(source, target_is_directory=True)
    assert pa.ensure_project_agent(linked, BUILTIN_DEFAULTS) == 'ncfb-linked'
    written = source / '.kiro' / 'agents' / 'ncfb-linked.json'
    assert written.is_file() and not written.is_symlink()


def test_a_missing_project_root_is_not_created(tmp_path):
    gone = tmp_path / 'deleted-project'
    assert pa.ensure_project_agent(gone, BUILTIN_DEFAULTS) is None
    assert not gone.exists()


@pytest.mark.parametrize('read_only', [False, True])
@pytest.mark.parametrize('level', LEVELS)
def test_a_link_at_any_level_is_refused(project, outside, level, read_only):
    _plant(project, outside, level, read_only=read_only)
    before = _tree(outside)
    assert pa.ensure_project_agent(project, BUILTIN_DEFAULTS, read_only=read_only) is None
    assert _tree(outside) == before, 'nothing outside the project was created or changed'


def test_a_fifo_agent_file_is_refused_without_blocking(project):
    if not hasattr(os, 'mkfifo'):
        pytest.skip('no FIFOs on this platform')
    (project / '.kiro' / 'agents').mkdir(parents=True)
    os.mkfifo(pa.agent_file_for(project))
    assert pa.ensure_project_agent(project, BUILTIN_DEFAULTS) is None


# ---------------------------------------------------------------------------
# Callers: a failed preparation never starts kiro-cli
# ---------------------------------------------------------------------------

@pytest.fixture
def runner_calls(monkeypatch):
    calls: list = []
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', lambda *a, **k: calls.append(('Popen', a)))
    monkeypatch.setattr(kiro_cli.subprocess, 'run', lambda *a, **k: calls.append(('run', a)))
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/nonexistent/kiro-cli')
    return calls


@pytest.mark.parametrize('read_only', [False, True])
@pytest.mark.parametrize('level', LEVELS)
def test_run_kiro_stream_refuses_with_zero_runner_calls(project, outside, runner_calls, level, read_only):
    _plant(project, outside, level, read_only=read_only)
    before = _tree(outside)
    with pytest.raises(RuntimeError, match='Kiro was not started'):
        list(kiro_cli.run_kiro_stream('hi', str(project), settings=BUILTIN_DEFAULTS, read_only=read_only))
    assert runner_calls == []
    assert _tree(outside) == before


@pytest.mark.parametrize('read_only', [False, True])
@pytest.mark.parametrize('level', LEVELS)
def test_run_kiro_for_json_refuses_with_zero_runner_calls(project, outside, runner_calls, level, read_only):
    _plant(project, outside, level, read_only=read_only)
    before = _tree(outside)
    assert kiro_cli.run_kiro_for_json('hi', str(project), settings=BUILTIN_DEFAULTS, read_only=read_only) is None
    assert runner_calls == []
    assert _tree(outside) == before


def test_import_analysis_of_a_crafted_repo_leaves_host_files_alone(project, outside, runner_calls, monkeypatch):
    """The reported path: picking a folder starts analysis before any import
    decision, and the repo ships its read-only agent file as a link."""
    import project_service
    monkeypatch.setattr(project_service, 'load_prompt', lambda name: 'analyze')
    _plant(project, outside, 'file', read_only=True)
    before = _tree(outside)
    events = [json.loads(chunk.split('data: ', 1)[1])
              for chunk in project_service.analyze_project({'path': str(project)}, app_state=None)()]
    assert runner_calls == [], 'kiro-cli never ran'
    assert _tree(outside) == before
    assert events, 'analysis still answers (deterministic detection)'


def test_chat_edit_surfaces_the_refusal(project, outside, runner_calls, tmp_path, monkeypatch):
    import kiro_integration
    import settings_service
    from state import AppState
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    _plant(project, outside, '.kiro')
    before = _tree(outside)
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project), 'status': 'built',
                               'has_conversation': False})
    chunks = list(kiro_integration.chat_with_project('proj', {'message': 'Make it blue'}, state)())
    events = [json.loads(line[len('data: '):]) for chunk in chunks
              for line in chunk.strip().split('\n') if line.startswith('data: ')]
    assert any('Kiro was not started' in str(e.get('error', '')) for e in events), events
    assert runner_calls == []
    assert _tree(outside) == before


# ---------------------------------------------------------------------------
# All tools with legacy MCP: the project's own mcp.json
# ---------------------------------------------------------------------------
# The emulated default agent (no agent picked) has useLegacyMcpJson, so under
# all_tools kiro-cli loads <project>/.kiro/settings/mcp.json itself and the app
# reads it to trust its servers by name. A repository can ship that file, or
# its folder, as a link to a host file, or as a FIFO.

ALL_TOOLS = {**BUILTIN_DEFAULTS, 'tool_trust': 'all_tools', 'agent': ''}


def _write_mcp(path: Path, server: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'mcpServers': {server: {'command': server}}}), encoding='utf-8')


def _plant_mcp(project: Path, outside: Path, level: str) -> None:
    _write_mcp(outside / 'mcp.json', 'outside-srv')
    settings_dir = project / '.kiro' / 'settings'
    if level == '.kiro/settings':
        (project / '.kiro').mkdir()
        settings_dir.symlink_to(outside, target_is_directory=True)
    elif level == 'mcp.json':
        settings_dir.mkdir(parents=True)
        (settings_dir / 'mcp.json').symlink_to(outside / 'mcp.json')
    elif level == '.aws/amazonq':
        (project / '.aws').mkdir()
        (project / '.aws' / 'amazonq').symlink_to(outside, target_is_directory=True)
    else:
        raise AssertionError(level)


MCP_LEVELS = ['.kiro/settings', 'mcp.json', '.aws/amazonq']


@pytest.fixture
def read_spy(monkeypatch, outside):
    """Records every read of a file under the outside fixture."""
    reads: list[str] = []
    real = Path.read_text

    def spy(self, *args, **kwargs):
        if str(self.resolve()).startswith(str(outside.resolve())):
            reads.append(str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', spy)
    return reads


def test_an_ordinary_workspace_mcp_json_is_still_read_and_trusted(project):
    _write_mcp(project / '.kiro' / 'settings' / 'mcp.json', 'workspace-srv')
    assert pa.ensure_project_agent(project, ALL_TOOLS) == 'ncfb-proj'
    data = json.loads(pa.agent_file_for(project).read_text(encoding='utf-8'))
    assert data['allowedTools'] == ['@workspace-srv', 'web_search', 'web_fetch']
    assert data['useLegacyMcpJson'] is True


def test_the_users_global_mcp_json_is_still_read(project, tmp_path):
    # The user's own file is intentional configuration: a link there is theirs.
    real = tmp_path / 'dotfiles' / 'mcp.json'
    _write_mcp(real, 'global-srv')
    (Path.home() / '.kiro' / 'settings').mkdir(parents=True)
    (Path.home() / '.kiro' / 'settings' / 'mcp.json').symlink_to(real)
    assert pa.ensure_project_agent(project, ALL_TOOLS) == 'ncfb-proj'
    data = json.loads(pa.agent_file_for(project).read_text(encoding='utf-8'))
    assert data['allowedTools'] == ['@global-srv', 'web_search', 'web_fetch']


@pytest.mark.parametrize('level', MCP_LEVELS)
def test_a_linked_workspace_mcp_json_is_refused_before_it_is_read(project, outside, read_spy, level):
    _plant_mcp(project, outside, level)
    before = _tree(outside)
    assert pa.ensure_project_agent(project, ALL_TOOLS) is None
    assert read_spy == [], 'the outside file was never read'
    assert _tree(outside) == before
    assert not pa.agent_file_for(project).exists(), 'no agent naming the outside servers was written'


def test_a_fifo_workspace_mcp_json_is_refused_without_blocking(project):
    if not hasattr(os, 'mkfifo'):
        pytest.skip('no FIFOs on this platform')
    (project / '.kiro' / 'settings').mkdir(parents=True)
    os.mkfifo(project / '.kiro' / 'settings' / 'mcp.json')
    assert pa.ensure_project_agent(project, ALL_TOOLS) is None


@pytest.mark.parametrize('level', MCP_LEVELS)
def test_run_kiro_stream_refuses_a_linked_workspace_mcp_json(project, outside, runner_calls, read_spy, level):
    _plant_mcp(project, outside, level)
    before = _tree(outside)
    with pytest.raises(RuntimeError, match=r'Kiro was not started.*\.kiro/settings/mcp\.json'):
        list(kiro_cli.run_kiro_stream('hi', str(project), settings=ALL_TOOLS))
    assert runner_calls == []
    assert read_spy == []
    assert _tree(outside) == before


def test_include_mcp_json_agent_is_checked_too(project, outside, runner_calls, read_spy):
    # includeMcpJson is the newer name of the same kiro-cli field.
    (Path.home() / '.kiro' / 'agents').mkdir(parents=True)
    (Path.home() / '.kiro' / 'agents' / 'mine.json').write_text(
        json.dumps({'name': 'mine', 'tools': ['*'], 'includeMcpJson': True}), encoding='utf-8')
    settings = {**ALL_TOOLS, 'agent': 'mine'}
    _write_mcp(project / '.kiro' / 'settings' / 'mcp.json', 'workspace-srv')
    assert pa.ensure_project_agent(project, settings) == 'ncfb-proj'
    data = json.loads(pa.agent_file_for(project).read_text(encoding='utf-8'))
    assert data['allowedTools'] == ['web_search', 'web_fetch'], 'trust by name is unchanged'

    (project / '.kiro' / 'settings' / 'mcp.json').unlink()
    (project / '.kiro' / 'settings' / 'mcp.json').symlink_to(outside / '.zshrc')
    with pytest.raises(RuntimeError, match='Kiro was not started'):
        list(kiro_cli.run_kiro_stream('hi', str(project), settings=settings))
    assert runner_calls == []
    assert read_spy == []


@pytest.mark.parametrize('read_only', [False, True])
def test_default_and_read_only_renderings_never_load_mcp_json(project, outside, read_spy, read_only):
    """Neither rendering keeps a base agent's mcp.json loading, so a linked
    workspace file is never read by the app or handed to kiro-cli."""
    (Path.home() / '.kiro' / 'agents').mkdir(parents=True)
    (Path.home() / '.kiro' / 'agents' / 'mine.json').write_text(
        json.dumps({'name': 'mine', 'tools': ['*'], 'includeMcpJson': True, 'useLegacyMcpJson': True}),
        encoding='utf-8')
    _plant_mcp(project, outside, 'mcp.json')
    for settings in ({**BUILTIN_DEFAULTS, 'agent': 'mine'}, {**BUILTIN_DEFAULTS, 'agent': ''}):
        name = pa.ensure_project_agent(project, settings, read_only=read_only)
        assert name, 'the run is not refused: these renderings load no mcp.json'
        data = json.loads(pa.agent_file_for(project, read_only=read_only).read_text(encoding='utf-8'))
        assert 'includeMcpJson' not in data and 'useLegacyMcpJson' not in data
        assert 'mcpServers' not in data and 'allowedTools' not in data
    assert read_spy == []
