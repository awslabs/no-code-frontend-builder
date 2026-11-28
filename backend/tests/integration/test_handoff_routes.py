# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Handoff contents across real build/import, duplicate and catalog reload paths.

The CLI responses are synthetic. Nothing installs packages or starts a preview.
"""

import json
from pathlib import Path

import pytest

import app
import chat_log
import config
import kiro_integration
import process_manager
import project_files
import project_service
import settings_service
import snapshot_service
from state import AppState


def _events(response):
    assert response.status_code == 200, response.get_data(as_text=True)
    return [json.loads(line.removeprefix('data: ')) for line in
            response.get_data(as_text=True).splitlines() if line.startswith('data: ')]


@pytest.fixture
def projects(tmp_path, monkeypatch):
    directory = tmp_path / 'projects'
    directory.mkdir()
    for mod in (kiro_integration, project_files, project_service):
        monkeypatch.setattr(mod, 'PROJECTS_DIR', directory)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    return directory


def _read(path):
    return path.read_text(encoding='utf-8')


def _bundle(client, monkeypatch, root, body, expected_context):
    history_url = f'/api/projects/{root.name}/history'
    history = client.get(history_url).get_json()
    log = chat_log.read_entries(root)
    prompt_used = []

    def handoff_response(prompt, cwd, *args, **kwargs):
        assert Path(cwd).resolve() == root.resolve()
        prompt_used.append(prompt)
        yield 'Let me inspect the source and check the scripts.'
        yield f'# Project Handoff - {root.name}'
        yield ''
        yield body

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', handoff_response)
    events = _events(client.post(f'/api/projects/{root.name}/generate-handoff'))
    assert events[-1] == {'status': 'complete',
                          'files': ['HANDOFF.md', '.kiro/steering/project.md', 'TRANSCRIPT.md']}
    steering = _read(root / '.kiro/steering/project.md')
    transcript = _read(root / 'TRANSCRIPT.md')
    assert client.get(history_url).get_json()['versions'] == history['versions']
    assert chat_log.read_entries(root) == log
    # The transcript route renders a fresh timestamp in the introduction.
    readback = client.get(f'/api/projects/{root.name}/transcript').get_json()['markdown']
    assert transcript.splitlines()[3:] == readback.splitlines()[3:]
    assert expected_context in steering.lower() and expected_context in prompt_used[0].lower()
    assert _read(root / 'HANDOFF.md') == f'# Project Handoff - {root.name}\n\n{body}\n'
    assert 'package.json' in steering and 'index.html' in steering
    assert 'builder settings' in prompt_used[0].lower()
    return steering.lower(), transcript, history['versions']


@pytest.mark.parametrize('state_at_handoff', ['import', 'duplicate', 'reopened', 'reopened-duplicate'])
def test_handoff_on_imported_source(client, projects, tmp_path, monkeypatch, state_at_handoff):
    source = tmp_path / 'printroom'
    (source / 'src').mkdir(parents=True)
    (source / 'index.html').write_text('<div id="root"></div><script type="module" src="/src/main.jsx"></script>',
                                       encoding='utf-8')
    (source / 'package.json').write_text(json.dumps({
        'dependencies': {'react': '19', 'react-dom': '19'}, 'scripts': {'start': 'vite'},
        'devDependencies': {'vite': '7'},
    }), encoding='utf-8')
    (source / 'src/main.jsx').write_text(
        "import {createRoot} from 'react-dom/client'; import './queue.css';\n"
        "createRoot(document.querySelector('#root')).render(<h1>Print queue</h1>);", encoding='utf-8')
    (source / 'src/queue.css').write_text(':root { color-scheme: light; color: #126b61; }', encoding='utf-8')
    # Imports and duplicates can carry a past build's settings AND build metadata.
    settings_service.create_project_settings(source, {'component_lib': 'cloudscape', 'theme_mode': 'dark'})
    settings_service.update_project_metadata(source, {'creation_complete': '2026-01-01T00:00:00Z'})
    imported = client.post('/api/projects/import', json={
        'path': str(source), 'copy': True, 'config': {'type': 'vite', 'dev_command': 'npm start'},
    })
    assert imported.status_code == 200
    root = projects / imported.get_json()['project_id']
    snapshot_service.ensure_baseline_version(root)
    chat_log.append_entry(root, mode='ask', request='Where is the queue accent?',
                          reply='In src/queue.css.')
    with (root / 'src/queue.css').open('a', encoding='utf-8') as css:
        css.write('\nh1 { font-weight: bold; }\n')
    snapshot_service.ensure_baseline_version(root)

    if 'duplicate' in state_at_handoff:
        copy = client.post(f'/api/projects/{root.name}/duplicate', json={})
        root = projects / copy.get_json()['project_id']
    if 'reopened' in state_at_handoff:
        monkeypatch.setattr(app, 'app_state', AppState())
        assert root.name in {p['id'] for p in client.get('/api/projects').get_json()}

    assert 'color-scheme: light' in _read(root / 'src/queue.css')
    assert 'Print queue' in _read(root / 'src/main.jsx')
    body = 'Plain React renders the Print queue. `src/queue.css` sets a light scheme and #126b61.'
    context = 'was imported' if state_at_handoff == 'import' else 'run configuration for imported source'
    steering, transcript, versions = _bundle(client, monkeypatch, root, body, context)
    for unsupported in ('generated with', 'completed build', 'cloudscape', 'dark mode',
                        '#8b5cf6', '#ec4899', '#06b6d4', 'src/main.tsx', 'npm run dev'):
        assert unsupported not in steering
    assert [(v['version'], v['message']) for v in versions] == [(1, 'External changes'), (0, 'Imported')]
    for text in ('1 message and 2 versions', 'Where is the queue accent?', 'In src/queue.css.',
                 'v0', 'Imported', 'v1', 'External changes'):
        assert text in transcript
    assert not (source / 'HANDOFF.md').exists()


def test_handoff_on_generated_source(client, projects, tmp_path, monkeypatch):
    template = tmp_path / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'package.json').write_text('{"dependencies":{"react":"19","@mui/material":"7"}}', encoding='utf-8')
    (template / 'index.html').write_text('<html><body></body></html>', encoding='utf-8')
    monkeypatch.setattr(config, 'FRONTEND_TEMPLATE_DIR', template)
    monkeypatch.setattr(kiro_integration, '_install_dependencies', lambda *a: 'npm')
    monkeypatch.setattr(kiro_integration, '_start_dev_server', lambda *a: 12345)
    monkeypatch.setattr(kiro_integration, '_run_build_reflection', lambda *a, **kw: iter(()))
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', lambda *a, **kw: iter(()))

    def build_response(prompt, cwd, *args, **kwargs):
        (Path(cwd) / 'src/App.tsx').write_text(
            "import Button from '@mui/material/Button';\n"
            'export default function App() { return <Button>Reserve a kiln</Button>; }\n', encoding='utf-8')
        yield '[tool] Creating src/App.tsx'
        yield 'Added the kiln reservation button.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', build_response)
    built = _events(client.post('/api/build/stream', json={
        'name': 'kiln', 'requirements': 'Add a kiln reservation button.', 'theme_mode': 'light',
    }))
    assert built[-1] == {'status': 'complete', 'project_id': 'kiln'}, built
    root = projects / 'kiln'
    assert '@mui/material/Button' in _read(root / 'src/App.tsx')
    body = '`src/App.tsx` renders the Reserve a kiln button using `@mui/material/Button`.'
    steering, transcript, versions = _bundle(client, monkeypatch, root, body,
                                             'metadata records a completed no-code frontend builder build')
    assert all(value not in steering for value in ('imported', 'cloudscape', '#8b5cf6', 'dark mode'))
    assert [(v['version'], v['kind']) for v in versions] == [(0, 'build')]
    for text in ('1 message and 1 version', 'Add a kiln reservation button.', 'created v0',
                 'Added the kiln reservation button.', 'src/App.tsx'):
        assert text in transcript
