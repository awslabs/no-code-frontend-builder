# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for inline source text edits (source_edit_service) and version coalescing."""

import errno
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

import project_files
import project_catalog
import snapshot_service
import source_edit_service as ses
from errors import ApiError
from state import AppState

APP_TSX = """import './index.css'

function Home() {
  return (
    <section className="panel">
      <p className="eyebrow">Frontend starter</p>
      <h1 title="x > y">Start building   your experience</h1>
      <input placeholder="Search beans" onChange={() => {}} />
      <p>{example.title}</p>
      <button onClick={() => alert('hi > there')}>
        Get started
      </button>
    </section>
  )
}
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text(APP_TSX)
    (root / 'node_modules' / 'x').mkdir(parents=True)
    (root / 'node_modules' / 'x' / 'index.js').write_text('<a>no</a>')
    (root / 'package.json').write_text('{}')
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(root: Path) -> AppState:
    s = AppState()
    s.set_project('proj', {'id': 'proj', 'path': str(root)})
    return s


def _tuple_form(fn):
    """Call a service function and hand back a raised ApiError as the
    ``({'error': ...}, status)`` tuple it replaced. The service used to return
    that tuple; the Flask handler renders the exception identically, so the
    assertions below can keep checking ``result[1] == status``."""
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return exc.to_response()
    return call


_edit = _tuple_form(ses.edit_source_text)
_context = _tuple_form(ses.get_source_context)


def _versions(root: Path):
    return snapshot_service._iter_versions(root)


# --- context ---------------------------------------------------------------

def test_context_returns_excerpt(project):
    res = _context('proj', 'src/App.tsx', 6, _state(project))
    assert res['file'] == 'src/App.tsx'
    assert [e['line'] for e in res['excerpt']] == [5, 6, 7]
    assert 'Frontend starter' in res['excerpt'][1]['text']


@pytest.mark.parametrize('bad', ['../etc/passwd', 'node_modules/x/index.js', 'src/App.css', 'src/../../x.tsx', ''])
def test_context_rejects_unsafe_paths(project, bad):
    res = _context('proj', bad, 1, _state(project))
    assert res[1] == 400


def test_context_line_out_of_range(project):
    assert _context('proj', 'src/App.tsx', 999, _state(project))[1] == 400


# --- children edit -----------------------------------------------------------

def test_edit_children_preserves_whitespace_and_cuts_version(project):
    res = _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'Roastery Ops',
    }, _state(project))
    assert res['status'] == 'ok'
    text = (project / 'src' / 'App.tsx').read_text()
    assert '<h1 title="x > y">Roastery Ops</h1>' in text
    vs = _versions(project)
    assert len(vs) == 1
    assert vs[0]['kind'] == 'edit'
    assert vs[0]['message'] == 'Edited text in src/App.tsx'
    assert vs[0]['files_modified'] == ['src/App.tsx']
    assert res['version']['version'] == 0


def test_edit_multiline_children(project):
    res = _edit('proj', {
        'loc': 'src/App.tsx:10:6', 'kind': 'children', 'old': 'Get started', 'new': 'Begin',
    }, _state(project))
    assert res['status'] == 'ok'
    text = (project / 'src' / 'App.tsx').read_text()
    assert "alert('hi > there')}>\n        Begin\n      </button>" in text


def test_edit_children_mismatch_is_409(project):
    res = _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children', 'old': 'Something else', 'new': 'X',
    }, _state(project))
    assert res[1] == 409
    assert _versions(project) == []


def test_edit_children_rejects_jsx_metacharacters(project):
    for new in ['<b>x</b>', '{name}', 'a > b']:
        res = _edit('proj', {
            'loc': 'src/App.tsx:7:6', 'kind': 'children',
            'old': 'Start building your experience', 'new': new,
        }, _state(project))
        assert res[1] == 400, new


def test_edit_expression_child_is_409(project):
    res = _edit('proj', {
        'loc': 'src/App.tsx:9:6', 'kind': 'children', 'old': '{example.title}', 'new': 'Hello',
    }, _state(project))
    assert res[1] == 409
    assert '{example.title}' in (project / 'src' / 'App.tsx').read_text()


def test_edit_wrong_location_is_409(project):
    res = _edit('proj', {
        'loc': 'src/App.tsx:7:2', 'kind': 'children', 'old': 'x', 'new': 'y',
    }, _state(project))
    assert res[1] == 409


# --- placeholder edit --------------------------------------------------------

def test_edit_placeholder(project):
    res = _edit('proj', {
        'loc': 'src/App.tsx:8:6', 'kind': 'placeholder', 'old': 'Search beans', 'new': 'Find a "roast"',
    }, _state(project))
    assert res['status'] == 'ok'
    text = (project / 'src' / 'App.tsx').read_text()
    assert "placeholder='Find a \"roast\"'" in text
    assert 'onChange={() => {}}' in text


def test_edit_placeholder_with_both_quotes_is_409(project):
    res = _edit('proj', {
        'loc': 'src/App.tsx:8:6', 'kind': 'placeholder', 'old': 'Search beans', 'new': 'a "b" \'c\'',
    }, _state(project))
    assert res[1] == 409


# --- validation --------------------------------------------------------------

@pytest.mark.parametrize('body', [
    {}, {'loc': 'nope', 'kind': 'children', 'old': 'a', 'new': 'b'},
    {'loc': 'src/App.tsx:7:6', 'kind': 'attr', 'old': 'a', 'new': 'b'},
    {'loc': 'src/App.tsx:7:6', 'kind': 'children', 'old': 'a', 'new': ''},
    {'loc': 'src/App.tsx:7:6', 'kind': 'children', 'old': 'a', 'new': 'x' * 20_001},
    {'loc': '../x.tsx:1:0', 'kind': 'children', 'old': 'a', 'new': 'b'},
])
def test_edit_validation(project, body):
    res = _edit('proj', body, _state(project))
    assert res[1] == 400


def test_edit_missing_file_404(project):
    res = _edit('proj', {
        'loc': 'src/Nope.tsx:1:0', 'kind': 'children', 'old': 'a', 'new': 'b',
    }, _state(project))
    assert res[1] == 404


# --- coalescing ----------------------------------------------------------------

def test_rapid_edits_to_same_file_coalesce(project):
    state = _state(project)
    r1 = _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'One',
    }, state)
    r2 = _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children', 'old': 'One', 'new': 'Two',
    }, state)
    assert r1['version']['version'] == 0 and r2['version']['version'] == 0
    vs = _versions(project)
    assert len(vs) == 1
    assert '<h1 title="x > y">Two</h1>' in (project / '.history' / vs[0]['timestamp'] / 'project' / 'src' / 'App.tsx').read_text()


def test_old_edit_does_not_coalesce(project):
    state = _state(project)
    _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'One',
    }, state)
    vs = _versions(project)
    meta_path = project / '.history' / vs[0]['timestamp'] / 'metadata.json'
    meta = json.loads(meta_path.read_text())
    meta['created_at'] = (datetime.now() - timedelta(minutes=5)).isoformat()
    meta_path.write_text(json.dumps(meta))
    _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children', 'old': 'One', 'new': 'Two',
    }, state)
    assert [v['version'] for v in _versions(project)] == [0, 1]


def test_edit_after_other_version_kind_does_not_coalesce(project):
    state = _state(project)
    snapshot_service.create_version(project, 'Initial build', 'build')
    _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'One',
    }, state)
    assert [(v['version'], v['kind']) for v in _versions(project)] == [(0, 'build'), (1, 'edit')]


def _edit_fixture(project, source, marker, *, kind='children', old='Hello', new='Updated'):
    target = project / 'src' / 'App.tsx'
    target.write_bytes(source.encode('utf-8'))
    prefix = source[:source.index(marker)]
    line = prefix.count('\n') + 1
    column = len(prefix.rsplit('\n', 1)[-1].encode('utf-16-le')) // 2
    return _edit('proj', {
        'loc': f'src/App.tsx:{line}:{column}', 'kind': kind, 'old': old, 'new': new,
    }, _state(project))


@pytest.mark.parametrize(('source', 'marker', 'kind'), [
    ('const App = () => <p>Hello</p>;', '<p>', 'children'),
    ('const App = () => <input placeholder="Hello" />;', '<input', 'placeholder'),
])
@pytest.mark.parametrize('length', [2001, 20_000, 20_001])
@pytest.mark.parametrize('character', ['x', '\U0001f600'])
def test_inline_text_limit_and_reediting_long_values(project, source, marker, kind, length, character):
    replacement = character * length
    result = _edit_fixture(project, source, marker, kind=kind, new=replacement)
    target = project / 'src' / 'App.tsx'
    if length > 20_000:
        assert result[1] == 400
        assert target.read_text() == source
        assert _versions(project) == []
        return

    assert result['status'] == 'ok'
    updated = source.replace('Hello', replacement)
    assert target.read_text() == updated
    snapshot = project / '.history' / result['version']['timestamp'] / 'project' / 'src' / 'App.tsx'
    assert snapshot.read_text() == updated
    assert _edit_fixture(project, updated, marker, kind=kind, old=replacement, new='Short')['status'] == 'ok'
    assert target.read_text() == source.replace('Hello', 'Short')


def test_inline_edit_cannot_exceed_source_file_budget(project, monkeypatch):
    source = 'const App = () => <p>Hello</p>;'
    monkeypatch.setattr(ses, 'MAX_BYTES', len(source.encode('utf-8')) + 10)
    result = _edit_fixture(project, source, '<p>', new='x' * 2001)
    assert result[1] == 413
    assert (project / 'src' / 'App.tsx').read_text() == source
    assert _versions(project) == []


@pytest.mark.parametrize('source', [
    """const code = '<p>Hello</p>';""",
    '''const code = "<p>Hello</p>";''',
    'const code = `<p>Hello</p>`;',
    'const code = `result: ${<p>Hello</p>}`;',
    '// <p>Hello</p>\nconst App = () => <p>Safe</p>;',
    '/* <p>Hello</p> */\nconst App = () => <p>Safe</p>;',
    r'const pattern = /<p>Hello<\/p>/;',
    '''const App = () => <button title={'<p>Hello</p>'}>Safe</button>;''',
    '''const App = () => <button onClick={() => { /* <p>Hello</p> */ }}>Safe</button>;''',
    'const App = () => <p>Hello<b>World</b></p>;',
    'const App = () => <p>Hello{value}</p>;',
    'const App = () => <p>{/* nothing */}Hello</p>;',
    'const App = () => <p>Hello</p',
])
def test_forged_or_nonliteral_children_are_not_editable(project, source):
    marker = '<p>' if '<p>' in source else '<p'
    result = _edit_fixture(project, source, marker, new="'; throw Error('injected'); //")
    assert result[1] == 409
    assert (project / 'src' / 'App.tsx').read_bytes() == source.encode('utf-8')
    assert _versions(project) == []


@pytest.mark.parametrize('source', [
    '''const App = () => <input title={'placeholder="Hello"'} />;''',
    '''const App = () => <input onChange={() => { /* placeholder="Hello" */ }} />;''',
    '''const App = () => <input data-placeholder="Hello" />;''',
    '''const App = () => <input placeholder={"Hello"} />;''',
    '''const App = () => <input placeholder={`Hello`} />;''',
    '''const App = () => <input placeholder="Hello" {...props} />;''',
    '''const App = () => <input placeholder="Hello" placeholder="Other" />;''',
    '''const App = () => <input title={<input placeholder="Hello" />} />;''',
    '''const App = () => <input title={{placeholder: "Hello"}} />;''',
    '''const code = '<input placeholder="Hello" />';''',
])
def test_placeholder_must_be_a_direct_unique_jsx_string(project, source):
    result = _edit_fixture(project, source, '<input', kind='placeholder')
    assert result[1] == 409
    assert (project / 'src' / 'App.tsx').read_bytes() == source.encode('utf-8')
    assert _versions(project) == []


@pytest.mark.parametrize('attributes', [
    '{...props}', 'children="Other"', 'dangerouslySetInnerHTML={html}',
])
def test_overridden_children_fail_closed(project, attributes):
    source = f'const App = () => <p {attributes}>Hello</p>;'
    assert _edit_fixture(project, source, '<p ')[1] == 409


def test_exact_tag_beats_decoys_and_preserves_attribute_whitespace(project):
    source = '''const App = () => <input title={'placeholder="Decoy"'}
  onChange={() => { const ignored = "placeholder='Decoy'"; }}
  placeholder  =  '  Hello  ' aria-label="Search" />;'''
    result = _edit_fixture(project, source, '<input', kind='placeholder', new='Find "items"')
    assert result['status'] == 'ok'
    assert (project / 'src' / 'App.tsx').read_text() == source.replace(
        "'  Hello  '", """'  Find "items"  '""",
    )


def test_ast_columns_use_utf16_and_preserve_crlf_and_utf8_bytes(project):
    source = 'const icon = "\U0001f680"; const App = () => <p>\r\n  Hello\r\n</p>;\r\n'
    result = _edit_fixture(project, source, '<p>', new='Caf\u00e9')
    assert result['status'] == 'ok'
    assert (project / 'src' / 'App.tsx').read_bytes() == source.replace(
        'Hello', 'Caf\u00e9',
    ).encode('utf-8')


@pytest.mark.parametrize(('source', 'kind', 'marker'), [
    ('const App = () => <p>Fish &amp; Chips</p>;', 'children', '<p>'),
    ('const App = () => <input placeholder="Fish &amp; Chips" />;', 'placeholder', '<input'),
])
def test_entity_values_compare_as_rendered_text_and_new_entities_stay_literal(project, source, kind, marker):
    result = _edit_fixture(project, source, marker, kind=kind, old='Fish & Chips', new='A &quot; B')
    assert result['status'] == 'ok'
    assert 'A &amp;quot; B' in (project / 'src' / 'App.tsx').read_text()


@pytest.mark.parametrize('loc', ['src/App.tsx:999:999', 'src/App.tsx:7:999', 'src/App.tsx:17:0'])
def test_out_of_range_coordinates_fail_closed(project, loc):
    result = _edit('proj', {
        'loc': loc, 'kind': 'children', 'old': 'Hello', 'new': 'Updated',
    }, _state(project))
    assert result[1] == 409
    assert _versions(project) == []


def test_literal_expression_children_remain_uneditable(project):
    assert _edit_fixture(project, "const App = () => <p>{'Hello'}</p>;", '<p>')[1] == 409


def test_parser_unavailable_never_falls_back_to_regex(project, monkeypatch):
    def unavailable(*args, **kwargs):
        raise ses.ParserUnavailable()
    monkeypatch.setattr(ses, 'parse_source', unavailable)
    source = 'const App = () => <p>Hello</p>;'
    assert _edit_fixture(project, source, '<p>')[1] == 503
    assert (project / 'src' / 'App.tsx').read_text() == source
    assert _versions(project) == []


def test_external_change_during_parse_is_not_overwritten(project, monkeypatch):
    parser = ses.parse_source
    target = project / 'src' / 'App.tsx'
    source = 'const App = () => <p>Hello</p>;'
    changed = source.replace('Hello', 'External')
    def parse_and_change(*args, **kwargs):
        parsed = parser(*args, **kwargs)
        target.write_text(changed)
        return parsed
    monkeypatch.setattr(ses, 'parse_source', parse_and_change)
    assert _edit_fixture(project, source, '<p>')[1] == 409
    assert target.read_text() == changed
    assert _versions(project) == []


def test_source_read_parse_write_and_snapshot_share_version_lock(project, monkeypatch):
    lock = snapshot_service.project_version_lock
    parser = ses.parse_source
    snapshot = snapshot_service.create_or_coalesce_text_edit_version
    open_file = Path.open
    write_bytes = Path.write_bytes
    target = project / 'src' / 'App.tsx'
    events = []
    depth = 0

    @contextmanager
    def tracked_lock(root):
        nonlocal depth
        assert root == project
        with lock(root):
            depth += 1
            try:
                yield
            finally:
                depth -= 1

    def checked_open(path, *args, **kwargs):
        if path == target:
            assert depth > 0
            events.append('read')
        return open_file(path, *args, **kwargs)

    def checked_parse(*args, **kwargs):
        assert depth > 0
        events.append('parse')
        return parser(*args, **kwargs)

    def checked_write(path, *args, **kwargs):
        if path == target:
            assert depth > 0
            events.append('write')
        return write_bytes(path, *args, **kwargs)

    def checked_snapshot(*args, **kwargs):
        assert depth > 0
        events.append('snapshot')
        return snapshot(*args, **kwargs)

    monkeypatch.setattr(snapshot_service, 'project_version_lock', tracked_lock)
    monkeypatch.setattr(snapshot_service, 'create_or_coalesce_text_edit_version', checked_snapshot)
    monkeypatch.setattr(ses, 'parse_source', checked_parse)
    monkeypatch.setattr(Path, 'open', checked_open)
    monkeypatch.setattr(Path, 'write_bytes', checked_write)
    result = _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'Updated',
    }, _state(project))
    assert result['status'] == 'ok'
    assert events.index('read') < events.index('parse') < events.index('write') < events.index('snapshot')
    assert depth == 0
    assert _context('proj', 'src/App.tsx', 7, _state(project))['line'] == 7


def test_concurrent_edits_with_same_old_value_cannot_both_commit(project):
    barrier = Barrier(2)
    def edit(new):
        barrier.wait(timeout=5)
        return _edit('proj', {
            'loc': 'src/App.tsx:7:6', 'kind': 'children',
            'old': 'Start building your experience', 'new': new,
        }, _state(project))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ['First', 'Second']))
    assert sum(isinstance(result, dict) and result['status'] == 'ok' for result in results) == 1
    assert sum(isinstance(result, tuple) and result[1] == 409 for result in results) == 1
    assert len(_versions(project)) == 1


def test_source_descendant_symlink_rejected_even_inside_project(project):
    target = project / 'src' / 'App.tsx'
    alias = project / 'src' / 'Alias.tsx'
    alias.symlink_to(target)
    assert _context('proj', 'src/Alias.tsx', 7, _state(project))[1] == 400
    assert _edit('proj', {
        'loc': 'src/Alias.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'Updated',
    }, _state(project))[1] == 400
    assert target.read_text() == APP_TSX


def test_linked_project_root_still_supports_literal_edit(project):
    slot = project.parent / 'linked-project'
    slot.symlink_to(project, target_is_directory=True)
    # The catalog evidence a linked import writes.
    project_catalog.create('linked-project', tool_trust='files_and_shell')
    project_catalog.update('linked-project', link=project_files.adopt_linked_import(
        slot, project.resolve(), project_catalog.directory_identity(project)))
    state = AppState()
    state.set_project('linked-project', {'id': 'linked-project', 'path': str(slot)})
    result = _edit('linked-project', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'Updated',
    }, state)
    assert result['status'] == 'ok'


def test_a_link_the_app_never_adopted_is_not_edited(project):
    alias = project.parent / 'linked-project'
    alias.symlink_to(project, target_is_directory=True)
    before = (project / 'src' / 'App.tsx').read_bytes()
    result = _edit('proj', {
        'loc': 'src/App.tsx:7:6', 'kind': 'children',
        'old': 'Start building your experience', 'new': 'Updated',
    }, _state(alias))
    assert result is None
    assert (project / 'src' / 'App.tsx').read_bytes() == before


@pytest.mark.parametrize('coalesce', [False, True])
def test_snapshot_copy_permission_failure_rolls_back_bytes_under_lock(project, monkeypatch, coalesce):
    target = project / 'src' / 'App.tsx'
    original = APP_TSX.replace('\n', '\r\n').encode('utf-8')
    target.write_bytes(original)
    if coalesce:
        snapshot_service.create_or_coalesce_text_edit_version(project, 'src/App.tsx')
    previous_versions = _versions(project)
    lock = snapshot_service.project_version_lock
    open_file = Path.open
    write_bytes = Path.write_bytes
    depth = 0
    writes = []
    rollbacks = []

    @contextmanager
    def tracked_lock(root):
        nonlocal depth
        with lock(root):
            depth += 1
            try:
                yield
            finally:
                depth -= 1

    def checked_write(path, content):
        if path == target:
            assert depth > 0
            writes.append(content)
        return write_bytes(path, content)

    def checked_open(path, mode='r', *args, **kwargs):
        if path == target and mode == 'r+b':
            assert depth > 0
            rollbacks.append(path)
        return open_file(path, mode, *args, **kwargs)

    def copy_failure(*args, **kwargs):
        raise PermissionError('Source copy denied')

    monkeypatch.setattr(snapshot_service, 'project_version_lock', tracked_lock)
    monkeypatch.setattr(snapshot_service, '_copy_project', copy_failure)
    monkeypatch.setattr(Path, 'open', checked_open)
    monkeypatch.setattr(Path, 'write_bytes', checked_write)
    with pytest.raises(PermissionError, match='Source copy denied'):
        _edit('proj', {
            'loc': 'src/App.tsx:7:6', 'kind': 'children',
            'old': 'Start building your experience', 'new': 'Updated',
        }, _state(project))
    assert writes == [original.replace(b'Start building   your experience', b'Updated')]
    assert rollbacks == [target]
    assert target.read_bytes() == original
    assert _versions(project) == previous_versions
    assert not list((project / '.history').glob('.stage-*'))
    assert depth == 0


def test_snapshot_failure_rollback_never_follows_new_symlink(project, monkeypatch):
    target = project / 'src' / 'App.tsx'
    protected = project.parent / 'protected.tsx'
    protected.write_text('protected content')

    def snapshot_failure(*args, **kwargs):
        target.unlink()
        target.symlink_to(protected)
        raise PermissionError('Snapshot failed')

    monkeypatch.setattr(snapshot_service, 'create_or_coalesce_text_edit_version', snapshot_failure)
    with pytest.raises(PermissionError, match='Snapshot failed'):
        _edit('proj', {
            'loc': 'src/App.tsx:7:6', 'kind': 'children',
            'old': 'Start building your experience', 'new': 'Updated',
        }, _state(project))
    assert protected.read_text() == 'protected content'
    assert target.is_symlink()
    assert _versions(project) == []


@pytest.mark.parametrize('deleted', [False, True])
def test_failed_version_preserves_external_source_change_or_deletion(project, monkeypatch, deleted):
    target = project / 'src' / 'App.tsx'
    external = APP_TSX.replace('Start building   your experience', 'External edit').encode('utf-8')
    error = OSError(errno.EBUSY, 'Source changed during snapshot')

    def version_failure(*args, **kwargs):
        assert b'>Updated</h1>' in target.read_bytes()
        if deleted:
            target.unlink()
        else:
            target.write_bytes(external)
        raise error

    monkeypatch.setattr(snapshot_service, 'create_version', version_failure)
    with pytest.raises(OSError) as failure:
        _edit('proj', {
            'loc': 'src/App.tsx:7:6', 'kind': 'children',
            'old': 'Start building your experience', 'new': 'Updated',
        }, _state(project))
    assert failure.value is error
    if deleted:
        assert not target.exists()
    else:
        assert target.read_bytes() == external
    assert _versions(project) == []


def test_deletion_during_rollback_open_is_not_recreated(project, monkeypatch):
    target = project / 'src' / 'App.tsx'
    open_file = Path.open
    error = OSError(errno.EBUSY, 'Source changed during snapshot')

    def version_failure(*args, **kwargs):
        raise error

    def delete_before_open(path, mode='r', *args, **kwargs):
        if path == target and mode == 'r+b':
            target.unlink()
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(snapshot_service, 'create_version', version_failure)
    monkeypatch.setattr(Path, 'open', delete_before_open)
    with pytest.raises(OSError) as failure:
        _edit('proj', {
            'loc': 'src/App.tsx:7:6', 'kind': 'children',
            'old': 'Start building your experience', 'new': 'Updated',
        }, _state(project))
    assert failure.value is error
    assert not target.exists()
    assert _versions(project) == []
