# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""4.0.8: a folder the app can't read is explained, not an HTTP 500.

The 4.0.7 manual test selected a valid project folder with mode 000 from
its parent. Analysis raised PermissionError from Path.exists() and the
wizard showed only "Project analysis failed (HTTP 500)".
"""

import os
import sys

import pytest

import project_service
from errors import InvalidRequest
from state import AppState

pytestmark = pytest.mark.skipif(
    sys.platform == 'win32' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
    reason='needs POSIX permissions enforced for this user')


@pytest.fixture
def unreadable(tmp_path):
    folder = tmp_path / 'denied'
    folder.mkdir()
    (folder / 'package.json').write_text('{"scripts": {"dev": "vite"}}', encoding='utf-8')
    folder.chmod(0)
    try:
        yield folder
    finally:
        folder.chmod(0o755)


def _assert_explained(exc_info, folder):
    message = exc_info.value.message if hasattr(exc_info.value, 'message') else str(exc_info.value)
    assert message == project_service.UNREADABLE_FOLDER_MESSAGE
    assert str(folder) not in message and 'Errno' not in message
    assert exc_info.value.status == 400


def test_analysis_of_an_unreadable_folder_is_a_clear_400(unreadable):
    with pytest.raises(InvalidRequest) as exc_info:
        project_service.analyze_project({'path': str(unreadable)}, AppState())
    _assert_explained(exc_info, unreadable)


def test_import_of_an_unreadable_folder_is_a_clear_400(unreadable, tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)

    with pytest.raises(InvalidRequest) as exc_info:
        project_service.import_project({'path': str(unreadable), 'copy': True, 'config': {}}, AppState())
    _assert_explained(exc_info, unreadable)
    assert list(projects.iterdir()) == []
