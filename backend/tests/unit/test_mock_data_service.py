# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the data/*.json mock data editor backend."""

import json
import logging
from pathlib import Path

import pytest

import mock_data_service as mds
import project_catalog
import project_files
from errors import ApiError
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('app')
    (root / 'data' / 'nested').mkdir(parents=True)
    (root / 'data' / 'customers.json').write_text(json.dumps([
        {'id': 1, 'name': 'Acme', 'active': True},
        {'id': 2, 'name': 'Globex', 'active': False},
    ]))
    (root / 'data' / 'settings.json').write_text(json.dumps({'theme': 'dark', 'limits': {'max': 5}}))
    (root / 'data' / 'nested' / 'orders.json').write_text(json.dumps([{'id': 1, 'lines': [{'sku': 'A'}]}]))
    (root / 'data' / 'broken.json').write_text('{not json')
    (root / 'data' / 'notes.txt').write_text('ignored')
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(root: Path) -> AppState:
    s = AppState()
    s.set_project('proj', {'id': 'proj', 'path': str(root)})
    return s


def _tuple_form(fn):
    """A raised ApiError comes back as the ({'error': ...}, status) tuple it replaced."""
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return exc.to_response()
    return call


_get = _tuple_form(mds.get_mock_data_file)
_put = _tuple_form(mds.put_mock_data_file)
_find = _tuple_form(mds.find_mock_data_text)


def test_infer_shape():
    assert mds.infer_shape([{'a': 1, 'b': 'x', 'c': None}]) == 'table'
    assert mds.infer_shape([{'a': {'nested': 1}}]) == 'records'
    assert mds.infer_shape([1, 2, 3]) == 'records'
    assert mds.infer_shape([]) == 'records'
    assert mds.infer_shape({'k': 'v'}) == 'object'


def test_list_finds_only_json_under_data_with_shapes(project):
    result = mds.list_mock_data('proj', _state(project))
    by_path = {f['path']: f for f in result['files']}
    assert set(by_path) == {'customers.json', 'settings.json', 'nested/orders.json', 'broken.json'}
    assert by_path['customers.json']['shape'] == 'table' and by_path['customers.json']['rows'] == 2
    assert by_path['settings.json']['shape'] == 'object'
    assert by_path['nested/orders.json']['shape'] == 'records'
    assert by_path['broken.json']['shape'] == 'invalid' and by_path['broken.json']['editable'] is False


def test_list_without_data_dir_is_empty(project):
    import shutil
    shutil.rmtree(project / 'data')
    assert mds.list_mock_data('proj', _state(project))['files'] == []


def test_list_reports_where_a_file_is_not_valid_json(project):
    """The tooltip keeps the JSON parse position, which comes from the file's content."""
    by_path = {f['path']: f for f in mds.list_mock_data('proj', _state(project))['files']}
    assert by_path['broken.json']['error'] == (
        'Not valid JSON: Expecting property name enclosed in double quotes (line 1, column 2)')


def test_list_shows_fixed_text_for_an_unreadable_file_and_logs_the_error(project, monkeypatch, caplog):
    real_read_text = Path.read_text

    def read_text(self, *args, **kwargs):
        if self.name == 'settings.json':
            raise PermissionError(13, 'Permission denied', '/Users/someone/proj/data/settings.json')
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_text)
    with caplog.at_level(logging.WARNING, logger='no_code_frontend_builder'):
        result = mds.list_mock_data('proj', _state(project))
    by_path = {f['path']: f for f in result['files']}
    assert by_path['settings.json']['shape'] == 'invalid'
    assert by_path['settings.json']['error'] == 'This file could not be read.'
    assert '/Users/someone' not in json.dumps(result)
    assert '/Users/someone/proj/data/settings.json' in caplog.text
    assert by_path['customers.json']['shape'] == 'table'


