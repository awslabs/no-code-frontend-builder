# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What an error boundary may show the client for a caught exception.

Messages written for the user (``ApiError`` and ``UserFacingError``) pass
through, and an OSError the user can act on gets fixed advice chosen by its
errno. Any other exception's text can name local paths or library internals,
so the client gets the boundary's fixed fallback instead.
"""

import errno
from pathlib import Path, PureWindowsPath

import pytest

import config
import errors
import kiro_cli
import kiro_integration
from errors import ApiError, Conflict, UserFacingError, client_error_message

FALLBACK = 'Something failed. Details are in the app log.'


@pytest.mark.parametrize('error', [
    Conflict('Project is still building'),
    ApiError('Partially deleted', status=207),
    UserFacingError('Update Kiro CLI, then try again.'),
    kiro_cli.KiroCliIncompatible('Update Kiro CLI, then try again.'),
    kiro_cli.KiroAgentNotPrepared('Could not prepare the Kiro agent for this project.'),
    kiro_integration.BuildSuperseded('This project was removed or replaced while it was building.'),
], ids=lambda error: type(error).__name__)
def test_messages_written_for_the_user_pass_through(error):
    assert client_error_message(error, FALLBACK) == str(error)


DISK_FULL = 'Your disk is full. Free up space and try again.'
NO_PERMISSION = ("The app doesn't have permission to write the project files. "
                 "Check the folder's permissions.")
READ_ONLY = 'The project folder is read-only.'


@pytest.mark.parametrize('error, advice', [
    (OSError(errno.ENOSPC, 'No space left on device', '/Users/someone/Documents/projects/app'), DISK_FULL),
    (OSError(errno.EACCES, 'Permission denied', '/Users/someone/Documents/projects/app'), NO_PERMISSION),
    (PermissionError(errno.EACCES, 'Permission denied', '/Users/someone/.kiro/agents'), NO_PERMISSION),
    (OSError(errno.EPERM, 'Operation not permitted', '/Users/someone/Documents/projects/app'), NO_PERMISSION),
    (PermissionError(errno.EPERM, 'Operation not permitted'), NO_PERMISSION),
    (OSError(errno.EROFS, 'Read-only file system', '/Volumes/Archive/projects/app'), READ_ONLY),
], ids=['ENOSPC', 'EACCES', 'EACCES-PermissionError', 'EPERM', 'EPERM-PermissionError', 'EROFS'])
def test_actionable_os_errors_get_fixed_advice_by_errno(error, advice):
    message = client_error_message(error, FALLBACK)
    assert message == advice
    # Built from literals only: nothing of the exception's text or filename.
    assert error.strerror not in message
    assert '/Users/someone' not in message and '/Volumes' not in message


@pytest.mark.parametrize('error', [
    OSError(errno.ENOENT, 'No such file or directory', '/Users/someone/Documents/projects/app'),
    OSError(errno.EIO, 'Input/output error', '/Users/someone/Documents/projects/app'),
    OSError('template copy failed'),  # no errno at all
    FileExistsError(errno.EEXIST, 'File exists', '/Users/someone/Documents/projects/app'),
    RuntimeError('kiro-cli process has no stdout pipe'),
    ValueError('invalid literal for int() with base 10'),
    KeyError('settings'),
], ids=lambda error: type(error).__name__)
def test_any_other_exception_gets_the_fallback(error):
    assert client_error_message(error, FALLBACK) == FALLBACK


@pytest.mark.parametrize('error_type, builtin', [
    (kiro_cli.KiroCliIncompatible, RuntimeError),
    (kiro_cli.KiroAgentNotPrepared, RuntimeError),
    (kiro_integration.BuildSuperseded, RuntimeError),
])
def test_user_facing_kiro_errors_are_still_caught_by_their_builtin_base(error_type, builtin):
    """Callers that catch the built-in base keep working."""
    with pytest.raises(builtin, match='try again'):
        raise error_type('Fix it, then try again.')


def test_the_log_hint_names_the_configured_log_file():
    assert errors.APP_LOG_HINT == f'Details are in the app log ({errors.log_location(config.LOG_FILE)}).'
    assert config.LOG_FILE.name in errors.APP_LOG_HINT


def test_log_location_shortens_the_home_directory_on_macos_and_linux(monkeypatch):
    monkeypatch.setattr(errors, 'IS_WINDOWS', False)
    home = Path('/Users/someone')
    assert errors.log_location(home / 'no-code-frontend-builder-build.log', home) == \
        '~/no-code-frontend-builder-build.log'
    # A log configured outside the home directory is shown as configured.
    assert errors.log_location(Path('/var/log/ncfb.log'), home) == str(Path('/var/log/ncfb.log'))


def test_log_location_names_the_home_folder_as_userprofile_on_windows(monkeypatch):
    """The hint is saved in the chat log and TRANSCRIPT.md, which ship with a
    ZIP export: under the home folder it never carries the user name."""
    monkeypatch.setattr(errors, 'IS_WINDOWS', True)
    home = PureWindowsPath('C:/Users/someone')
    assert errors.log_location(home / 'no-code-frontend-builder-build.log', home) == \
        r'%USERPROFILE%\no-code-frontend-builder-build.log'
    assert errors.log_location(home / 'logs' / 'ncfb.log', home) == r'%USERPROFILE%\logs\ncfb.log'
    # Windows paths compare without case.
    assert errors.log_location(PureWindowsPath('c:/users/SOMEONE/ncfb.log'), home) == r'%USERPROFILE%\ncfb.log'
    # A log configured outside the home folder is shown as configured.
    assert errors.log_location(PureWindowsPath('D:/logs/ncfb.log'), home) == r'D:\logs\ncfb.log'
    assert 'someone' not in errors.log_location(home / 'no-code-frontend-builder-build.log', home)


@pytest.mark.parametrize(('exc', 'expected'), [
    (FileNotFoundError(errno.ENOENT, 'No such file or directory', '/Users/someone/.local/bin/kiro-cli'),
     'kiro-cli was not found.'),
    (PermissionError(errno.EACCES, 'Permission denied', '/Users/someone/node/bin/npm'),
     'npm could not be run (permission denied).'),
    (PermissionError(errno.EPERM, 'Operation not permitted', b'/Users/someone/bin/pnpm'),
     'pnpm could not be run (permission denied).'),
    # Windows' CreateProcess sets no filename: the caller's name is used.
    (FileNotFoundError(errno.ENOENT, 'The system cannot find the file specified'), 'wsl.exe was not found.'),
], ids=['missing', 'not-executable', 'eperm-bytes', 'no-filename'])
def test_program_start_failure_names_the_program_without_its_folder(exc, expected):
    assert errors.program_start_failure(exc, 'wsl.exe') == expected
    assert 'someone' not in expected


@pytest.mark.parametrize('exc', [
    OSError(errno.ENOSPC, 'No space left on device', '/Users/someone/x'),
    OSError('no errno'),
    RuntimeError('/Users/someone/x'),
    ValueError('embedded null byte'),
])
def test_program_start_failure_leaves_other_errors_to_the_caller(exc):
    assert errors.program_start_failure(exc, 'npm') is None
