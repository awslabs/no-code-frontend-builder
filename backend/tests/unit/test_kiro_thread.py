# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A project's Kiro conversation (kiro_thread).

Edits and Ask used to pass ``--resume``, which continues the newest
conversation in the project directory. A design review, the architecture doc
or a reflection pass start conversations there too, so an edit continued
whichever ran last and failed outright while a review was running. These
tests pin the replacement: the thread is recorded by session id, continued
with ``--resume-id``, and side runs neither take it over nor block it.
"""

import json
import subprocess
from types import SimpleNamespace

import pytest

import code_validator
import design_critique_service as dcs
import kiro_cli
import kiro_integration
import kiro_thread
import process_manager
import project_files
import settings_service
from state import AppState

BUILD_ID = 'cfda0d1a-8304-407c-a3c7-a7c014fba37e'
REVIEW_ID = 'f83ccb29-790e-4213-a796-9e19e394b795'
EDIT_ID = '0a1b2c3d-0000-4000-8000-000000000001'


def _events(chunks) -> list[dict]:
    out = []
    for chunk in chunks:
        for line in chunk.strip().split('\n'):
            if line.startswith('data: '):
                out.append(json.loads(line[len('data: '):]))
    return out


class Sessions:
    """A fake kiro-cli session store for one directory, newest first."""

    def __init__(self, *sessions):
        self.items = [dict(id=i, title=t, updated_at=u) for i, t, u in sessions]
        self.calls = 0

    def add(self, sid, title):
        self.items.insert(0, {'id': sid, 'title': title, 'updated_at': '2026-10-21T23:00:00Z'})

    def __call__(self, cwd):
        self.calls += 1
        return [dict(s) for s in self.items]


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default () => null\n', encoding='utf-8')
    for mod in (kiro_integration, project_files):
        monkeypatch.setattr(mod, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr(code_validator, 'run_reflection_loop', lambda **kw: iter(()))
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', lambda *a, **k: iter(()))
    sessions = Sessions((BUILD_ID, '<role>', '2026-10-21T21:49:20Z'))
    monkeypatch.setattr(kiro_cli, 'list_kiro_sessions', sessions)
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(root), 'status': 'built',
                               'has_conversation': True, 'kiro_session_id': BUILD_ID})
    return SimpleNamespace(root=root, state=state, sessions=sessions, project=state.get_project('proj'))


def _fake_kiro(calls, *, new_session=None, sessions=None, code=0, tail=None):
    def fake(prompt, cwd, app_state=None, resume_id=None, exit_info=None, **kw):
        calls.append({'prompt': prompt, 'resume_id': resume_id, **kw})
        if new_session and sessions is not None:
            sessions.add(*new_session)
        yield 'Done.'
        if exit_info is not None:
            exit_info.update(code=code, output_tail=tail or ['Done.'])
    return fake


def _chat(state, message='Make the header blue', **extra):
    return _events(kiro_integration.chat_with_project('proj', {'message': message, **extra}, state)())


# ---------------------------------------------------------------------------
# Continuing and recording the thread
# ---------------------------------------------------------------------------

def test_an_edit_continues_the_recorded_conversation_without_listing(env, monkeypatch):
    calls: list = []
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_kiro(calls))
    events = _chat(env.state)
    assert calls[0]['resume_id'] == BUILD_ID
    assert events[0] == {'status': 'processing', 'thread': 'resuming'}
    assert env.sessions.calls == 0, 'continuing a known thread needs no listing'
    assert env.project['kiro_session_id'] == BUILD_ID


def test_a_review_conversation_does_not_become_the_thread(env, monkeypatch):
    # The 2026-10-21 failure: a review started a newer conversation in the
    # project directory, and the next edit continued it.
    env.sessions.add(REVIEW_ID, 'You are a senior UI/UX design reviewer. Analyze this React project')
    calls: list = []
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_kiro(calls))
    _chat(env.state)
    assert calls[0]['resume_id'] == BUILD_ID


def test_the_design_review_never_continues_or_records_the_thread(env, monkeypatch):
    seen: dict = {}

    def review(prompt, cwd, app_state=None, **kw):
        seen.update(kw)
        env.sessions.add(REVIEW_ID, 'You are a senior UI/UX design reviewer.')
        yield json.dumps([{'severity': 'low', 'category': 'color', 'title': 't', 'description': 'd',
                           'file': 'src/App.tsx', 'fix': 'f'}])

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', review)
    _events(dcs.generate_critique_stream('proj', env.state))
    assert seen.get('resume_id') is None and 'resume' not in seen
    assert env.project['kiro_session_id'] == BUILD_ID


def test_a_new_thread_edit_records_the_conversation_it_started(env, monkeypatch):
    calls: list = []
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream',
                        _fake_kiro(calls, new_session=(EDIT_ID, 'Start over with a dark theme'), sessions=env.sessions))
    events = _chat(env.state, 'Start over with a dark theme', new_thread=True)
    assert calls[0]['resume_id'] is None
    assert events[0] == {'status': 'processing', 'thread': 'new_thread'}
    assert env.project['kiro_session_id'] == EDIT_ID
    # The following edit continues it.
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_kiro(calls))
    _chat(env.state)
    assert calls[-1]['resume_id'] == EDIT_ID


def test_a_side_conversation_started_at_the_same_time_is_told_apart_by_title(env, monkeypatch):
    env.project.pop('kiro_session_id')

    def kiro(prompt, cwd, app_state=None, resume_id=None, exit_info=None, **kw):
        # kiro-cli titles a session with its prompt's first line, which for an
        # edit is the context the backend puts before the user's message.
        first = next(line.strip() for line in prompt.splitlines() if line.strip())
        env.sessions.add(REVIEW_ID, 'You are a senior UI/UX design reviewer.')
        env.sessions.add(EDIT_ID, first)
        yield 'Done.'
        exit_info.update(code=0, output_tail=[])

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)
    _chat(env.state, 'Make the header blue')
    assert env.project['kiro_session_id'] == EDIT_ID


def test_an_ambiguous_new_conversation_is_not_recorded(env, monkeypatch):
    env.project.pop('kiro_session_id')

    def kiro(prompt, cwd, app_state=None, resume_id=None, exit_info=None, **kw):
        env.sessions.add(REVIEW_ID, 'Something else')
        env.sessions.add(EDIT_ID, 'Another thing')
        yield 'Done.'
        exit_info.update(code=0, output_tail=[])

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)
    _chat(env.state)
    assert 'kiro_session_id' not in env.project, 'a guess could continue the wrong conversation'


def test_ask_continues_the_thread_but_never_records_one(env, monkeypatch):
    calls: list = []
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_kiro(calls))
    _events(kiro_integration.ask_project('proj', {'message': 'Where is the header?'}, env.state)())
    assert calls[0]['resume_id'] == BUILD_ID and calls[0]['read_only'] is True

    env.project.pop('kiro_session_id')
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream',
                        _fake_kiro(calls, new_session=(EDIT_ID, 'Where is the header?'), sessions=env.sessions))
    _events(kiro_integration.ask_project('proj', {'message': 'Where is the header?'}, env.state)())
    assert calls[-1]['resume_id'] is None
    assert 'kiro_session_id' not in env.project, 'an Ask conversation must not become the edit thread'


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------

def test_a_lost_conversation_is_forgotten_and_explained(env, monkeypatch):
    tail = [f"Error: Session '{BUILD_ID}' not found", 'error: ACP load_session failed']
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_kiro([], code=1, tail=tail))
    events = _chat(env.state)
    errors = [e['error'] for e in events if e.get('type') == 'error']
    assert errors[0] == 'Kiro exited with code 1: error: ACP load_session failed — the change may be incomplete'
    assert errors[1] == kiro_thread.LOST_MESSAGE
    assert 'kiro_session_id' not in env.project


def test_other_failures_keep_the_thread_and_show_kiros_last_line(env, monkeypatch):
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream',
                        _fake_kiro([], code=1, tail=['You are not logged in. Run kiro-cli login.']))
    events = _chat(env.state)
    assert any(e.get('error') == 'Kiro exited with code 1: You are not logged in. Run kiro-cli login. '
               '— the change may be incomplete' for e in events)
    assert env.project['kiro_session_id'] == BUILD_ID


@pytest.mark.parametrize('mode', ['chat', 'ask'])
def test_a_second_run_on_the_same_thread_is_refused_clearly(env, monkeypatch, mode):
    calls: list = []
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', _fake_kiro(calls))
    lock = kiro_thread.thread_lock('proj')
    assert lock.acquire(blocking=False)
    try:
        if mode == 'chat':
            events = _chat(env.state)
        else:
            events = _events(kiro_integration.ask_project('proj', {'message': 'why?'}, env.state)())
    finally:
        lock.release()
    assert calls == [], 'kiro-cli must not start'
    assert events == [{'type': 'error', 'error': kiro_thread.BUSY_MESSAGE}] if mode == 'chat' \
        else events == [{'error': kiro_thread.BUSY_MESSAGE}]
    # Released after a normal run, so the next one goes ahead.
    _chat(env.state)
    assert len(calls) == 1 and lock.acquire(blocking=False)
    lock.release()


# ---------------------------------------------------------------------------
# Session listing
# ---------------------------------------------------------------------------

def test_list_kiro_sessions_parses_kiro_cli_json(monkeypatch, tmp_path):
    monkeypatch.undo()  # drop the autouse stub; the real function is under test
    payload = [{'cwd': str(tmp_path), 'complete': True, 'sessions': [
        {'sessionId': BUILD_ID, 'title': '<role>', 'updatedAt': '2026-10-21T21:49:20.901Z'},
        {'sessionId': REVIEW_ID, 'title': 'You are a senior UI/UX design reviewer.',
         'updatedAt': '2026-10-21T22:33:17.052Z'},
        {'sessionId': '--trust-all-tools', 'title': 'x', 'updatedAt': '2026-10-21T23:00:00Z'},
    ]}]
    seen: dict = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, cwd=kw.get('cwd'))
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr='')

    monkeypatch.setattr(kiro_cli.subprocess, 'run', fake_run)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    sessions = kiro_cli.list_kiro_sessions(str(tmp_path))
    assert sessions is not None
    assert seen['cmd'] == ['/bin/kiro-cli', 'chat', '--list-sessions', '--format', 'json']
    assert seen['cwd'] == str(tmp_path)
    assert [s['id'] for s in sessions] == [REVIEW_ID, BUILD_ID], 'newest first, invalid ids dropped'


@pytest.mark.parametrize('outcome', ['nonzero', 'garbage', 'timeout'])
def test_list_kiro_sessions_failure_is_none_not_empty(monkeypatch, tmp_path, outcome):
    monkeypatch.undo()

    def fake_run(cmd, **kw):
        if outcome == 'timeout':
            raise subprocess.TimeoutExpired(cmd, 20)
        if outcome == 'nonzero':
            return subprocess.CompletedProcess(cmd, 1, stdout='', stderr='boom')
        return subprocess.CompletedProcess(cmd, 0, stdout='not json', stderr='')

    monkeypatch.setattr(kiro_cli.subprocess, 'run', fake_run)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/bin/kiro-cli')
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    assert kiro_cli.list_kiro_sessions(str(tmp_path)) is None
