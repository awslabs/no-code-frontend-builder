# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The app-owned project catalog: one record per project id, outside every
project folder, written atomically, and read as absent when unusable."""

import json
import os
import threading

import pytest

import project_catalog
import safe_write
import settings_service


def _files(directory):
    return sorted(p.name for p in directory.iterdir()) if directory.exists() else []


def test_create_writes_one_private_record_outside_any_project():
    record = project_catalog.create('shop', tool_trust='files_and_shell', run_config={'type': 'cra'})

    path = project_catalog.CATALOG_DIR / 'shop.json'
    assert json.loads(path.read_text(encoding='utf-8')) == record
    assert set(record) == set(project_catalog.FIELDS)
    assert record['agent'] == ''
    assert _files(project_catalog.CATALOG_DIR) == ['shop.json']  # no temporary file left
    if os.name == 'posix':
        assert path.stat().st_mode & 0o077 == 0


def test_create_never_reuses_a_stale_record():
    stale = project_catalog.create('shop', tool_trust='all_tools', agent='builder')
    fresh = project_catalog.create('shop', tool_trust='files_and_shell')

    assert fresh['instance_id'] != stale['instance_id']
    assert project_catalog.get('shop') == fresh


def test_update_keeps_the_instance_and_creates_when_missing():
    created = project_catalog.update('new', tool_trust='all_tools')
    assert project_catalog.get('new') == created
    assert created['tool_trust'] == 'all_tools'

    updated = project_catalog.update('new', agent='builder')
    assert updated['instance_id'] == created['instance_id']
    assert updated['tool_trust'] == 'all_tools'
    with pytest.raises(ValueError):
        project_catalog.update('new', instance_id='0' * 32)


def test_remove_honours_the_instance_guard():
    record = project_catalog.create('shop', tool_trust='files_and_shell')

    assert project_catalog.remove('shop', instance_id='f' * 32) is False
    assert project_catalog.get('shop') == record
    assert project_catalog.remove('shop', instance_id=record['instance_id']) is True
    assert project_catalog.get('shop') is None
    assert project_catalog.remove('shop') is False


def test_move_carries_the_record_and_drops_a_stale_target():
    record = project_catalog.create('old', tool_trust='all_tools', run_config={'type': 'cra'})
    project_catalog.create('new', tool_trust='all_tools', agent='stale')

    project_catalog.move('old', 'new')

    assert project_catalog.get('old') is None
    assert project_catalog.get('new') == record

    # No record to carry: the renamed project must not inherit a stale one.
    project_catalog.create('other', tool_trust='all_tools')
    project_catalog.move('missing', 'other')
    assert project_catalog.get('other') is None


@pytest.mark.parametrize('content', [
    'not json',
    '[]',
    '{"tool_trust": "all_tools"}',                          # no instance id
    '{"instance_id": "short", "tool_trust": "all_tools"}',  # malformed instance id
])
def test_unusable_records_read_as_absent(content):
    project_catalog.CATALOG_DIR.mkdir(parents=True)
    (project_catalog.CATALOG_DIR / 'shop.json').write_text(content, encoding='utf-8')

    assert project_catalog.get('shop') is None
    assert settings_service.catalog_trust('shop') == ('files_and_shell', '')


@pytest.mark.parametrize('dir_identity', ['1:2', [1], [1, 2, 3], [1, 0], [-1, 2], [True, 2], [1, 2.0], None])
def test_wrongly_typed_fields_are_normalised(dir_identity):
    project_catalog.CATALOG_DIR.mkdir(parents=True)
    (project_catalog.CATALOG_DIR / 'shop.json').write_text(json.dumps({
        'instance_id': 'a' * 32, 'tool_trust': ['all_tools'], 'agent': 7, 'run_config': 'npm start',
        'dir_identity': dir_identity,
    }), encoding='utf-8')

    assert project_catalog.get('shop') == {
        'instance_id': 'a' * 32, 'tool_trust': '', 'agent': '', 'run_config': None, 'dir_identity': None,
        'link': None}


WORK = os.path.abspath(os.sep + 'work')
SHOP = os.path.join(WORK, 'shop')


@pytest.mark.parametrize('link', [
    'linked_import',
    {'target': SHOP, 'identity': [1, 2]},                                          # no type
    {'type': 'copy', 'target': SHOP, 'identity': [1, 2]},                          # wrong type
    {'type': 'linked_import', 'identity': [1, 2]},                                 # no target
    {'type': 'linked_import', 'target': os.path.join('work', 'shop'), 'identity': [1, 2]},  # relative
    {'type': 'linked_import', 'target': WORK + os.sep + '..' + os.sep + 'shop',
     'identity': [1, 2]},                                                          # not canonical
    {'type': 'linked_import', 'target': SHOP, 'identity': None},                   # no identity
    {'type': 'linked_import', 'target': SHOP, 'identity': [1, 0]},                 # unknown identity
], ids=['string', 'no-type', 'wrong-type', 'no-target', 'relative', 'not-canonical', 'no-identity',
        'unknown-identity'])
def test_incomplete_linked_import_evidence_reads_as_none(link):
    """Following a link needs the type, the canonical target and the
    identity together; anything less is no evidence at all."""
    project_catalog.CATALOG_DIR.mkdir(parents=True)
    (project_catalog.CATALOG_DIR / 'shop.json').write_text(json.dumps({
        'instance_id': 'a' * 32, 'tool_trust': 'files_and_shell', 'link': link,
    }), encoding='utf-8')

    record = project_catalog.get('shop')
    assert record is not None and record['link'] is None
    assert project_catalog.update('shop', link=link)['link'] is None


@pytest.mark.parametrize(('target', 'identity'), [
    (os.path.join('work', 'shop'), [1, 2]),
    (WORK + os.sep + '..' + os.sep + 'shop', [1, 2]),
    (SHOP, None),
    (SHOP, [1, 0]),
], ids=['relative', 'not-canonical', 'no-identity', 'unknown-identity'])
def test_linked_import_evidence_needs_a_canonical_target_and_a_known_identity(target, identity):
    with pytest.raises(ValueError):
        project_catalog.linked_import_evidence(target, identity)


def test_linked_import_evidence_survives_trust_updates_and_moves():
    """A settings grant writes ``dir_identity`` only; the adoption evidence
    is never overwritten by it, and a rename carries it unchanged."""
    evidence = project_catalog.linked_import_evidence(SHOP, [7, 9])
    assert evidence == {'type': 'linked_import', 'target': SHOP, 'identity': [7, 9]}
    project_catalog.create('shop', tool_trust='files_and_shell')
    project_catalog.update('shop', link=evidence, dir_identity=[7, 9])

    project_catalog.update('shop', tool_trust='all_tools', agent='builder', dir_identity=[7, 10])
    record = project_catalog.get('shop')
    assert record is not None and record['link'] == evidence and record['dir_identity'] == [7, 10]

    project_catalog.move('shop', 'renamed')
    moved = project_catalog.get('renamed')
    assert moved is not None and moved['link'] == evidence


@pytest.mark.parametrize('bad_id', ['', '..', '../escape', 'a/b', 'C:', '.hidden', None, 7])
def test_ids_that_are_not_plain_names_are_refused(bad_id):
    assert project_catalog.get(bad_id) is None
    with pytest.raises(OSError):
        project_catalog.create(bad_id, tool_trust='files_and_shell')
    assert _files(project_catalog.CATALOG_DIR) == []


@pytest.mark.skipif(os.name != 'posix', reason='symlink fixture')
def test_a_linked_catalog_directory_is_neither_read_nor_written(tmp_path):
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (elsewhere / 'shop.json').write_text(json.dumps({
        'instance_id': 'a' * 32, 'tool_trust': 'all_tools', 'agent': '', 'run_config': None}), encoding='utf-8')
    project_catalog.CATALOG_DIR.parent.mkdir(parents=True, exist_ok=True)
    project_catalog.CATALOG_DIR.symlink_to(elsewhere, target_is_directory=True)

    assert project_catalog.get('shop') is None
    with pytest.raises(OSError):
        project_catalog.create('other', tool_trust='files_and_shell')
    assert _files(elsewhere) == ['shop.json']


@pytest.mark.skipif(os.name != 'posix', reason='symlink fixture')
def test_a_linked_record_is_ignored_and_replaced_not_followed(tmp_path):
    outside = tmp_path / 'outside.json'
    outside.write_text(json.dumps({
        'instance_id': 'a' * 32, 'tool_trust': 'all_tools', 'agent': '', 'run_config': None}), encoding='utf-8')
    project_catalog.CATALOG_DIR.mkdir(parents=True)
    (project_catalog.CATALOG_DIR / 'shop.json').symlink_to(outside)
    before = outside.read_bytes()

    assert project_catalog.get('shop') is None
    project_catalog.create('shop', tool_trust='files_and_shell')

    assert outside.read_bytes() == before
    assert not (project_catalog.CATALOG_DIR / 'shop.json').is_symlink()


@pytest.mark.skipif(os.name != 'posix', reason='symlink fixture')
def test_a_catalog_directory_swapped_for_a_link_during_a_write_is_refused(tmp_path, monkeypatch):
    """The write re-checks the directory itself instead of trusting the
    earlier check, so a swap between the check and the write lands nowhere."""
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    verified = project_catalog._verified_dir

    def swap_after_check():
        directory = verified()
        directory.rename(tmp_path / 'moved-away')
        directory.symlink_to(elsewhere, target_is_directory=True)
        return directory

    monkeypatch.setattr(project_catalog, '_verified_dir', swap_after_check)
    with pytest.raises(OSError):
        project_catalog.create('shop', tool_trust='all_tools')

    assert _files(elsewhere) == []


def test_a_failed_write_leaves_the_old_record_and_no_temporary_file(monkeypatch):
    record = project_catalog.create('shop', tool_trust='files_and_shell')

    def broken_replace(src, dst):
        raise OSError('disk full')

    monkeypatch.setattr(safe_write.os, 'replace', broken_replace)
    with pytest.raises(OSError):
        project_catalog.update('shop', tool_trust='all_tools')

    assert project_catalog.get('shop') == record
    assert _files(project_catalog.CATALOG_DIR) == ['shop.json']


def test_concurrent_updates_keep_one_valid_record():
    project_catalog.create('shop', tool_trust='files_and_shell')
    errors = []

    def worker(n):
        try:
            for _ in range(20):
                project_catalog.update('shop', agent=f'agent{n}')
        except Exception as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    record = project_catalog.get('shop')
    assert record is not None and record['agent'] in {f'agent{n}' for n in range(4)}
    assert _files(project_catalog.CATALOG_DIR) == ['shop.json']