def test_a_file_that_is_not_utf8_is_listed_as_invalid_without_failing_the_listing(project, flask_app,
                                                                                  monkeypatch):
    import app as app_module
    (project / 'data' / 'latin1.json').write_bytes('{"caf\xe9": 1}'.encode('latin-1'))
    by_path = {f['path']: f for f in mds.list_mock_data('proj', _state(project))['files']}
    assert by_path['latin1.json']['shape'] == 'invalid'
    assert by_path['latin1.json']['editable'] is False
    assert by_path['latin1.json']['error'] == 'Not valid JSON: the file is not UTF-8 text.'
    assert by_path['customers.json']['shape'] == 'table'

    monkeypatch.setattr(app_module, 'app_state', _state(project))
    response = flask_app.test_client().get('/api/projects/proj/mock-data')
    assert response.status_code == 200
    listed = {f['path']: f['shape'] for f in response.get_json()['files']}
    assert listed['latin1.json'] == 'invalid' and listed['customers.json'] == 'table'


def test_a_deeply_nested_file_is_listed_as_invalid_without_failing_the_listing(project):
    # json.loads raises RecursionError here, which used to fail the listing.
    depth = 100_000
    (project / 'data' / 'deep.json').write_text('[' * depth + ']' * depth, encoding='utf-8')
    with pytest.raises(RecursionError):
        json.loads((project / 'data' / 'deep.json').read_text(encoding='utf-8'))
    by_path = {f['path']: f for f in mds.list_mock_data('proj', _state(project))['files']}
    assert by_path['deep.json']['shape'] == 'invalid'
    assert by_path['deep.json']['editable'] is False
    assert by_path['deep.json']['error'] == 'Not valid JSON: it is nested too deeply to read.'
    assert by_path['deep.json']['size'] == 2 * depth
    assert by_path['customers.json']['shape'] == 'table'


def test_an_unreadable_file_is_not_stat_again_after_the_failure(project, monkeypatch):
    """The listing used the size from a second stat in its except branch,
    which raised (and failed the whole listing) when the file had become
    unreadable in the meantime."""
    real_read_text, real_stat = Path.read_text, Path.stat
    failed: list[Path] = []

    def read_text(self, *args, **kwargs):
        if self.name == 'settings.json':
            failed.append(self)
            raise PermissionError(13, 'Permission denied', str(self))
        return real_read_text(self, *args, **kwargs)

    def stat(self, *args, **kwargs):
        if failed and self == failed[0]:
            raise PermissionError(13, 'Permission denied', str(self))
        return real_stat(self, *args, **kwargs)

    size = (project / 'data' / 'settings.json').stat().st_size
    monkeypatch.setattr(Path, 'read_text', read_text)
    monkeypatch.setattr(Path, 'stat', stat)
    by_path = {f['path']: f for f in mds.list_mock_data('proj', _state(project))['files']}
    assert by_path['settings.json']['error'] == 'This file could not be read.'
    assert by_path['settings.json']['size'] == size
    assert by_path['customers.json']['shape'] == 'table'


def test_get_returns_parsed_data(project):
    result = mds.get_mock_data_file('proj', 'customers.json', _state(project))
    assert result['shape'] == 'table' and result['data'][1]['name'] == 'Globex'
    assert _get('proj', 'missing.json', _state(project)) == ({'error': 'Data file not found'}, 404)
    assert _get('proj', 'broken.json', _state(project))[1] == 422


@pytest.mark.parametrize('bad', ['../src/App.tsx.json', '../../etc/passwd', 'customers.txt', '', 'x\x00.json', '/abs.json/../../../src/App.tsx.json'])
def test_rejects_unsafe_or_non_json_paths(project, bad):
    state = _state(project)
    get = _get('proj', bad, state)
    put = _put('proj', bad, {'data': []}, state)
    assert get == ({'error': 'Invalid data file path'}, 400)
    assert put == ({'error': 'Invalid data file path'}, 400)
    assert (project / 'src' / 'App.tsx').read_text() == 'app'


