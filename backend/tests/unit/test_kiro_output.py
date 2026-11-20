# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the shared Kiro output filter and run-and-collect helpers."""

import pytest

import kiro_integration
import project_files
from kiro_output import is_kiro_noise, run_kiro_collect, prepare_kiro_project
from state import AppState


# ---------------------------------------------------------------------------
# is_kiro_noise
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('line', [
    '⠋ Thinking...',
    '⠏ working',
    '● step',
    '↳ substep',
    '╭─────╮',
    '│ boxed │',
    '╰─────╯',
    '├── tree',
    '└── leaf',
    '── rule',
    '[tool] Reading src/App.tsx',
    '[warn] failed to set model',
    '[denied] tool permission approval is not supported in non-interactive mode. '
    'Use --trust-all-tools to auto-approve.',
    '> echoed prompt',
    '>',
    '   > indented echo',
    '  [tool] indented tool line',
])
def test_noise_lines_are_filtered(line):
    assert is_kiro_noise(line) is True


@pytest.mark.parametrize('line', [
    '# Project Handoff — demo',
    'Real prose content.',
    'Error: something the assistant said',   # anchored: only prefixes match
    'a > b comparison',                       # '>' not at line start
    '1. [tool] mentioned mid-line',
    '',                                       # blank is not "noise" (caller decides)
    '   ',
])
def test_content_lines_are_kept(line):
    assert is_kiro_noise(line) is False


# ---------------------------------------------------------------------------
# run_kiro_collect
# ---------------------------------------------------------------------------

def test_run_kiro_collect_filters_noise_and_keeps_blanks(monkeypatch, tmp_path):
    seen: dict = {}

    def fake_stream(prompt, cwd, app_state=None, settings=None, exit_info=None):
        seen.update(prompt=prompt, cwd=cwd, settings=settings, exit_info=exit_info)
        yield '[tool] Reading src/App.tsx'
        yield '⠙ spinner'
        yield '# Heading'
        yield ''
        yield 'Body line.'
        yield '> prompt echo'
        yield '>'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    lines = list(run_kiro_collect('do it', str(tmp_path), settings={'k': 1}))
    assert lines == ['# Heading', '', 'Body line.']
    assert seen['prompt'] == 'do it' and seen['cwd'] == str(tmp_path)
    assert seen['settings'] == {'k': 1}


def test_run_kiro_collect_forwards_exit_info(monkeypatch, tmp_path):
    def fake_stream(prompt, cwd, app_state=None, settings=None, exit_info=None):
        if exit_info is not None:
            exit_info['exit_code'] = 0
        yield 'ok'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    info: dict = {}
    assert list(run_kiro_collect('p', str(tmp_path), exit_info=info)) == ['ok']
    assert info == {'exit_code': 0}


def test_run_kiro_collect_yields_raw_unstripped_lines(monkeypatch, tmp_path):
    def fake_stream(prompt, cwd, app_state=None, settings=None, exit_info=None):
        yield '  indented content  '

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    assert list(run_kiro_collect('p', str(tmp_path))) == ['  indented content  ']


# ---------------------------------------------------------------------------
# prepare_kiro_project
# ---------------------------------------------------------------------------

@pytest.fixture
def app_settings(tmp_path, monkeypatch):
    import settings_service
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    return tmp_path


def test_prepare_registered_project_uses_entry_path(tmp_path, monkeypatch, app_settings):
    root = tmp_path / 'linked-elsewhere'
    root.mkdir()
    (root / 'package.json').write_text('{"dependencies": {"react": "1"}}')
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(root), 'status': 'built'})

    prepared = prepare_kiro_project('proj', state)
    assert prepared is not None
    project, path, settings = prepared
    assert project['id'] == 'proj'
    assert path == root
    assert isinstance(settings, dict) and settings


def test_prepare_unregistered_project_falls_back_to_projects_dir(tmp_path, monkeypatch, app_settings):
    projects = tmp_path / 'projects'
    (projects / 'orphan').mkdir(parents=True)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)
    state = AppState()

    prepared = prepare_kiro_project('orphan', state)
    assert prepared is not None
    project, path, settings = prepared
    assert project is None
    assert path == projects / 'orphan'
    assert isinstance(settings, dict)


def test_prepare_missing_project_returns_none(tmp_path, monkeypatch, app_settings):
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path / 'projects')
    assert prepare_kiro_project('ghost', AppState()) is None
