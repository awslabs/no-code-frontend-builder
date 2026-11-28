# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""_NAVIGATE_RE must be linear on hostile project source.

Project source is agent-authored or imported, and the regex runs over every
src/**/*.{tsx,jsx} on each navigation-map request.
"""
import time

import route_parser_service as rps


def _targets(text):
    return [next((g for g in m.groups()[:3] if g is not None), None)
            for m in rps._NAVIGATE_RE.finditer(text)]


def test_navigate_regex_parses_the_supported_forms():
    text = ('navigate("/a"); navigate( \'/b\' , {replace:true}); navigate(`/c/${id}`);\n'
            'navigate(-1); navigate(path); navigate (\n  "/d"\n); navigate(cond ? "/x" : "/y")')
    assert _targets(text) == ['/a', '/b', '/c/${id}', None, None, '/d', None]


def test_navigate_regex_does_not_backtrack_on_unterminated_calls():
    payloads = ['navigate(' + ' ' * 200_000,
                'navigate("' + ' ' * 200_000,
                'navigate(x ' * 5_000 + ' ' * 200_000]
    for payload in payloads:
        start = time.perf_counter()
        list(rps._NAVIGATE_RE.finditer(payload))
        assert time.perf_counter() - start < 1.0, payload[:12]


# --- Semgrep regex_dos: the other edge-scan patterns ---------------------------
# Each payload is 1 MB, the parser's per-file cap (MAX_SOURCE_BYTES). Before
# the fix: the import pattern was cubic (160 s at 8 KB), and the link-tag,
# navigate and route-matcher patterns were quadratic or worse.

_ONE_MB = 1024 * 1024


def _assert_fast(fn, payload, budget=1.0):
    start = time.perf_counter()
    fn(payload)
    assert time.perf_counter() - start < budget, payload[:20]


def test_relative_import_regex_is_linear():
    for payload in ('import' + ' ' * _ONE_MB,
                    'import ' * (_ONE_MB // 7),
                    'import ' + 'from ' * (_ONE_MB // 5)):
        _assert_fast(lambda s: list(rps._RELATIVE_IMPORT_RE.finditer(s)), payload)


def test_relative_import_regex_keeps_supported_forms():
    src = ("import Foo from './Foo'\nimport { A, B } from \"../lib/ab\";\n"
           "import type { T } from './types'\nimport {\n  X,\n} from './xy'\n"
           "import './side.css'\nimport React from 'react'\nimport b from './b'\n")
    assert [m.group(1) for m in rps._RELATIVE_IMPORT_RE.finditer(src)] == [
        './Foo', '../lib/ab', './types', './xy', './b']


def test_link_tag_and_navigate_regexes_are_linear():
    _assert_fast(lambda s: list(rps._LINK_TAG_RE.finditer(s)), '<a ' * (_ONE_MB // 3))
    _assert_fast(lambda s: list(rps._NAVIGATE_RE.finditer(s)), 'navigate(' * (_ONE_MB // 9))


def test_mid_path_splat_matches_one_segment_without_backtracking():
    matcher = rps._route_matcher('/*/*/*/z')
    _assert_fast(matcher.match, '/' * 2_000, budget=0.05)
    assert rps.match_route('/a/b/c', [{'path': '/a/*'}]) == '/a/*'
    assert rps.match_route('/x/y/z', [{'path': '/*/y/*'}]) == '/*/y/*'
    assert rps.match_route('/x/q/y/z', [{'path': '/*/y/*'}]) is None
