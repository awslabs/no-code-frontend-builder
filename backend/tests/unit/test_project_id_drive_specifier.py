# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A Windows drive specifier must not pass as a project id.

PureWindowsPath('C:/.../projects') / 'D:' == 'D:', so the id escaped
PROJECTS_DIR and every relative containment check passed.
"""
from pathlib import PureWindowsPath

import pytest

import app
from validation import validate_project_id


@pytest.mark.parametrize('bad', ['D:', 'Z:', 'c:', 'proj:x', 'a:b:c'])
def test_colon_ids_are_rejected(bad):
    assert not validate_project_id(bad)


def test_the_join_really_escapes_on_windows():
    assert str(PureWindowsPath('C:/Users/u/projects') / 'D:') == 'D:'


@pytest.mark.parametrize('good', ['my-app', 'App_2', 'legacy name'])
def test_ordinary_ids_still_pass(good):
    assert validate_project_id(good)


def test_route_guard_rejects_a_drive_id(monkeypatch):
    monkeypatch.setattr(app, 'API_TOKEN', 't')
    with app.app.test_client() as client:
        r = client.get('/api/projects/D:/architecture', headers={app.API_AUTH_HEADER_NAME: 't'})
    assert r.status_code == 400
