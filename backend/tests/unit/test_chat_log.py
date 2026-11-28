# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The project chat log (ncfb/chat-log.jsonl): append, read back, and stay safe."""

import json

import chat_log


def test_round_trip_and_bounds(tmp_path):
    chat_log.append_entry(tmp_path, mode='ask', request='  Where is the header?  ', reply='In App.tsx.')
    chat_log.append_entry(tmp_path, mode='edit', request='Make it red', reply='x' * (chat_log.MAX_REPLY_CHARS + 50),
                          version=3, files=['src/App.tsx'], errors=['', 'boom'])
    first, second = chat_log.read_entries(tmp_path)
    assert first['request'] == 'Where is the header?' and first['reply'] == 'In App.tsx.'
    assert first['version'] is None and first['files'] == [] and first['errors'] == []
    assert second['version'] == 3 and second['files'] == ['src/App.tsx'] and second['errors'] == ['boom']
    assert second['reply'].endswith('[... truncated]')
    assert len(second['reply']) < chat_log.MAX_REPLY_CHARS + 50
    # Written into the app-state folder, which carries its own gitignore.
    assert (tmp_path / 'ncfb' / 'chat-log.jsonl').is_file()
    assert (tmp_path / 'ncfb' / '.gitignore').is_file()


def test_malformed_and_hand_edited_lines_are_skipped_or_coerced(tmp_path):
    chat_log.append_entry(tmp_path, mode='ask', request='ok', reply='fine')
    with chat_log.log_path(tmp_path).open('a', encoding='utf-8') as fh:
        fh.write('not json\n')
        fh.write(json.dumps({'mode': 'shell', 'time': '2026-10-22T10:00:00'}) + '\n')  # unknown mode
        fh.write(json.dumps({'mode': 'ask', 'time': 5}) + '\n')                       # bad time
        fh.write(json.dumps({'mode': 'edit', 'time': '2026-10-22T10:01:00', 'version': True,
                             'files': ['a.tsx', 7], 'errors': 'oops', 'request': 12}) + '\n')
    entries = chat_log.read_entries(tmp_path)
    assert [e['mode'] for e in entries] == ['ask', 'edit']
    coerced = entries[1]
    assert coerced['version'] is None and coerced['files'] == ['a.tsx'] and coerced['request'] == '12'


def test_never_writes_or_reads_through_a_link(tmp_path):
    project = tmp_path / 'proj'
    outside = tmp_path / 'outside'
    project.mkdir()
    outside.mkdir()
    (project / 'ncfb').symlink_to(outside, target_is_directory=True)
    chat_log.append_entry(project, mode='ask', request='q', reply='a')
    assert list(outside.iterdir()) == []
    (outside / 'chat-log.jsonl').write_text(json.dumps({'mode': 'ask', 'time': 't'}) + '\n', encoding='utf-8')
    assert chat_log.read_entries(project) == []


def test_missing_log_reads_as_empty(tmp_path):
    assert chat_log.read_entries(tmp_path) == []
