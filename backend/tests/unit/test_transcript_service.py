# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the Markdown transcript built from the chat log and version metadata."""

import time
from pathlib import Path

import pytest

import chat_log
import project_files
import snapshot_service
import transcript_service
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('v0')
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _edit(root: Path, content: str) -> None:
    time.sleep(0.005)
    (root / 'src' / 'App.tsx').write_text(content)


def test_empty_project_renders_placeholder(project):
    md = transcript_service.render_transcript(project, 'Demo')
    assert md.startswith('# Transcript — Demo')
    assert '0 messages and 0 versions' in md
    assert '_Nothing recorded yet._' in md


def test_transcript_renders_each_kind_in_order(project):
    v0 = snapshot_service.create_version(project, 'Initial build', 'build', files_modified=['src/App.tsx'])
    _edit(project, 'v1')
    snapshot_service.create_version(project, 'Make the header blue\nand bigger', 'edit',
                                    files_modified=['src/App.tsx', 'src/Header.tsx'],
                                    summary='Updated the header color and size.')
    _edit(project, 'v2')
    snapshot_service.create_version(project, 'Add charts', 'failed', files_modified=['src/Chart.tsx'])
    snapshot_service.restore_version(project, v0['timestamp'])

    md = transcript_service.render_transcript(project, 'Demo')

    # Sections in ascending version order
    assert md.index('## v0 — Initial build') < md.index('## v1 — Make the header blue') \
        < md.index('## v2 — Add charts') < md.index('## v3 — Rewind to v0')
    assert '4 versions' in md

    # Edit section: quoted multi-line request, files, summary
    assert '> Make the header blue\n> and bigger' in md
    assert '- `src/Header.tsx`' in md
    assert 'Updated the header color and size.' in md

    # Kind labels
    assert 'Chat edit (finished with errors)' in md
    assert 'Rewind · ' in md and 'content of v0' in md

    # Build sections don't get a quoted "request" block
    build_section = md.split('## v1')[0]
    assert '**Request**' not in build_section


def test_route_helper_returns_markdown_or_none(project):
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'name': 'Demo App', 'path': str(project)})
    snapshot_service.create_version(project, 'Initial build', 'build')

    result = transcript_service.get_project_transcript('proj', state)
    assert result['markdown'].startswith('# Transcript — Demo App')
    assert transcript_service.get_project_transcript('missing', state) is None


def test_chat_log_entries_render_in_order_around_standalone_versions(project):
    # Initial build: the brief and the reply, with the v0 it created.
    t0 = chat_log.now_iso()
    snapshot_service.create_version(project, 'Initial build', 'build', files_modified=['src/App.tsx'])
    chat_log.append_entry(project, mode='build', request='A field service app', reply='Built the app.',
                          time=t0, version=0, files=['src/App.tsx'])
    # A Build-mode question that changed nothing, then an Ask.
    chat_log.append_entry(project, mode='edit', request='Why is the header blue?',
                          reply='Because of the brand colour.')
    chat_log.append_entry(project, mode='ask', request='Where is the header defined?\nAnd the footer?',
                          reply='In src/App.tsx.')
    # A rewind no message created, then a failed edit.
    _edit(project, 'v1')
    snapshot_service.create_version(project, 'Rewind to v0', 'rewind')
    t3 = chat_log.now_iso()
    _edit(project, 'v2')
    snapshot_service.create_version(project, 'Make it red', 'failed', files_modified=['src/App.tsx'],
                                    summary='Last lines of the reply')
    chat_log.append_entry(project, mode='edit', request='Make it red', reply='Started, then failed.',
                          time=t3, version=2, files=['src/App.tsx'], errors=['Kiro exited with code 1'])

    md = transcript_service.render_transcript(project, 'Demo')

    assert '4 messages and 3 versions' in md
    order = ['## Initial build\n', '## Build mode — Why is the header blue?', '## Ask mode — Where is the header defined?',
             '## v1 — Rewind to v0', '## Build mode — Make it red']
    positions = [md.index(h) for h in order]
    assert positions == sorted(positions)
    # A version a message created is not repeated as its own section.
    assert '## v0' not in md and '## v2' not in md
    assert '> A field service app' in md and 'Built the app.' in md and 'created v0' in md
    assert 'Because of the brand colour.' in md and 'no files changed' in md
    assert '> Where is the header defined?\n> And the footer?' in md
    assert '- Kiro exited with code 1' in md and 'created v2' in md
    # The full reply replaces the version's clipped summary.
    assert 'Last lines of the reply' not in md
