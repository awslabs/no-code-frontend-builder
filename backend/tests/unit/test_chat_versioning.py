# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Chat (Build mode) versioning: a version is cut only when a run changes files.

A question answered in Build mode, or a run that fails or is cancelled before
writing anything, must not leave an empty version behind — the rule Ask mode
already applied. Real snapshot_service versions are cut into pytest's
tmp_path; the Kiro run, the reflection loop and the dev-server restart are
mocked, so nothing here invokes kiro-cli or npm.
"""

import errno
import json
import logging
import subprocess
from pathlib import Path

import pytest

import code_validator
import kiro_integration
import process_manager
import settings_service
import snapshot_service
from kiro_cli import KiroAgentNotPrepared, KiroCliNotStarted
from state import AppState

# The real restart, captured before chat_env replaces it with a fake.
REAL_RESTART = process_manager.restart_dev_server_after_change


@pytest.fixture
def chat_env(tmp_path, monkeypatch):
    project = tmp_path / 'proj'
    (project / 'src').mkdir(parents=True)
    (project / 'src' / 'App.tsx').write_text('export default () => null\n', encoding='utf-8')
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')

    restarts: list[str] = []

    def fake_restart(project_entry, project_path, log_tag):
        restarts.append(log_tag)
        yield from ()

    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', fake_restart)
    monkeypatch.setattr(code_validator, 'run_reflection_loop', lambda **kw: iter(()))

    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project), 'status': 'built',
                               'has_conversation': True})
    # The initial build's v0, so a chat edit becomes v1.
    snapshot_service.create_version(project, 'Initial build', 'build')
    return project, state, restarts


def _events(chunks) -> list[dict]:
    out = []
    for chunk in chunks:
        for line in chunk.strip().split('\n'):
            if line.startswith('data: '):
                out.append(json.loads(line[len('data: '):]))
    return out


def _chat(state, message='Why is the header blue?') -> list[dict]:
    return _events(kiro_integration.chat_with_project('proj', {'message': message}, state)())


def _version_numbers(project) -> list[int]:
    return [v['version'] for v in snapshot_service._iter_versions(project)]


def test_question_with_no_file_change_cuts_no_version(chat_env, monkeypatch):
    project, state, restarts = chat_env

    def answering_kiro(prompt, cwd, app_state=None, **kw):
        yield 'The header is blue because of the primary brand colour.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', answering_kiro)
    events = _chat(state)

    assert not any(e.get('status') == 'version' for e in events), events
    # The chat shows "No changes, nothing saved" from this flag.
    assert events[-1] == {'status': 'complete', 'changed': False}
    assert _version_numbers(project) == [0]
    assert restarts == [], 'a run that changed nothing must not restart the dev server'


def test_edit_that_changes_files_cuts_one_version(chat_env, monkeypatch):
    project, state, restarts = chat_env

    def editing_kiro(prompt, cwd, app_state=None, **kw):
        # A different length, so the change is visible even where two writes
        # share an mtime (the fingerprint is size + mtime, not a content hash).
        Path(cwd, 'src', 'App.tsx').write_text('export default () => <h1>Hi</h1>\n', encoding='utf-8')
        yield '[tool] Creating src/App.tsx'
        yield 'Updated the header.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', editing_kiro)
    events = _chat(state, 'Make the header say Hi')

    versions = [e['version'] for e in events if e.get('status') == 'version']
    assert len(versions) == 1
    assert versions[0]['version'] == 1 and versions[0]['kind'] == 'edit'
    assert _version_numbers(project) == [0, 1]
    assert restarts == ['CHAT']
    assert events[-1] == {'status': 'complete', 'changed': True}


def test_failed_run_without_changes_cuts_no_version(chat_env, monkeypatch):
    project, state, restarts = chat_env

    def failing_kiro(prompt, cwd, app_state=None, exit_info=None, **kw):
        if exit_info is not None:
            exit_info['code'] = 1
        yield 'I could not do that.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', failing_kiro)
    events = _chat(state)

    # The failure is still reported; it just leaves no empty version.
    assert any('exited with code 1' in (e.get('error') or '') for e in events), events
    assert not any(e.get('status') == 'version' for e in events)
    assert events[-1] == {'status': 'complete', 'changed': False}
    assert _version_numbers(project) == [0]
    assert restarts == []


def test_failed_run_with_changes_is_kept_as_a_failed_version(chat_env, monkeypatch):
    project, state, _ = chat_env

    def partial_kiro(prompt, cwd, app_state=None, exit_info=None, **kw):
        Path(cwd, 'src', 'Partial.tsx').write_text('export const x = 1\n', encoding='utf-8')
        if exit_info is not None:
            exit_info['code'] = 1
        yield 'Crashed halfway.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', partial_kiro)
    events = _chat(state, 'Add a partial component')

    versions = [e['version'] for e in events if e.get('status') == 'version']
    assert len(versions) == 1 and versions[0]['kind'] == 'failed'
    assert events[-1] == {'status': 'complete', 'changed': True}
    assert _version_numbers(project) == [0, 1]


def test_disconnect_without_changes_cuts_no_version(chat_env, monkeypatch):
    project, state, _ = chat_env

    def slow_kiro(prompt, cwd, app_state=None, **kw):
        yield 'Looking at the project.'
        yield 'Still looking.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', slow_kiro)
    gen = kiro_integration.chat_with_project('proj', {'message': 'Explain the layout'}, state)()
    next(gen)  # processing
    next(gen)  # first event from the Kiro run
    gen.close()

    assert _version_numbers(project) == [0]


def test_disconnect_after_a_change_keeps_a_failed_version(chat_env, monkeypatch):
    project, state, _ = chat_env

    def writing_kiro(prompt, cwd, app_state=None, **kw):
        Path(cwd, 'src', 'New.tsx').write_text('export const y = 2\n', encoding='utf-8')
        yield 'Wrote a file.'
        yield 'Continuing.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', writing_kiro)
    gen = kiro_integration.chat_with_project('proj', {'message': 'Add New'}, state)()
    next(gen)  # processing
    next(gen)  # first event from the Kiro run
    gen.close()

    versions = snapshot_service._iter_versions(project)
    assert [v['version'] for v in versions] == [0, 1]
    assert versions[-1]['kind'] == 'failed'


def test_every_run_is_logged_with_its_reply_whether_or_not_it_changed_files(chat_env, monkeypatch):
    import chat_log
    project, state, _ = chat_env

    def answering_kiro(prompt, cwd, app_state=None, **kw):
        yield 'The header is blue because of the brand colour.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', answering_kiro)
    _chat(state, 'Why is the header blue?')

    def editing_kiro(prompt, cwd, app_state=None, **kw):
        Path(cwd, 'src', 'App.tsx').write_text('export default () => <h1>Hi there</h1>\n', encoding='utf-8')
        yield '[tool] Creating src/App.tsx'
        yield 'Updated the header.'
        yield 'It now says Hi there.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', editing_kiro)
    _chat(state, 'Make the header say Hi there')

    question, edit = chat_log.read_entries(project)
    # The user's own words, not the context the app prepends.
    assert question['mode'] == 'edit' and question['request'] == 'Why is the header blue?'
    assert question['reply'] == 'The header is blue because of the brand colour.'
    assert question['version'] is None and question['errors'] == []
    assert edit['request'] == 'Make the header say Hi there'
    assert edit['reply'] == 'Updated the header.\nIt now says Hi there.'  # no [tool] lines
    assert edit['version'] == 1 and edit['files'] == ['src/App.tsx']
    assert question['time'] < edit['time']


def test_a_failed_run_is_logged_with_its_error(chat_env, monkeypatch):
    import chat_log
    project, state, _ = chat_env

    def failing_kiro(prompt, cwd, app_state=None, exit_info=None, **kw):
        if exit_info is not None:
            exit_info['code'] = 1
        yield 'I could not do that.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', failing_kiro)
    _chat(state)
    [entry] = chat_log.read_entries(project)
    assert entry['reply'] == 'I could not do that.'
    assert any('exited with code 1' in e for e in entry['errors'])


@pytest.mark.parametrize('exc, expected', [
    (RuntimeError('/Users/someone/proj boom'), kiro_integration.CHAT_FAILED_MESSAGE),
    (OSError(errno.ENOSPC, 'No space left on device', '/Users/someone/proj/src/App.tsx'),
     'Your disk is full. Free up space and try again.'),
    (KiroAgentNotPrepared('Could not prepare the Kiro agent for this project.'),
     'Could not prepare the Kiro agent for this project.'),
    (KiroCliNotStarted(errno.EACCES, 'Kiro could not be started: kiro-cli could not be run (permission denied).'),
     'Kiro could not be started: kiro-cli could not be run (permission denied).'),
], ids=['unexpected', 'disk-full', 'user-facing', 'cli-not-started'])
def test_an_unexpected_failure_shows_and_logs_fixed_text_not_the_exception(chat_env, monkeypatch, caplog,
                                                                            exc, expected):
    """The stream error and the chat-log entry (and so TRANSCRIPT.md) carry
    the same client text; the exception itself, which can name local paths,
    goes only to the app log."""
    import chat_log
    project, state, _ = chat_env

    def raising_kiro(prompt, cwd, app_state=None, **kw):
        raise exc
        yield  # unreachable - makes this a generator

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', raising_kiro)
    with caplog.at_level(logging.ERROR, logger='no_code_frontend_builder'):
        events = _chat(state)

    errors = [e['error'] for e in events if e.get('error')]
    assert errors == [expected]
    assert '/Users/someone' not in json.dumps(events)
    [entry] = chat_log.read_entries(project)
    assert entry['errors'] == [expected]
    assert str(exc) in caplog.text
    assert events[-1] == {'status': 'complete', 'changed': False}


def test_a_busy_refusal_is_not_logged(chat_env, monkeypatch):
    import chat_log
    import kiro_thread
    project, state, _ = chat_env
    lock = kiro_thread.thread_lock('proj')
    assert lock.acquire(blocking=False)
    try:
        events = _chat(state)
    finally:
        lock.release()
    assert events == [{'type': 'error', 'error': kiro_thread.BUSY_MESSAGE}]
    assert chat_log.read_entries(project) == []


def test_an_existing_transcript_is_refreshed_and_kept_in_the_current_version(chat_env, monkeypatch):
    project, state, _ = chat_env
    # A handoff bundle wrote TRANSCRIPT.md, and it was recorded in v1.
    (project / 'TRANSCRIPT.md').write_text('# Transcript — old\n', encoding='utf-8')
    snapshot_service.create_version(project, 'External changes', 'external')

    def answering_kiro(prompt, cwd, app_state=None, **kw):
        yield 'It is blue.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', answering_kiro)
    _chat(state, 'Why is the header blue?')

    transcript = (project / 'TRANSCRIPT.md').read_text(encoding='utf-8')
    assert '## Build mode — Why is the header blue?' in transcript and 'It is blue.' in transcript
    # Folded into v1, so the next project open records no "External changes".
    assert _version_numbers(project) == [0, 1]
    assert snapshot_service.ensure_baseline_version(project) is None
    latest = snapshot_service._iter_versions(project)[-1]
    saved = project / '.history' / latest['timestamp'] / 'project' / 'TRANSCRIPT.md'
    assert saved.read_text(encoding='utf-8') == transcript


def test_no_transcript_file_is_created_without_a_handoff(chat_env, monkeypatch):
    project, state, _ = chat_env

    def answering_kiro(prompt, cwd, app_state=None, **kw):
        yield 'It is blue.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', answering_kiro)
    _chat(state)
    assert not (project / 'TRANSCRIPT.md').exists()
    assert snapshot_service.ensure_baseline_version(project) is None


def test_other_pending_changes_are_not_folded_with_the_transcript(chat_env, monkeypatch):
    project, state, _ = chat_env
    (project / 'TRANSCRIPT.md').write_text('# Transcript — old\n', encoding='utf-8')
    snapshot_service.create_version(project, 'External changes', 'external')
    # An edit made outside the app, not yet recorded.
    (project / 'src' / 'Outside.tsx').write_text('export const x = 1\n', encoding='utf-8')

    def answering_kiro(prompt, cwd, app_state=None, **kw):
        yield 'It is blue.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', answering_kiro)
    _chat(state)
    assert 'It is blue.' in (project / 'TRANSCRIPT.md').read_text(encoding='utf-8')
    # Both changes are left for the next open to record together.
    assert _version_numbers(project) == [0, 1]
    recorded = snapshot_service.ensure_baseline_version(project)
    assert recorded is not None and recorded['kind'] == 'external'



def test_the_version_event_reports_the_snapshot_left_after_the_fold(chat_env, monkeypatch):
    project, state, _ = chat_env
    (project / 'TRANSCRIPT.md').write_text('# Transcript — old\n', encoding='utf-8')
    snapshot_service.create_version(project, 'External changes', 'external')

    def editing_kiro(prompt, cwd, app_state=None, **kw):
        Path(cwd, 'src', 'App.tsx').write_text('export default () => <h1>Folded</h1>\n', encoding='utf-8')
        yield 'Done.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', editing_kiro)
    events = _chat(state, 'Change the heading')
    [version] = [e['version'] for e in events if e.get('status') == 'version']
    latest = snapshot_service._iter_versions(project)[-1]
    assert version['version'] == latest['version'] == 2
    assert version['timestamp'] == latest['timestamp']
    assert '## Build mode — Change the heading' in (project / 'TRANSCRIPT.md').read_text(encoding='utf-8')
    assert snapshot_service.ensure_baseline_version(project) is None


def test_edit_whose_preview_cannot_restart_keeps_the_version_and_says_so(chat_env, monkeypatch):
    """The edit/restart path: the version is cut, then the restart warns about
    the install and reports preview_unavailable before the final complete."""
    project, state, _ = chat_env

    class Proc:
        pid = 4242

        def __init__(self, code):
            self.code = code

        def poll(self):
            return self.code

    state.get_project('proj').update({'port': 5999, 'dev_process': Proc(None)})
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', REAL_RESTART)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: None)
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None, raising=False)  # 5999 is a stand-in
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **k: subprocess.CompletedProcess(argv, 1, stdout='', stderr='npm ERR! offline\n'))
    monkeypatch.setattr(process_manager.subprocess, 'Popen', lambda argv, **k: Proc(1))

    def editing_kiro(prompt, cwd, app_state=None, **kw):
        Path(cwd, 'src', 'App.tsx').write_text('export default () => <h1>Hello</h1>\n', encoding='utf-8')
        yield '[tool] Creating src/App.tsx'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', editing_kiro)
    events = _chat(state, 'Say hello')

    statuses = [e.get('status') for e in events if e.get('status')]
    assert statuses[-5:] == ['version', 'restarting', 'warning', 'preview_unavailable', 'complete']
    assert events[-1] == {'status': 'complete', 'changed': True}
    assert _version_numbers(project) == [0, 1]
    assert state.get_project('proj')['port'] is None


def test_edit_whose_preview_cannot_spawn_keeps_the_version_and_says_so(chat_env, monkeypatch):
    """M3 on the edit path: a restart whose spawn raises (instead of
    starting and exiting) still ends preview_unavailable then complete,
    rather than truncating the stream after the version was cut."""
    project, state, _ = chat_env

    class Proc:
        pid = 4242

        def poll(self):
            return None

    state.get_project('proj').update({'port': 5999, 'dev_process': Proc()})
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', REAL_RESTART)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: None)
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None, raising=False)  # 5999 is a stand-in
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **k: subprocess.CompletedProcess(argv, 0, stdout='', stderr=''))

    def no_spawn(argv, **k):
        raise OSError('spawn failed')

    monkeypatch.setattr(process_manager.subprocess, 'Popen', no_spawn)

    def editing_kiro(prompt, cwd, app_state=None, **kw):
        Path(cwd, 'src', 'App.tsx').write_text('export default () => <h1>Hello</h1>\n', encoding='utf-8')
        yield '[tool] Creating src/App.tsx'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', editing_kiro)
    events = _chat(state, 'Say hello')

    statuses = [e.get('status') for e in events if e.get('status')]
    assert statuses[-4:] == ['version', 'restarting', 'preview_unavailable', 'complete']
    assert events[-2]['message'] == (f'The preview server could not be started. {kiro_integration.APP_LOG_HINT} '
                                     'Retry the preview.')
    assert events[-1] == {'status': 'complete', 'changed': True}
    assert _version_numbers(project) == [0, 1]
    entry = state.get_project('proj')
    assert entry['port'] is None and entry['dev_process'] is None


def test_rewind_whose_preview_cannot_spawn_keeps_the_version_and_says_so(chat_env, monkeypatch):
    """M3 on the rewind path: the rewind version is cut, then a restart whose
    spawn raises ends preview_unavailable then complete, instead of the
    OSError cutting the stream off after the version was saved."""
    project, state, _ = chat_env
    (project / 'src' / 'App.tsx').write_text('export default () => <h1>Edited</h1>\n', encoding='utf-8')
    snapshot_service.create_version(project, 'Edit', 'edit')
    v0 = snapshot_service._iter_versions(project)[0]

    class Proc:
        pid = 4242

        def poll(self):
            return None

    state.get_project('proj').update({'port': 5999, 'dev_process': Proc()})
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', REAL_RESTART)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/npm')
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: None)
    monkeypatch.setattr(process_manager, '_port_taken', lambda port: None, raising=False)  # 5999 is a stand-in
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    monkeypatch.setattr(process_manager.subprocess, 'run',
                        lambda argv, **k: subprocess.CompletedProcess(argv, 0, stdout='', stderr=''))

    def no_spawn(argv, **k):
        raise OSError('spawn failed')

    monkeypatch.setattr(process_manager.subprocess, 'Popen', no_spawn)

    rewind = snapshot_service.restore_project_snapshot('proj', v0['timestamp'], state)
    assert callable(rewind)
    events = _events(rewind())

    assert [e.get('status') for e in events] == ['version', 'restarting', 'preview_unavailable', 'complete']
    assert events[2]['message'] == (f'The preview server could not be started. {kiro_integration.APP_LOG_HINT} '
                                    'Retry the preview.')
    assert events[-1]['version']['rewind_of'] == 0
    assert _version_numbers(project) == [0, 1, 2]
    assert (project / 'src' / 'App.tsx').read_text(encoding='utf-8') == 'export default () => null\n'
    entry = state.get_project('proj')
    assert entry['port'] is None and entry['dev_process'] is None
