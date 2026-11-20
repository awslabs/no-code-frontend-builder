# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""kiro-cli 2.21 "[tool] ..." progress lines: file verbs become file events."""

from kiro_integration import parse_kiro_output


def test_tool_editing_is_a_file_edit():
    assert parse_kiro_output('[tool] Editing App.tsx') == {'type': 'file_edit', 'file': 'App.tsx', 'path': 'App.tsx'}
    assert parse_kiro_output('\x1b[2m[tool] Editing src/pages/Home.tsx\x1b[0m') == {
        'type': 'file_edit', 'file': 'Home.tsx', 'path': 'src/pages/Home.tsx'}


def test_tool_writing_and_creating_are_file_writes():
    assert parse_kiro_output('[tool] Writing src/lib/api.ts')['type'] == 'file_write'
    assert parse_kiro_output('[tool] Creating data/users.json') == {
        'type': 'file_write', 'file': 'users.json', 'path': 'data/users.json'}


def test_tool_reading_and_status_stay_progress_text():
    read = parse_kiro_output('[tool] Reading App.tsx:1')
    assert read is None or read.get('type') not in ('file_edit', 'file_write')
    status = parse_kiro_output('[tool] status: Completed')
    assert status is None or status.get('type') not in ('file_edit', 'file_write')


def test_kiro_warnings_are_not_output_text():
    parsed = parse_kiro_output("[warn] failed to set model 'claude-sonnet-5': Method not found")
    assert parsed == {'type': 'kiro_warning', 'text': "[warn] failed to set model 'claude-sonnet-5': Method not found"}