def test_put_round_trips_and_cuts_data_version(project):
    state = _state(project)
    new_rows = [{'id': 1, 'name': 'Acme Corp', 'active': True}, {'id': 3, 'name': 'Initech', 'active': True}]
    result = mds.put_mock_data_file('proj', 'customers.json', {'data': new_rows}, state)
    assert result['status'] == 'saved'
    assert result['version']['kind'] == 'data'
    assert result['version']['message'] == 'Edited data/customers.json'
    assert result['version']['files_modified'] == ['data/customers.json']

    on_disk = json.loads((project / 'data' / 'customers.json').read_text())
    assert on_disk == new_rows
    # Pretty-printed with trailing newline
    assert (project / 'data' / 'customers.json').read_text().endswith('}\n]\n')

    # The version copy includes data/
    copied = project / '.history' / result['version']['timestamp'] / 'project' / 'data' / 'customers.json'
    assert json.loads(copied.read_text()) == new_rows


def test_put_creates_new_file_in_subdir(project):
    result = mds.put_mock_data_file('proj', 'reports/q3.json', {'data': {'total': 10}}, _state(project))
    assert result['status'] == 'saved'
    assert json.loads((project / 'data' / 'reports' / 'q3.json').read_text()) == {'total': 10}


def test_put_validates_body_and_limits(project, monkeypatch):
    state = _state(project)
    assert _put('proj', 'customers.json', {}, state) == ({'error': 'Request body must be {"data": ...}'}, 400)
    assert _put('proj', 'customers.json', {'data': [{'x': object()}]}, state)[1] == 400
    monkeypatch.setattr(mds, 'MAX_TABLE_ROWS', 3)
    assert _put('proj', 'customers.json', {'data': [{'i': n} for n in range(4)]}, state) == ({'error': 'Data exceeds 3 rows'}, 413)
    monkeypatch.setattr(mds, 'MAX_BYTES', 50)
    assert _put('proj', 'customers.json', {'data': {'k': 'x' * 100}}, state) == ({'error': 'Data exceeds 0 MB'}, 413)
    # Nothing was written by the rejected requests
    assert json.loads((project / 'data' / 'customers.json').read_text())[0]['name'] == 'Acme'


def test_find_text_locates_file(project):
    res = mds.find_mock_data_text('proj', 'Globex', _state(project))
    assert res == {'file': 'customers.json'}


def test_find_text_normalizes_whitespace_and_misses(project):
    assert mds.find_mock_data_text('proj', '  dark ', _state(project)) == {'file': 'settings.json'}
    assert mds.find_mock_data_text('proj', 'Nope', _state(project)) == {'file': None}
    assert _find('proj', '', _state(project)) == ({'error': 'text is required (max 500 chars)'}, 400)


def test_data_directory_link_cannot_expose_or_overwrite_external_json(project):
    import shutil
    outside = project.parent / 'outside'
    outside.mkdir()
    target = outside / 'private.json'
    target.write_text('{"value": "private"}')
    shutil.rmtree(project / 'data')
    (project / 'data').symlink_to(outside, target_is_directory=True)
    state = _state(project)

    assert mds.list_mock_data('proj', state)['files'] == []
    assert _get('proj', 'private.json', state) == ({'error': 'Invalid data file path'}, 400)
    assert _put('proj', 'private.json', {'data': {}}, state) == ({'error': 'Invalid data file path'}, 400)
    assert mds.find_mock_data_text('proj', 'private', state) == {'file': None}
    assert target.read_text() == '{"value": "private"}'


@pytest.mark.parametrize('dangling', [False, True])
def test_data_file_links_are_rejected(project, dangling):
    outside = project.parent / 'private.json'
    if not dangling:
        outside.write_text('{"private": true}')
    (project / 'data' / 'linked.json').symlink_to(outside)
    state = _state(project)
    assert _get('proj', 'linked.json', state) == ({'error': 'Invalid data file path'}, 400)
    assert _put('proj', 'linked.json', {'data': {}}, state) == ({'error': 'Invalid data file path'}, 400)
    assert 'linked.json' not in [entry['path'] for entry in mds.list_mock_data('proj', state)['files']]
    assert outside.exists() is (not dangling)


