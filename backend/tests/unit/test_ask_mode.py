# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Ask mode: read-only Kiro runs that answer questions without touching the project."""
import errno
import json
import logging
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_integration
from errors import InvalidRequest
from kiro_cli import KiroAgentNotPrepared, KiroCliNotStarted
import project_files
import settings_service
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default function App() { return <h1>Hi</h1> }\n')
    (root / 'package.json').write_text('{"name": "p", "dependencies": {"react": "1"}}')
    monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', tmp_path)
    # Path resolution reads PROJECTS_DIR from project_files (the resolver's
    # home); patching only the consumer modules would let unregistered-id
    # lookups fall back to the real projects directory.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    return root


def _state(project_path: Path, has_conversation: bool = False) -> AppState:
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built',
                               'has_conversation': has_conversation})
    return state


def _events(gen) -> list[dict]:
    out = []
    for chunk in gen():
        for line in chunk.split('\n'):
            if line.startswith('data: '):
                out.append(json.loads(line[6:]))
    return out


class TestReadOnlyArgs:
    def test_read_only_replaces_preset(self):
        settings = {**settings_service.BUILTIN_DEFAULTS, 'tool_trust': 'all_tools'}
        args = settings_service.kiro_chat_args(settings, read_only=True)
        assert '--trust-tools=read,glob,grep' in args
        assert '--trust-all-tools' not in args
        assert not any(a.startswith('--trust-tools=') and 'write' in a for a in args)

    def test_read_only_wins_over_files_and_shell(self):
        settings = {**settings_service.BUILTIN_DEFAULTS, 'tool_trust': 'files_and_shell'}
        args = settings_service.kiro_chat_args(settings, read_only=True)
        assert args.count('--trust-tools=read,glob,grep') == 1
        assert sum(a.startswith('--trust') for a in args) == 1

    def test_default_is_unchanged(self):
        args = settings_service.kiro_chat_args(settings_service.BUILTIN_DEFAULTS)
        assert '--trust-tools=read,write,shell,glob,grep,code' in args
        assert '--trust-all-tools' not in args

    def test_read_only_is_not_a_user_preset(self):
        assert 'read_only' not in settings_service.TOOL_TRUST_PRESETS
        with pytest.raises(ValueError):
            settings_service.validate_settings({'tool_trust': 'read_only'})

    def test_run_kiro_stream_passes_read_only(self, tmp_path):
        captured = {}

        def fake_build(args, cwd=None):
            captured['args'] = args
            return (['true'], None)

        import io
        import kiro_cli
        with patch.object(kiro_cli, 'build_kiro_command', side_effect=fake_build), \
             patch.object(kiro_cli.subprocess, 'Popen') as popen:
            popen.return_value.stdout = io.StringIO('')
            popen.return_value.wait.return_value = 0
            popen.return_value.returncode = 0
            list(kiro_integration.run_kiro_stream('q', str(tmp_path), settings=settings_service.BUILTIN_DEFAULTS, read_only=True))
        assert '--trust-tools=read,glob,grep' in captured['args']
        assert '--trust-all-tools' not in captured['args']


