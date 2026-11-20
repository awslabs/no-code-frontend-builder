# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""JSON extraction from kiro-cli output (mock props, import analysis)."""

from kiro_integration import extract_json_object


FENCED = (
    "\x1b[2m[tool] Reading src/pages/DocumentsPage.tsx:1\x1b[0m\n"
    "[tool] status: Completed\n"
    "Here are realistic mock props:\n\n"
    "```json\n"
    "{\n"
    '  "documents": [\n'
    '    {"id": 1, "meta": {"author": "Jane", "tags": ["a", "b"]}}\n'
    "  ],\n"
    '  "onSelect": null\n'
    "}\n"
    "```\n\n"
    "These props cover the main scenarios.\n"
)


def test_fenced_multiline_nested_object():
    result = extract_json_object(FENCED)
    assert result == {'documents': [{'id': 1, 'meta': {'author': 'Jane', 'tags': ['a', 'b']}}], 'onSelect': None}


def test_unfenced_pretty_printed_object_with_prose():
    text = "> Sure. The props are:\n{\n  \"title\": \"Docs\",\n  \"items\": [{\"n\": {\"deep\": true}}]\n}\nDone."
    assert extract_json_object(text) == {'title': 'Docs', 'items': [{'n': {'deep': True}}]}


def test_warn_and_tool_lines_are_ignored():
    text = "[warn] failed to set model 'x': Method not found\n[tool] Reading a.tsx\n{\"a\": 1}\n"
    assert extract_json_object(text) == {'a': 1}


def test_arrays_and_garbage_return_none():
    assert extract_json_object('[1, 2, 3]') is None
    assert extract_json_object('no json here {not: valid}') is None
    assert extract_json_object('') is None
