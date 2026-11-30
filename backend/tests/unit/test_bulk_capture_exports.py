# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for bulk page capture storage and deck/document export saving."""

import base64
import io
import json
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

import export_service
import project_catalog
import project_files
import screenshot_service as ss
from errors import ApiError
from state import AppState


def _png(width=2, height=2) -> str:
    """Minimal valid PNG as a data URL."""
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    raw = b''.join(b'\x00' + b'\xff\x00\x00' * width for _ in range(height))
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))
    return 'data:image/png;base64,' + base64.b64encode(png).decode()


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    monkeypatch.setattr(export_service, 'PROJECTS_DIR', tmp_path)
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(root: Path) -> AppState:
    s = AppState()
    s.set_project('proj', {'id': 'proj', 'path': str(root)})
    return s


# --- bulk screenshots ----------------------------------------------------------

def test_bulk_saves_and_indexes_routes(project):
    res = ss.save_screenshots_bulk('proj', {'items': [
        {'route': '/', 'image': _png()}, {'route': '/orders', 'image': _png()},
    ]}, _state(project))
    assert res['status'] == 'saved' and len(res['saved']) == 2 and res['failures'] == []
    index = json.loads((project / 'screenshots' / 'index.json').read_text())
    assert set(index) == {'/', '/orders'}
    assert all(ss._SCREENSHOT_NAME_RE.fullmatch(v) for v in index.values())
    assert ss.route_thumbnails(project) == index


def test_bulk_recapture_replaces_route_entry_and_prunes_stale(project):
    state = _state(project)
    ss.save_screenshots_bulk('proj', {'items': [{'route': '/', 'image': _png()}]}, state)
    first = json.loads((project / 'screenshots' / 'index.json').read_text())['/']
    ss.save_screenshots_bulk('proj', {'items': [{'route': '/', 'image': _png()}]}, state)
    second = json.loads((project / 'screenshots' / 'index.json').read_text())['/']
    assert first != second
    (project / 'screenshots' / second).unlink()
    assert ss.route_thumbnails(project) == {}


def test_bulk_index_is_not_listed_as_a_screenshot(project):
    ss.save_screenshots_bulk('proj', {'items': [{'route': '/', 'image': _png()}]}, _state(project))
    listing = ss.list_screenshots('proj', _state(project))
    names = [s['filename'] for s in listing['screenshots']]
    assert 'index.json' not in names and len(names) == 1


def _tuple_form(fn):
    """A raised ApiError comes back as the ({'error': ...}, status) tuple it replaced."""
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ApiError as exc:
            return exc.to_response()
    return call


_bulk = _tuple_form(ss.save_screenshots_bulk)
_save_export = _tuple_form(export_service.save_export)
_screenshot_file = _tuple_form(ss.get_screenshot_file)


@pytest.mark.parametrize('route', ['orders', '//evil', '/a b', '/' + 'x' * 300, None, 5])
def test_bulk_rejects_bad_routes(project, route):
    res = _bulk('proj', {'items': [{'route': route, 'image': _png()}]}, _state(project))
    assert res == ({'error': f'Invalid route: {route!r}'}, 400)
    assert not (project / 'screenshots' / 'index.json').exists()


def test_bulk_rejects_empty_and_oversized_lists(project):
    assert _bulk('proj', {'items': []}, _state(project)) == ({'error': 'items must be a list of 1–50 entries'}, 400)
    too_many = [{'route': f'/{i}', 'image': _png()} for i in range(51)]
    assert _bulk('proj', {'items': too_many}, _state(project)) == ({'error': 'items must be a list of 1–50 entries'}, 400)


def test_bulk_records_per_item_image_failures(project):
    res = ss.save_screenshots_bulk('proj', {'items': [
        {'route': '/', 'image': _png()}, {'route': '/bad', 'image': 'data:image/png;base64,AAAA'},
    ]}, _state(project))
    assert [s['route'] for s in res['saved']] == ['/']
    assert res['failures'][0]['route'] == '/bad'


# --- exports -------------------------------------------------------------------

def _pptx_b64():
    buf = io.BytesIO()
    import zipfile
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('[Content_Types].xml', '<x/>')
    return base64.b64encode(buf.getvalue()).decode()


def test_save_export_pptx_and_pdf(project):
    state = _state(project)
    r1 = export_service.save_export('proj', {'filename': 'Coffee-v7.pptx', 'data': _pptx_b64()}, state)
    assert r1['status'] == 'saved' and r1['filename'] == 'Coffee-v7.pptx'
    assert (project / 'exports' / 'Coffee-v7.pptx').read_bytes().startswith(b'PK')
    r2 = export_service.save_export('proj', {'filename': 'Coffee-v7.pdf', 'data': base64.b64encode(b'%PDF-1.4 x').decode()}, state)
    assert r2['filename'] == 'Coffee-v7.pdf'
    # no overwrite
    r3 = export_service.save_export('proj', {'filename': 'Coffee-v7.pptx', 'data': _pptx_b64()}, state)
    assert r3['filename'] == 'Coffee-v7_2.pptx'


@pytest.mark.parametrize('filename', ['../x.pptx', 'a/b.pptx', 'deck.exe', 'deck.pptx.sh', '.pptx', 'x' * 200 + '.pdf', ''])
def test_save_export_rejects_bad_names(project, filename):
    res = _save_export('proj', {'filename': filename, 'data': _pptx_b64()}, _state(project))
    assert res == ({'error': 'Invalid export filename'}, 400)