class TestAskProject:
    def test_clean_run_cuts_no_version_and_returns_answer(self, project):
        state = _state(project)
        seen: dict = {}

        def fake_stream(prompt, cwd, app_state=None, resume_id=None, model='', settings=None, read_only=False,
                        exit_info=None):
            seen.update(prompt=prompt, resume_id=resume_id, read_only=read_only)
            yield 'The header lives in src/App.tsx.'
            yield '[tool] Searching for h1 in src'
            yield 'It uses an h1.'

        with patch.object(kiro_integration, 'run_kiro_stream', side_effect=fake_stream):
            gen = kiro_integration.ask_project('proj', {'message': 'Where is the header?'}, state)
            events = _events(gen)

        assert seen['read_only'] is True
        assert seen['resume_id'] is None
        assert 'Do NOT modify' in seen['prompt'] and seen['prompt'].endswith('Where is the header?')
        assert events[0] == {'status': 'processing', 'mode': 'ask'}
        assert events[-1]['status'] == 'complete'
        assert events[-1]['answer'] == 'The header lives in src/App.tsx.\nIt uses an h1.'
        assert not any(e.get('status') in ('version', 'warning', 'restarting') for e in events)
        assert not (project / '.history').exists()
        assert state.get_project('proj')['has_conversation'] is False
        # The question and the whole answer are kept for the transcript.
        import chat_log
        [entry] = chat_log.read_entries(project)
        assert entry['mode'] == 'ask' and entry['request'] == 'Where is the header?'
        assert entry['reply'] == 'The header lives in src/App.tsx.\nIt uses an h1.'
        assert entry['version'] is None and entry['files'] == [] and entry['errors'] == []

    def test_continues_the_recorded_conversation(self, project):
        state = _state(project, has_conversation=True)
        state.get_project('proj')['kiro_session_id'] = 'f83ccb29-790e-4213-a796-9e19e394b795'
        seen: dict = {}

        def fake_stream(prompt, cwd, app_state=None, resume_id=None, model='', settings=None, read_only=False,
                        exit_info=None):
            seen['resume_id'] = resume_id
            yield 'ok'

        with patch.object(kiro_integration, 'run_kiro_stream', side_effect=fake_stream):
            _events(kiro_integration.ask_project('proj', {'message': 'why?'}, state))
        assert seen['resume_id'] == 'f83ccb29-790e-4213-a796-9e19e394b795'
        assert state.get_project('proj')['kiro_session_id'] == 'f83ccb29-790e-4213-a796-9e19e394b795'

    def test_drift_cuts_edit_version_and_warns(self, project):
        state = _state(project)

        def sneaky_stream(prompt, cwd, app_state=None, resume_id=None, model='', settings=None, read_only=False,
                          exit_info=None):
            yield 'Sure, done.'
            time.sleep(0.01)
            (Path(cwd) / 'src' / 'App.tsx').write_text('changed')

        with patch.object(kiro_integration, 'run_kiro_stream', side_effect=sneaky_stream):
            events = _events(kiro_integration.ask_project('proj', {'message': 'change it'}, state))

        warning = [e for e in events if e.get('status') == 'warning']
        assert len(warning) == 1
        assert warning[0]['version']['kind'] == 'edit'
        assert warning[0]['version']['message'] == 'Unexpected change during Ask'
        assert 'rewind' in warning[0]['message']
        assert (project / '.history').exists()
        assert events[-1]['status'] == 'complete'
        import chat_log
        [entry] = chat_log.read_entries(project)
        assert entry['version'] == warning[0]['version']['version']
        assert any('Files changed during Ask' in e for e in entry['errors'])

    @pytest.mark.parametrize('exc, expected', [
        (RuntimeError('/Users/someone/proj kiro exploded'), kiro_integration.ASK_FAILED_MESSAGE),
        (OSError(errno.EACCES, 'Permission denied', '/Users/someone/proj/.kiro'),
         "The app doesn't have permission to write the project files. Check the folder's permissions."),
        (KiroAgentNotPrepared('Could not prepare the read-only Kiro agent for this project.'),
         'Could not prepare the read-only Kiro agent for this project.'),
        (KiroCliNotStarted(errno.ENOENT, 'Kiro could not be started: kiro-cli was not found.'),
         'Kiro could not be started: kiro-cli was not found.'),
    ], ids=['unexpected', 'permission', 'user-facing', 'cli-not-started'])
    def test_error_is_reported_and_stream_completes(self, project, caplog, exc, expected):
        """The stream error and the chat-log entry carry the same client text;
        the exception itself, which can name local paths, goes only to the app log."""
        state = _state(project)

        def boom(*a, **k):
            raise exc
            yield  # unreachable - makes this a generator

        with patch.object(kiro_integration, 'run_kiro_stream', side_effect=boom), \
                caplog.at_level(logging.ERROR, logger='no_code_frontend_builder'):
            events = _events(kiro_integration.ask_project('proj', {'message': 'hi'}, state))
        assert [e['error'] for e in events if e.get('error')] == [expected]
        assert '/Users/someone' not in json.dumps(events)
        assert events[-1]['status'] == 'complete'
        import chat_log
        assert chat_log.read_entries(project)[0]['errors'] == [expected]
        assert str(exc) in caplog.text

    def test_validation(self, project):
        state = _state(project)
        with pytest.raises(InvalidRequest) as excinfo:
            kiro_integration.ask_project('proj', {'message': '  '}, state)
        assert excinfo.value.to_response() == ({'error': 'Message is required'}, 400)
        with pytest.raises(InvalidRequest) as excinfo:
            kiro_integration.ask_project('proj', {'message': 'x' * 4001}, state)
        assert excinfo.value.to_response() == ({'error': 'Question is too long (4,000 characters max)'}, 400)
        assert kiro_integration.ask_project('missing', {'message': 'hi'}, AppState()) is None


def test_ask_refreshes_an_existing_transcript_without_a_new_version(project):
    import snapshot_service
    state = _state(project)
    (project / 'TRANSCRIPT.md').write_text('# Transcript — old\n', encoding='utf-8')
    v0 = snapshot_service.create_version(project, 'Initial build', 'build')

    def fake_stream(prompt, cwd, app_state=None, **kw):
        yield 'In src/App.tsx.'

    with patch.object(kiro_integration, 'run_kiro_stream', side_effect=fake_stream):
        events = _events(kiro_integration.ask_project('proj', {'message': 'Where is the header?'}, state))
    assert not any(e.get('status') == 'warning' for e in events), 'the refresh is not an Ask drift'
    transcript = (project / 'TRANSCRIPT.md').read_text(encoding='utf-8')
    assert '## Ask mode — Where is the header?' in transcript
    # The refreshed transcript is recorded in v0 in place: v0, which the user
    # has already seen, keeps its timestamp and time.
    [latest] = snapshot_service._iter_versions(project)
    assert (latest['version'], latest['timestamp'], latest['created_at']) == \
        (0, v0['timestamp'], v0['created_at'])
    assert '## Ask mode — Where is the header?' in \
        (project / '.history' / v0['timestamp'] / 'project' / 'TRANSCRIPT.md').read_text(encoding='utf-8')
    assert snapshot_service.ensure_baseline_version(project) is None
