# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Import analysis must not install an agent in the selected folder."""
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

import errors
import import_analysis
import kiro_cli
import project_agent
import project_catalog
import project_service
import settings_service
from state import AppState


def _fingerprint(root):
    entries = {}
    for path in [root, *root.rglob('*')]:
        s = path.lstat()
        payload = (os.readlink(path) if stat.S_ISLNK(s.st_mode) else
                   hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(s.st_mode) else None)
        entries[path.relative_to(root).as_posix()] = (s.st_dev, s.st_ino, s.st_mode, s.st_mtime_ns, payload)
    return entries


CLI_CONFIG = {
    'type': 'vite', 'framework': 'react', 'language': 'typescript',
    'dev_command': 'pnpm run preview', 'dev_cwd': 'client', 'port_arg': 'cli:--port',
    'default_port': 4197, 'install_commands': [{'cmd': 'pnpm install', 'cwd': 'client'}],
    'main_files': ['client/src/main.tsx'], 'description': 'Counter with a reset button',
    'notes': 'Uses VITE_TITLE',
}


@pytest.mark.skipif(os.name == 'nt', reason='the import wizard is disabled on Windows')
@pytest.mark.parametrize('action', ['cancel', 'copy', 'link'])
def test_selection_leaves_the_source_untouched(tmp_path, monkeypatch, action):
    source = tmp_path / 'external' / 'counter'
    (source / 'client' / 'src').mkdir(parents=True)
    (source / 'package.json').write_text('{"name":"counter"}', encoding='utf-8')
    (source / 'client' / 'package.json').write_text('{"scripts":{"preview":"vite"}}', encoding='utf-8')
    main = source / 'client' / 'src' / 'main.tsx'
    main.write_text('export const title = import.meta.env.VITE_TITLE;', encoding='utf-8')
    (source / '.env.local').write_text('VITE_TITLE=fixture', encoding='utf-8')
    (source / '.kiro' / 'settings').mkdir(parents=True)
    (source / '.kiro' / 'settings' / 'mcp.json').write_text('{}', encoding='utf-8')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep.js').write_text('fixture', encoding='utf-8')
    (source / 'linked.js').symlink_to(outside / 'keep.js')
    (source / 'linked-dir').symlink_to(outside, target_is_directory=True)

    managed = tmp_path / 'managed'
    managed.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', managed)
    settings = tmp_path / 'app-settings.json'
    settings.write_text(json.dumps({'tool_trust': 'all_tools', 'model': 'fixture-model',
                                    'effort': 'high'}), encoding='utf-8')
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', settings)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: 'fixture-kiro')
    monkeypatch.setattr(kiro_cli, 'list_kiro_models', lambda: {'models': [{'model_name': 'fixture-model'}]})
    calls = []

    def chat(args, **kwargs):
        cwd = Path(kwargs['cwd'])
        agent = json.loads(project_agent.agent_file_for(cwd, read_only=True).read_text(encoding='utf-8'))
        files = _fingerprint(cwd)
        calls.append((cwd, args, agent, files))
        return subprocess.CompletedProcess(args, 0, json.dumps(CLI_CONFIG), '')

    monkeypatch.setattr(kiro_cli.subprocess, 'run', chat)
    before, outside_before = _fingerprint(source), _fingerprint(outside)
    events = [json.loads(chunk.removeprefix('data: ')) for chunk in
              project_service.analyze_project({'path': str(source)}, AppState())()]
    assert _fingerprint(source) == before
    assert _fingerprint(outside) == outside_before
    assert [e.get('status') for e in events] == ['analyzing', 'complete'], events
    config = events[-1]['config']
    assert config == {**CLI_CONFIG, 'source_path': str(source.resolve()), 'name': source.name}

    (cwd, args, agent, files), = calls
    assert not cwd.is_relative_to(source) and not cwd.exists()
    assert '--trust-tools=read,glob,grep' in args and '--trust-all-tools' not in args
    assert args[args.index('--agent') + 1] == agent['name']
    assert args[args.index('--effort') + 1] == 'high'
    assert agent['model'] == 'fixture-model' and agent['tools'] == ['read', 'glob', 'grep']
    assert not {'mcpServers', 'useLegacyMcpJson', 'includeMcpJson', 'allowedTools'} & agent.keys()
    assert all(v['allowedPaths'] == [str(cwd.resolve()) + '/**'] for v in agent['toolsSettings'].values())
    for name in ['package.json', 'client/package.json', 'client/src/main.tsx']:
        assert files[name][-1] == before[name][-1] and files[name][:2] != before[name][:2]
    assert not {'.env.local', '.kiro/settings/mcp.json', 'linked.js', 'linked-dir'} & files.keys()

    # Cancel after analysis dismisses the wizard without submitting an import.
    assert list(managed.iterdir()) == [] and project_catalog.get(source.name) is None
    if action != 'cancel':
        result = project_service.import_project(
            {'path': str(source), 'copy': action == 'copy', 'config': config}, AppState())
        imported = Path(result['path'])
        assert (imported / 'client/src/main.tsx').samefile(main) == (action == 'link')
        assert imported.is_symlink() == (action == 'link')
        assert _fingerprint(source) == before
        assert project_service.list_projects(AppState())[0]['config'] == config
    if action != 'link':  # Opening a confirmed link may persist project settings there.
        assert _fingerprint(source) == before
    assert _fingerprint(outside) == outside_before