def test_failed_version_rolls_back_data_save(project, monkeypatch):
    original = (project / 'data' / 'customers.json').read_bytes()

    def fail_version(*args, **kwargs):
        raise PermissionError('snapshot failed')

    monkeypatch.setattr(mds, 'create_version', fail_version)
    with pytest.raises(PermissionError):
        mds.put_mock_data_file('proj', 'customers.json', {'data': []}, _state(project))
    assert (project / 'data' / 'customers.json').read_bytes() == original
    with pytest.raises(PermissionError):
        mds.put_mock_data_file('proj', 'new.json', {'data': []}, _state(project))
    assert not (project / 'data' / 'new.json').exists()


def test_data_edits_accept_linked_project_root(project):
    slot = _adopted_link(project)
    state = AppState()
    state.set_project('linked', {'id': 'linked', 'path': str(slot)})
    result = mds.put_mock_data_file('linked', 'settings.json', {'data': {'theme': 'light'}}, state)
    assert result['status'] == 'saved'
    assert mds.get_mock_data_file('linked', 'settings.json', state)['data'] == {'theme': 'light'}
    assert json.loads((project / 'data' / 'settings.json').read_text()) == {'theme': 'light'}


def test_data_edits_refuse_a_link_the_app_never_adopted(project):
    alias = project.parent / 'alias'
    alias.symlink_to(project, target_is_directory=True)
    before = (project / 'data' / 'settings.json').read_bytes()
    state = _state(alias)
    assert mds.put_mock_data_file('proj', 'settings.json', {'data': {'theme': 'light'}}, state) is None
    assert mds.get_mock_data_file('proj', 'settings.json', state) is None
    assert (project / 'data' / 'settings.json').read_bytes() == before


def _adopted_link(project: Path, project_id: str = 'linked') -> Path:
    """A linked import of ``project`` at its slot, with the catalog evidence
    the import writes."""
    slot = project.parent / project_id
    slot.symlink_to(project, target_is_directory=True)
    project_catalog.create(project_id, tool_trust='files_and_shell')
    project_catalog.update(project_id, link=project_files.adopt_linked_import(
        slot, project.resolve(), project_catalog.directory_identity(project)))
    return slot


@pytest.mark.parametrize('new_file', [False, True])
def test_failed_version_never_rolls_back_a_newer_external_edit(project, monkeypatch, new_file):
    name = 'new.json' if new_file else 'customers.json'
    target = project / 'data' / name
    newer = b'{"value": "external edit"}'

    def external_edit(*args, **kwargs):
        target.write_bytes(newer)
        raise OSError('Project changed while creating a version')

    monkeypatch.setattr(mds, 'create_version', external_edit)
    with pytest.raises(OSError):
        mds.put_mock_data_file('proj', name, {'data': []}, _state(project))
    assert target.read_bytes() == newer


def test_failed_version_preserves_external_deletion(project, monkeypatch):
    target = project / 'data' / 'customers.json'

    def external_delete(*args, **kwargs):
        target.unlink()
        raise OSError('Project changed while creating a version')

    monkeypatch.setattr(mds, 'create_version', external_delete)
    with pytest.raises(OSError):
        mds.put_mock_data_file('proj', 'customers.json', {'data': []}, _state(project))
    assert not target.exists()


def test_put_rejects_oversized_existing_file_without_overwriting(project, monkeypatch):
    target = project / 'data' / 'customers.json'
    before = target.read_bytes()
    monkeypatch.setattr(mds, 'MAX_BYTES', 10)
    result = _put('proj', 'customers.json', {'data': []}, _state(project))
    assert result == ({'error': 'Existing data file is too large to edit'}, 413)
    assert target.read_bytes() == before
