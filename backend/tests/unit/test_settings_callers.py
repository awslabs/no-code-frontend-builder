# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every Kiro-backed service resolves project settings through the same call.

Three services once passed (project_id, app_state) to
effective_project_settings(project) and raised TypeError on every request;
the routes surfaced that as 500 / "Failed to generate ..." in the UI.
"""

import json
from pathlib import Path

import pytest

import design_critique_service
import handoff_service
import kiro_integration
import project_files
import settings_service
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src' / 'components').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default function App() { return <h1>Hi</h1> }\n')
    (root / 'src' / 'components' / 'Badge.tsx').write_text(
        'export function Badge({ label, tone }: { label: string; tone: string }) { return <span>{label}</span> }\n')
    (root / 'package.json').write_text('{"name": "p", "dependencies": {"react": "1"}}')
    # resolve_project_path() reads PROJECTS_DIR from project_files;
    # kiro_integration still reads its own copy.
    for mod in (kiro_integration, project_files):
        monkeypatch.setattr(mod, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(root), 'status': 'built', 'has_conversation': False})
    return root, state


def _events(gen):
    out = []
    for chunk in (gen() if callable(gen) else gen):
        for line in chunk.split('\n'):
            if line.startswith('data: '):
                out.append(json.loads(line[6:]))
    return out


def test_critique_resolves_settings(project, monkeypatch):
    root, state = project
    seen: dict = {}

    def fake_stream(prompt, cwd, app_state=None, **kw):
        seen.update(cwd=cwd, settings=kw.get('settings'))
        yield '[{"id": "c1", "severity": "minor", "title": "Low contrast", "description": "d", "location": "App", "suggestion": "s"}]'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    events = _events(design_critique_service.generate_critique_stream('proj', state))
    assert not any('error' in e for e in events), events
    assert events[-1]['status'] == 'complete'
    assert seen['settings'] is not None and Path(seen['cwd']) == root


def test_handoff_resolves_settings(project, monkeypatch):
    root, state = project
    seen: dict = {}

    def fake_stream(prompt, cwd, app_state=None, **kw):
        seen.update(cwd=cwd, settings=kw.get('settings'))
        yield 'Done.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    events = _events(handoff_service.generate_handoff_stream('proj', state))
    assert not any('error' in e for e in events), events
    assert seen['settings'] is not None and Path(seen['cwd']) == root


def test_architecture_resolves_settings(project, monkeypatch):
    import architecture_service
    root, state = project
    seen: dict = {}

    def fake_stream(prompt, cwd, app_state=None, **kw):
        seen.update(cwd=cwd, settings=kw.get('settings'))
        yield '# Architecture'
        yield 'One paragraph.'

    monkeypatch.setattr(architecture_service, 'run_kiro_stream', fake_stream)
    gen = architecture_service.generate_architecture('proj', {}, state)
    assert gen is not None
    events = _events(gen)
    assert seen['settings'] is not None and Path(seen['cwd']) == root
    assert not any('error' in e for e in events), events


def test_critique_survives_tool_progress_lines(project, monkeypatch):
    """kiro-cli 2.21 emits '[tool] ...' progress lines; the greedy bracket
    extractor must not anchor on them."""
    import design_critique_service
    root, state = project

    def fake_stream(prompt, cwd, app_state=None, **kw):
        yield '[tool] Reading src/App.tsx'
        yield '[warn] failed to set model'
        yield '> analyse the app'
        yield '[{"severity": "high", "category": "consistency", "title": "T", "description": "d", "file": "src/App.tsx", "fix": "do x"}]'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    events = _events(design_critique_service.generate_critique_stream('proj', state))
    assert events[-1].get('status') == 'complete', events
    assert len(events[-1]['findings']) == 1


def test_handoff_excludes_tool_and_echo_lines(project, monkeypatch):
    import handoff_service
    root, state = project

    def fake_stream(prompt, cwd, app_state=None, **kw):
        yield '[tool] Writing HANDOFF.md'
        yield '> generate a handoff'
        yield '# Handoff'
        yield 'Real content.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    events = _events(handoff_service.generate_handoff_stream('proj', state))
    assert not any('error' in e for e in events), events
    written = (root / 'HANDOFF.md').read_text()
    assert '[tool]' not in written and '> generate' not in written
    assert 'Real content.' in written


def test_handoff_writes_steering_file_and_reports_it(project, monkeypatch):
    """A handoff run writes .kiro/steering/project.md with templated content,
    and the 'complete' event lists every file it actually wrote.

    Guards the coverage gap where the steering write (and transcript) are
    best-effort: a swallowed failure would otherwise go unnoticed because the
    UI reported a fixed success string regardless of what landed.
    """
    import handoff_service
    root, state = project

    def fake_stream(prompt, cwd, app_state=None, **kw):
        yield '# Project Handoff — proj'
        yield 'Body paragraph.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    events = _events(handoff_service.generate_handoff_stream('proj', state))

    assert not any('error' in e for e in events), events

    steering = root / '.kiro' / 'steering' / 'project.md'
    assert steering.exists(), 'steering file was not written'
    content = steering.read_text()
    assert content.startswith('# Project Steering — proj')
    assert 'This is a single-page React application built with Vite' in content

    complete = events[-1]
    assert complete['status'] == 'complete'
    # HANDOFF.md is mandatory; steering landed; transcript is best-effort but
    # the fixture has version metadata, so all three are reported.
    assert '.kiro/steering/project.md' in complete['files']
    assert 'HANDOFF.md' in complete['files']


def test_handoff_transcript_includes_the_chat_log(project, monkeypatch):
    """TRANSCRIPT.md in the bundle has the conversation, not just versions:
    an Ask answer, which never creates a version, must be in it."""
    import chat_log
    import handoff_service
    root, state = project
    chat_log.append_entry(root, mode='ask', request='Where is the header?', reply='In src/App.tsx.')

    def fake_stream(prompt, cwd, app_state=None, **kw):
        yield '# Project Handoff — proj'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    events = _events(handoff_service.generate_handoff_stream('proj', state))
    assert 'TRANSCRIPT.md' in events[-1]['files']
    transcript = (root / 'TRANSCRIPT.md').read_text(encoding='utf-8')
    assert '## Ask mode — Where is the header?' in transcript
    assert 'In src/App.tsx.' in transcript
    # The handoff's own Kiro run is not a chat message.
    assert len(chat_log.read_entries(root)) == 1
