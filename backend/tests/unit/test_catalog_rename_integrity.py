# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path
from unittest.mock import Mock

import pytest

import project_catalog as catalog
import project_service as service
from errors import Conflict, InternalError
from state import AppState


@pytest.fixture
def managed(tmp_path, monkeypatch):
    slot = tmp_path / 'shop'
    slot.mkdir()
    monkeypatch.setattr(service, 'PROJECTS_DIR', tmp_path)
    monkeypatch.setattr(service.time, 'sleep', lambda _: None)
    state = AppState()
    state.set_project('shop', {'id': 'shop', 'path': str(slot), 'status': 'built'})
    return slot, state


def test_destination_recovery_record_survives_refusal(managed, monkeypatch):
    slot, state = managed
    original = catalog.create('shop', tool_trust='files_and_shell')
    recovery = catalog.create('renamed', tool_trust='all_tools', agent='builder')
    stop = Mock(side_effect=AssertionError('unexpected preview stop'))
    monkeypatch.setattr(service, '_stop_project_dev_server_locked', stop)

    with pytest.raises(Conflict):
        service.rename_project('shop', 'Renamed', state)

    assert catalog.get('shop') == original and catalog.get('renamed') == recovery
    assert slot.is_dir() and not (slot.parent / 'renamed').exists()
    assert state.get_project('shop') is not None and state.get_project('renamed') is None
    stop.assert_not_called()


def test_occupied_dangling_destination_is_not_replaced(managed, monkeypatch):
    slot, state = managed
    target = slot.parent / 'renamed'
    # Report an occupied name to lstat, without creating a link or a target.
    lstat = service.os.lstat
    monkeypatch.setattr(service.os, 'lstat', lambda path, *a, **kw:
                        lstat(slot if path == target else path, *a, **kw))
    with pytest.raises(Conflict):
        service.rename_project('shop', 'Renamed', state)
    assert slot.is_dir() and catalog.get('renamed') is None


@pytest.mark.parametrize('stage', [True, False])
def test_unreadable_existing_source_is_not_treated_as_absent(monkeypatch, stage):
    catalog.create('shop', tool_trust='files_and_shell')
    src = catalog.CATALOG_DIR / 'shop.json'
    original = src.read_bytes()
    if not stage:
        recovery = catalog.create('renamed', tool_trust='all_tools')
    with monkeypatch.context() as m:
        m.setattr(catalog, '_read', lambda *_a, **_kw: None)
        with pytest.raises(OSError):
            catalog.move('shop', 'renamed', keep_source=stage)
    assert src.read_bytes() == original
    assert catalog.get('renamed') == (None if stage else recovery)


@pytest.mark.parametrize('source_record', [True, False], ids=['recorded', 'legacy'])
@pytest.mark.parametrize('replacement', [False, True], ids=['unchanged', 'different-instance'])
def test_folder_failure_removes_only_own_stage(managed, monkeypatch, source_record, replacement):
    slot, state = managed
    original = catalog.create('shop', tool_trust='files_and_shell') if source_record else None
    survivor = None

    def fail_move(path, target):
        nonlocal survivor
        assert path == slot and target.name == 'renamed'
        assert catalog.get('renamed') == original
        if replacement:
            survivor = catalog.create('renamed', tool_trust='files_and_shell')
        raise PermissionError('simulated folder move failure')

    monkeypatch.setattr(Path, 'rename', fail_move)
    with pytest.raises(InternalError, match='Could not rename the project folder'):
        service.rename_project('shop', 'Renamed', state)
    assert slot.is_dir() and state.get_project('shop') is not None
    assert catalog.get('shop') == original and catalog.get('renamed') == survivor
