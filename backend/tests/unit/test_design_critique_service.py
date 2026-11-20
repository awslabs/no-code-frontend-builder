# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Design critique (the builder's Review tab).

A critique is a full Kiro agent run over the project's source and takes
minutes. These tests pin what makes that bearable and safe:

- the run is read-only: a review never writes the project;
- Kiro's tool activity is streamed as progress events so the UI can show
  the run is alive and what it is looking at;
- the result is saved, so reopening the tab shows the last review at once
  instead of starting another multi-minute run.
"""

import json
from pathlib import Path

import pytest

import design_critique_service as dcs
import kiro_integration
import project_files
import settings_service
from state import AppState


FINDING = {
    'severity': 'high', 'category': 'color', 'title': 'Low contrast',
    'description': 'Grey on white.', 'file': 'src/App.tsx', 'fix': 'Use text-gray-700.',
}


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default function App() { return <h1>Hi</h1> }\n')
    for mod in (kiro_integration, project_files):
        monkeypatch.setattr(mod, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(root), 'status': 'built', 'has_conversation': False})
    return root, state


def _events(gen):
    out = []
    for chunk in gen:
        for line in chunk.split('\n'):
            if line.startswith('data: '):
                out.append(json.loads(line[6:]))
    return out


def _fake_stream(lines, seen):
    def fake(prompt, cwd, app_state=None, **kw):
        seen.update(kw)
        yield from lines
    return fake


def test_the_review_runs_read_only(project, monkeypatch):
    _, state = project
    seen: dict = {}
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_stream([json.dumps([FINDING])], seen))
    _events(dcs.generate_critique_stream('proj', state))
    assert seen.get('read_only') is True, 'a design review must not be able to write the project'


# kiro-cli 2.33 prints this when it refuses a tool call under --no-interactive.
DENIED = ('[denied] tool permission approval is not supported in non-interactive mode. '
          'Use --trust-all-tools to auto-approve.')


def test_a_refused_tool_call_does_not_break_the_review(project, monkeypatch):
    # The 2026-10-20 failure: Kiro returned a valid array, but two refused
    # heredoc commands put "[denied] ..." lines in the output first.
    _, state = project
    lines = ['[tool] Running: python3 - <<EOF', DENIED, DENIED, json.dumps([FINDING])]
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_stream(lines, {}))
    events = _events(dcs.generate_critique_stream('proj', state))
    assert events[-1]['status'] == 'complete'
    assert events[-1]['findings'] == [FINDING]


@pytest.mark.parametrize('text', [
    '[note] something kiro-cli printed\n' + json.dumps([FINDING]),
    json.dumps([FINDING]) + '\n[note] printed after the answer',
    'See [1] below.\n' + json.dumps([FINDING], indent=2) + '\nDone [ok].',
])
def test_findings_are_found_past_stray_brackets(text):
    assert dcs._extract_findings(text) == [FINDING]


@pytest.mark.parametrize('text, expected', [
    (json.dumps([FINDING]), [FINDING]),
    ('```json\n' + json.dumps([FINDING]) + '\n```', [FINDING]),
    ('Here you go:\n' + json.dumps([FINDING]), [FINDING]),
    ('[]', []),
    ('no review here', None),
    ('[1, 2, 3]', []),
])
def test_existing_extraction_results_are_unchanged(text, expected):
    assert dcs._extract_findings(text) == expected


def test_tool_activity_is_streamed_as_progress_and_kept_out_of_the_answer(project, monkeypatch):
    _, state = project
    lines = [
        '[tool] Reading src/App.tsx',
        '⠋ Thinking...',
        '[tool] status: Completed',
        '[tool] Searching for "className" in src \x1b[2m(12 matches)\x1b[0m',
        json.dumps([FINDING]),
    ]
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_stream(lines, {}))
    events = _events(dcs.generate_critique_stream('proj', state))
    progress = [e['activity'] for e in events if e.get('status') == 'progress']
    assert progress == ['Reading src/App.tsx', 'Searching for "className" in src (12 matches)']
    assert events[-1]['status'] == 'complete' and events[-1]['findings'] == [FINDING]


def test_progress_activity_is_bounded_plain_text(project, monkeypatch):
    _, state = project
    lines = ['[tool] ' + 'x' * 1000 + '\x07\x1b]0;title\x07', json.dumps([FINDING])]
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_stream(lines, {}))
    events = _events(dcs.generate_critique_stream('proj', state))
    activity = next(e['activity'] for e in events if e.get('status') == 'progress')
    assert len(activity) <= 160
    assert all(ch.isprintable() for ch in activity)


def test_the_completed_review_is_saved_and_served(project, monkeypatch):
    root, state = project
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_stream([json.dumps([FINDING])], {}))
    events = _events(dcs.generate_critique_stream('proj', state))
    done = events[-1]
    assert done['status'] == 'complete' and isinstance(done.get('created_at'), str)

    saved = dcs.get_last_critique('proj', state)
    assert saved == {'findings': [FINDING], 'created_at': done['created_at']}
    assert (root / 'ncfb' / 'design-critique.json').is_file()


def test_no_saved_review_reads_as_none(project):
    _, state = project
    assert dcs.get_last_critique('proj', state) is None


def test_a_failed_run_keeps_the_previous_review(project, monkeypatch):
    _, state = project
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_stream([json.dumps([FINDING])], {}))
    _events(dcs.generate_critique_stream('proj', state))
    before = dcs.get_last_critique('proj', state)
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_stream(['not json at all'], {}))
    events = _events(dcs.generate_critique_stream('proj', state))
    assert 'error' in events[-1]
    assert dcs.get_last_critique('proj', state) == before


def test_a_corrupt_saved_review_reads_as_none(project):
    root, state = project
    (root / 'ncfb').mkdir()
    (root / 'ncfb' / 'design-critique.json').write_text('{"findings": "nope"')
    assert dcs.get_last_critique('proj', state) is None


def test_saved_findings_are_revalidated_on_read(project):
    root, state = project
    (root / 'ncfb').mkdir()
    bad = {'findings': [FINDING, {'title': 'no fix'}, 'junk'], 'created_at': '2026-10-07T00:00:00Z'}
    (root / 'ncfb' / 'design-critique.json').write_text(json.dumps(bad))
    assert dcs.get_last_critique('proj', state) == {'findings': [FINDING], 'created_at': '2026-10-07T00:00:00Z'}


def test_unknown_project_reads_as_none(tmp_path, monkeypatch):
    for mod in (kiro_integration, project_files):
        monkeypatch.setattr(mod, 'PROJECTS_DIR', tmp_path)
    assert dcs.get_last_critique('missing', AppState()) is None
    assert Path(tmp_path / 'missing').exists() is False
