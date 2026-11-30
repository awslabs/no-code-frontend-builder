# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import errno
from pathlib import Path
from unittest.mock import Mock

import pytest

import project_catalog


@pytest.mark.parametrize('with_instance', [False, True])
def test_linked_catalog_is_refused_before_record_access(monkeypatch, with_instance):
    record = project_catalog.create('shop', tool_trust='files_and_shell')
    path = project_catalog.CATALOG_DIR / 'shop.json'
    before = path.read_bytes()
    read = Mock(side_effect=AssertionError('unexpected read'))
    unlink = Mock(side_effect=AssertionError('unexpected unlink'))
    monkeypatch.setattr(project_catalog, '_catalog_dir_is_linked', lambda: True)
    monkeypatch.setattr(project_catalog, '_read', read)
    monkeypatch.setattr(Path, 'unlink', unlink)

    with pytest.raises(OSError) as error:
        project_catalog.remove('shop', instance_id=record['instance_id'] if with_instance else None)

    assert error.value.errno == errno.ELOOP
    read.assert_not_called()
    unlink.assert_not_called()
    assert path.read_bytes() == before


@pytest.mark.parametrize('instance', [None, 'a' * 32])
def test_remove_does_not_create_missing_catalog(instance):
    assert project_catalog.remove('shop', instance_id=instance) is False
    assert not project_catalog.CATALOG_DIR.exists()
