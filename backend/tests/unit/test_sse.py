# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the shared SSE formatting helper."""

import json

from sse import sse_event


def test_sse_event_wraps_json_payload():
    assert sse_event({'status': 'complete'}) == 'data: {"status": "complete"}\n\n'


def test_sse_event_matches_inline_expression_byte_for_byte():
    """The helper must be byte-identical to the old hand-written f-strings."""
    payloads: list[dict] = [
        {'status': 'processing', 'thread': 'active'},
        {'error': 'Project not found'},
        {'text': 'line with unicode — dash'},
        {'done': True},
        {'status': 'version', 'version': 3},
        {'type': 'step', 'status': 'setup', 'message': 'Setting up project...'},
        {},
    ]
    for payload in payloads:
        assert sse_event(payload) == f"data: {json.dumps(payload)}\n\n"


def test_sse_event_preserves_non_ascii_escaping():
    # json.dumps defaults to ensure_ascii=True; the helper must not change that.
    out = sse_event({'text': 'café'})
    assert out == 'data: {"text": "caf\\u00e9"}\n\n'


def test_sse_event_ends_with_blank_line_separator():
    assert sse_event({'a': 1}).endswith('\n\n')
    assert sse_event({'a': 1}).startswith('data: ')
