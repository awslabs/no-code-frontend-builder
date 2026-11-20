# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A project's Kiro conversation (its "thread").

A build starts a kiro-cli conversation in the project directory; chat edits
and Ask continue it, so Kiro remembers what it built. The thread is tracked
by its kiro-cli session id (``project['kiro_session_id']``) and continued
with ``--resume-id``.

It used to be continued with ``--resume``, which means "the most recent
conversation in this directory". The design review, the architecture doc,
import analysis and the reflection passes each start their own conversation
in the same directory, so an edit continued whichever of those ran last, and
an edit sent while a review was still running failed within two seconds.

Only build, chat-edit and Ask runs touch the thread. Side runs never pass a
session id and never record one, so they cannot take it over, and they may
run at the same time as an edit.

Recording a new thread: kiro-cli cannot be told which id to use, so the
directory's sessions are listed before and after the run and the new one is
taken. If a side run started a conversation in the same window, the one
whose title matches this run's prompt wins (kiro-cli titles a session with
the first line of its first prompt). If that is still ambiguous, nothing is
recorded and the next edit starts a fresh thread.
"""

import threading

import kiro_cli
from config import logger

BUSY_MESSAGE = ('Kiro is already working on this project. Wait for that to finish, '
                'then send your message again.')
LOST_MESSAGE = ("Kiro's previous conversation for this project is gone, "
                'so your next message starts a new one.')

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def thread_lock(project_id: str) -> threading.Lock:
    """One lock per project: two runs on the same thread would collide."""
    with _locks_guard:
        return _locks.setdefault(project_id, threading.Lock())


def resume_id_for(project: dict, new_thread: bool = False) -> str | None:
    """The session id to continue, or None to start a new conversation."""
    if new_thread:
        return None
    sid = project.get('kiro_session_id')
    return sid if isinstance(sid, str) and sid else None


def sessions_before(cwd: str, resume_id: str | None) -> set[str] | None:
    """Session ids present before a run that will start a new thread.

    None when nothing needs recording (the run continues a thread) or when
    the listing failed.
    """
    if resume_id:
        return None
    sessions = kiro_cli.list_kiro_sessions(cwd)
    return None if sessions is None else {s['id'] for s in sessions}


def _first_line(prompt: str) -> str:
    for line in prompt.splitlines():
        if line.strip():
            return line.strip()
    return ''


def _session_missing(exit_info: dict) -> bool:
    tail = ' '.join(exit_info.get('output_tail') or []).lower()
    return 'session' in tail and 'not found' in tail


def record_thread(project: dict, cwd: str, prompt: str, resume_id: str | None,
                  before: set[str] | None, exit_info: dict) -> str | None:
    """Update the project's thread after a run. Returns LOST_MESSAGE or None.

    - Continued a thread that kiro-cli no longer has: forget it, so the next
      message starts a new one.
    - Started a new thread: record its id (see the module docstring).
    """
    code = exit_info.get('code')
    if resume_id:
        if code not in (0, None) and _session_missing(exit_info):
            project.pop('kiro_session_id', None)
            logger.warning('[THREAD] %s: session %s not found; starting over next time',
                           project.get('id'), resume_id)
            return LOST_MESSAGE
        return None
    if before is None:
        return None
    after = kiro_cli.list_kiro_sessions(cwd)
    if after is None:
        return None
    new = [s for s in after if s['id'] not in before]
    if len(new) > 1:
        first = _first_line(prompt)
        new = [s for s in new if s['title'] and (first.startswith(s['title']) or s['title'].startswith(first[:60]))]
    if len(new) == 1:
        project['kiro_session_id'] = new[0]['id']
        logger.info('[THREAD] %s: conversation %s', project.get('id'), new[0]['id'])
    elif not new:
        logger.info('[THREAD] %s: the run left no new conversation to record', project.get('id'))
    else:
        logger.warning('[THREAD] %s: could not tell which of %d new conversations is the thread; '
                       'the next edit starts a new one', project.get('id'), len(new))
    return None