@pytest.mark.parametrize('reply', ['none', 'invalid', 'backend', 'failure'])
def test_unusable_cli_reply_releases_workspace_before_terminal_event(tmp_path, monkeypatch, reply):
    source = tmp_path / 'counter'
    source.mkdir()
    (source / 'package.json').write_text(
        '{"scripts":{"dev":"vite"},"devDependencies":{"vite":"7"}}', encoding='utf-8')
    before = _fingerprint(source)
    workspaces = []
    fallback_paths = []
    detect = project_service.fallback_project_detection

    def run(_prompt, cwd, _state, **kwargs):
        workspaces.append(Path(cwd))
        assert kwargs['read_only'] and kwargs['timeout'] == 90
        if reply == 'failure':
            raise RuntimeError('Fixture failure')
        return {'none': None, 'invalid': {'dev_command': 'not-a-package-script'},
                'backend': {'has_backend': True}}[reply]

    def fallback(path):
        fallback_paths.append(path)
        return detect(path)

    monkeypatch.setattr(project_service, 'run_kiro_for_json', run)
    monkeypatch.setattr(project_service, 'fallback_project_detection', fallback)
    stream = project_service.analyze_project({'path': str(source)}, AppState())()
    assert json.loads(next(stream).removeprefix('data: '))['status'] == 'analyzing'
    assert not workspaces
    terminal = json.loads(next(stream).removeprefix('data: '))
    (workspace,) = workspaces
    assert not workspace.exists()
    stream.close()
    assert _fingerprint(source) == before
    if reply in {'none', 'invalid'}:
        assert fallback_paths == [workspace]
        assert terminal['status'] == 'complete' and terminal['config']['type'] == 'vite'
        assert terminal['config']['source_path'] == str(source.resolve())
    else:
        assert fallback_paths == []
        # An ApiError's own message reaches the client; an unexpected
        # exception's text stays in the log.
        assert terminal == {'error': 'Only frontend projects can be imported' if reply == 'backend'
                            else f'Could not analyze project. {errors.APP_LOG_HINT}'}


def test_fallback_does_not_invent_a_missing_dev_script(tmp_path):
    (tmp_path / 'package.json').write_text('{"scripts":{"build":"vite build"}}', encoding='utf-8')
    assert project_service.fallback_project_detection(tmp_path) is None


def test_workspace_stages_only_regular_analysis_inputs(tmp_path):
    source = tmp_path / 'counter'
    (source / 'src').mkdir(parents=True)
    (source / 'src' / 'App.vue').write_text('<template>fixture</template>', encoding='utf-8')
    (source / 'vite.config.ts').write_text('export default {};', encoding='utf-8')
    for excluded in ['.kiro', '.git', 'node_modules', 'dist', 'ncfb']:
        (source / excluded).mkdir()
        (source / excluded / 'ignore.js').write_text('fixture', encoding='utf-8')
    for name in ['.env.test.js', '.npmrc', 'private.pem', 'credentials.json']:
        (source / name).write_text('fixture', encoding='utf-8')
    outside = tmp_path / 'outside.js'
    outside.write_text('fixture', encoding='utf-8')
    (source / 'shared.js').hardlink_to(outside)
    if hasattr(os, 'mkfifo'):
        os.mkfifo(source / 'pipe.js')
    with (source / 'large.js').open('wb') as f:
        f.truncate(import_analysis._MAX_FILE_BYTES + 1)
    before = _fingerprint(source)
    with import_analysis.analysis_workspace(source) as workspace:
        assert set(_fingerprint(workspace)) == {'.', 'src', 'src/App.vue', 'vite.config.ts'}
    assert not workspace.exists()
    assert _fingerprint(source) == before


def test_work_directory_cannot_be_nested_inside_the_selection(tmp_path, monkeypatch):
    scratch = tmp_path / 'tmp'
    scratch.mkdir()
    monkeypatch.setattr(import_analysis.tempfile, 'tempdir', str(scratch))
    before = _fingerprint(tmp_path)
    with pytest.raises(ValueError, match='temporary directory'), import_analysis.analysis_workspace(tmp_path):
        pytest.fail('the selected folder must not be used for staging')
    assert _fingerprint(tmp_path) == before