def test_save_export_checks_signature_and_payload(project):
    state = _state(project)
    assert _save_export('proj', {'filename': 'a.pdf', 'data': _pptx_b64()}, state) == ({'error': 'Payload is not a PDF file'}, 400)
    assert _save_export('proj', {'filename': 'a.pptx', 'data': '***'}, state) == ({'error': 'Invalid base64 payload'}, 400)
    assert _save_export('proj', {'filename': 'a.pptx', 'data': 'A' * (70 * 1024 * 1024)}, state) == ({'error': 'Export too large'}, 413)


def test_exports_dir_excluded_from_project_files(project):
    from project_files import is_excluded, iter_project_files
    (project / 'exports').mkdir()
    (project / 'exports' / 'deck.pptx').write_bytes(b'PK')
    (project / 'src' / 'App.tsx').write_text('x')
    assert is_excluded(Path('exports/deck.pptx'))
    assert [str(rel) for _abs, rel in iter_project_files(project)] == ['src/App.tsx']


def test_exports_directory_link_is_rejected(project):
    outside = project.parent / 'outside'
    outside.mkdir()
    (project / 'exports').symlink_to(outside, target_is_directory=True)
    result = _save_export('proj', {'filename': 'deck.pptx', 'data': _pptx_b64()}, _state(project))
    assert result == ({'error': 'Invalid export directory'}, 400)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize('dangling', [True, False])
def test_export_file_links_are_rejected(project, dangling):
    outside = project.parent / 'private.pptx'
    if not dangling:
        outside.write_bytes(b'private')
    (project / 'exports').mkdir()
    (project / 'exports' / 'deck.pptx').symlink_to(outside)
    result = _save_export('proj', {'filename': 'deck.pptx', 'data': _pptx_b64()}, _state(project))
    assert result == ({'error': 'Invalid export destination'}, 400)
    assert outside.exists() is (not dangling)
    if not dangling:
        assert outside.read_bytes() == b'private'


def test_export_collision_suffix_link_is_rejected(project):
    (project / 'exports').mkdir()
    (project / 'exports' / 'deck.pptx').write_bytes(b'existing')
    outside = project.parent / 'private.pptx'
    (project / 'exports' / 'deck_2.pptx').symlink_to(outside)
    result = _save_export('proj', {'filename': 'deck.pptx', 'data': _pptx_b64()}, _state(project))
    assert result == ({'error': 'Invalid export destination'}, 400)
    assert not outside.exists()
    assert (project / 'exports' / 'deck.pptx').read_bytes() == b'existing'


def test_exports_accept_linked_project_root(project):
    slot = project.parent / 'linked'
    slot.symlink_to(project, target_is_directory=True)
    # The catalog evidence a linked import writes.
    project_catalog.create('linked', tool_trust='files_and_shell')
    project_catalog.update('linked', link=project_files.adopt_linked_import(
        slot, project.resolve(), project_catalog.directory_identity(project)))
    state = AppState()
    state.set_project('linked', {'id': 'linked', 'path': str(slot)})
    result = export_service.save_export('linked', {'filename': 'deck.pptx', 'data': _pptx_b64()}, state)
    assert result['status'] == 'saved'
    assert (project / 'exports' / 'deck.pptx').read_bytes().startswith(b'PK')


def test_exports_refuse_a_link_the_app_never_adopted(project):
    alias = project.parent / 'alias'
    alias.symlink_to(project, target_is_directory=True)
    result = export_service.save_export('proj', {'filename': 'deck.pptx', 'data': _pptx_b64()}, _state(alias))
    assert result is None
    assert not (project / 'exports').exists()


def test_get_screenshot_file_validates_name(project):
    state = _state(project)
    ss.save_screenshots_bulk('proj', {'items': [{'route': '/', 'image': _png()}]}, state)
    name = json.loads((project / 'screenshots' / 'index.json').read_text())['/']
    assert ss.get_screenshot_file('proj', name, state) == project / 'screenshots' / name
    assert _screenshot_file('proj', 'index.json', state) == ({'error': 'Invalid screenshot name'}, 400)
    assert _screenshot_file('proj', '../src/App.tsx', state) == ({'error': 'Invalid screenshot name'}, 400)
    assert _screenshot_file('proj', 'screenshot_auto_20260101_000000_000000.png', state) == ({'error': 'Screenshot not found'}, 404)


# --- bulk captures count and export like single captures ----------------------
#
# "Export Screenshots (N)" used to count and zip only files tagged _manual_,
# while bulk capture wrote _auto_ files: the badge went up in-session, fell
# back on reload, and the ZIP never contained the pages Capture all took.

def test_bulk_captures_are_tagged_like_single_captures(project):
    state = _state(project)
    ss.save_screenshots_bulk('proj', {'items': [{'route': '/', 'image': _png()}, {'route': '/a', 'image': _png()}]}, state)
    names = sorted(f.name for f in (project / 'screenshots').glob('*.png'))
    assert names and all('_manual_' in n for n in names)
    listing = ss.list_screenshots('proj', state)
    assert listing['count'] == 2
    assert listing['manualCount'] == 2
    assert all(s['source'] == 'manual' for s in listing['screenshots'])


def test_legacy_auto_captures_still_count_and_export(project):
    """Files written by earlier builds carry _auto_. They are captures too."""
    state = _state(project)
    shots = project / 'screenshots'
    shots.mkdir()
    import base64 as _b64
    raw = _b64.b64decode(_png().split(',', 1)[1])
    (shots / 'screenshot_auto_20260101_000000_000001.png').write_bytes(raw)
    ss.save_screenshot('proj', {'image': _png(), 'source': 'manual'}, state)
    listing = ss.list_screenshots('proj', state)
    assert listing['count'] == 2
    assert listing['manualCount'] == 2, 'the badge count includes every capture'
    archive, _ = ss.export_screenshots_zip('proj', state)
    with zipfile.ZipFile(io.BytesIO(archive.getvalue())) as z:
        assert z.namelist() == ['screen-1.png', 'screen-2.png']
