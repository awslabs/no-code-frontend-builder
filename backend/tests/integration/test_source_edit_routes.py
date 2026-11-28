# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""source_edit_service error paths, observed through the HTTP routes.

source_edit_service now raises ApiError subclasses where it used to return
``({'error': ...}, status)`` tuples. These tests drive the real service
through /source/context and /source/text against a temporary project and
pin the exact status code and JSON body for every failure reachable over
HTTP, which is the contract the tuple returns used to satisfy.
"""

import pytest

import project_files
import source_edit_service as ses
from trusted_source_parser import ParserUnavailable

APP_TSX = 'const App = () => (\n  <main>\n    <p>Hello there</p>\n    <input placeholder="Search" />\n  </main>\n);\n'
CONTEXT = '/api/projects/proj/source/context'
TEXT = '/api/projects/proj/source/text'


@pytest.fixture
def project(tmp_path, monkeypatch, fresh_app_state):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text(APP_TSX)
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    fresh_app_state.set_project('proj', {'id': 'proj', 'path': str(root), 'status': 'built'})
    return root


def _assert_error(response, status, message):
    assert response.status_code == status
    assert response.get_json() == {'error': message}


def _edit(client, **fields):
    body = {'loc': 'src/App.tsx:3:4', 'kind': 'children', 'old': 'Hello there', 'new': 'Updated'}
    body.update(fields)
    return client.post(TEXT, json=body)


class TestSourceContext:
    def test_invalid_path(self, client, project):
        _assert_error(client.get(CONTEXT, query_string={'file': '../x.tsx', 'line': '1'}),
                      400, 'Invalid source path')

    def test_file_not_found(self, client, project):
        _assert_error(client.get(CONTEXT, query_string={'file': 'src/Nope.tsx', 'line': '1'}),
                      404, 'File not found')

    def test_file_too_large(self, client, project):
        (project / 'src' / 'Big.tsx').write_bytes(b'/' * (ses.MAX_BYTES + 1))
        _assert_error(client.get(CONTEXT, query_string={'file': 'src/Big.tsx', 'line': '1'}),
                      413, 'File too large')

    def test_line_out_of_range(self, client, project):
        _assert_error(client.get(CONTEXT, query_string={'file': 'src/App.tsx', 'line': '99'}),
                      400, 'Line out of range')

    def test_success_still_returns_excerpt(self, client, project):
        r = client.get(CONTEXT, query_string={'file': 'src/App.tsx', 'line': '3'})
        assert r.status_code == 200
        assert r.get_json()['line'] == 3


class TestEditValidation:
    def test_non_object_body(self, client, project):
        _assert_error(client.post(TEXT, json=[1]), 400, 'Invalid body')

    def test_invalid_location(self, client, project):
        _assert_error(_edit(client, loc='nope'), 400, 'Invalid location or kind')

    def test_invalid_kind(self, client, project):
        _assert_error(_edit(client, kind='attr'), 400, 'Invalid location or kind')

    def test_non_string_text(self, client, project):
        _assert_error(_edit(client, new=5), 400, 'old and new must be strings')

    def test_empty_text(self, client, project):
        _assert_error(_edit(client, new='   '), 400, f'Text must be 1–{ses.MAX_TEXT_LEN} characters')

    def test_too_long_text(self, client, project):
        _assert_error(_edit(client, new='x' * (ses.MAX_TEXT_LEN + 1)), 400,
                      f'Text must be 1–{ses.MAX_TEXT_LEN} characters')

    def test_jsx_metacharacters(self, client, project):
        _assert_error(_edit(client, new='<b>x</b>'), 400, 'Text may not contain { } < >')

    def test_placeholder_with_braces(self, client, project):
        _assert_error(_edit(client, loc='src/App.tsx:4:4', kind='placeholder', old='Search', new='{x}'),
                      400, 'Placeholder may not contain braces or line breaks')


class TestEditFileChecks:
    def test_invalid_path(self, client, project):
        _assert_error(_edit(client, loc='../x.tsx:1:0'), 400, 'Invalid source path')

    def test_file_not_found(self, client, project):
        _assert_error(_edit(client, loc='src/Nope.tsx:1:0'), 404, 'File not found')

    def test_file_too_large(self, client, project):
        (project / 'src' / 'Big.tsx').write_bytes(b'/' * (ses.MAX_BYTES + 1))
        _assert_error(_edit(client, loc='src/Big.tsx:1:0'), 413, 'File too large')

    def test_edit_would_exceed_size_limit(self, client, project):
        padding = '//' + 'x' * (ses.MAX_BYTES - len(APP_TSX) - 100) + '\n'
        (project / 'src' / 'App.tsx').write_text(APP_TSX + padding)
        _assert_error(_edit(client, new='y' * 500), 413,
                      'Edited source file would exceed the size limit')
        assert (project / 'src' / 'App.tsx').read_text() == APP_TSX + padding


class TestEditParser:
    def test_unparseable_source(self, client, project):
        (project / 'src' / 'App.tsx').write_text('const App = () => <p>Hello there</p')
        _assert_error(_edit(client, loc='src/App.tsx:1:18'), 409,
                      'Source could not be parsed; refresh and try again')

    def test_parser_unavailable(self, client, project, monkeypatch):
        def unavailable(*args, **kwargs):
            raise ParserUnavailable('no node')
        monkeypatch.setattr(ses, 'parse_source', unavailable)
        _assert_error(_edit(client), 503, 'Trusted source parser is unavailable')

    def test_no_literal_at_location(self, client, project):
        _assert_error(_edit(client, loc='src/App.tsx:2:2', old='x'), 409,
                      'No editable literal at that location')

    def test_bogus_parser_result(self, client, project, monkeypatch):
        monkeypatch.setattr(ses, 'parse_source',
                            lambda *a, **k: {'literal': {'start': 5, 'end': 2, 'value': 'x'}})
        _assert_error(_edit(client), 503, 'Invalid source parser result')

    def test_text_changed(self, client, project):
        _assert_error(_edit(client, old='Something else'), 409,
                      'Text changed since you clicked; try again')
        assert (project / 'src' / 'App.tsx').read_text() == APP_TSX

    def test_placeholder_with_both_quote_styles(self, client, project):
        _assert_error(_edit(client, loc='src/App.tsx:4:4', kind='placeholder', old='Search',
                            new='a "b" \'c\''),
                      409, 'Placeholder may not contain both quote styles')

    def test_successful_edit_still_ok(self, client, project):
        r = _edit(client)
        assert r.status_code == 200
        assert r.get_json()['status'] == 'ok'
        assert '<p>Updated</p>' in (project / 'src' / 'App.tsx').read_text()
