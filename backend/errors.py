# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Typed API errors for the Flask backend.

Service modules historically reported failures by returning
``({'error': message}, status)`` tuples that ``app._handle_result`` passed to
``jsonify``. ``ApiError`` is the exception form of exactly that contract: a
message and an HTTP status, rendered by the error handler registered in
``app.py`` as the same ``{"error": message}`` body with the same status code.

The subclasses mirror the status codes the service layer actually uses
today. They add no new semantics; pick the one whose status matches the tuple
being replaced.

Raise these only for failures that are meant to reach the HTTP client. A dict
that another Python function inspects is a return value, not an error, and
must stay a return value.
"""

import errno
import os
from pathlib import Path, PurePath, PureWindowsPath

from config import LOG_FILE
from platform_utils import IS_WINDOWS


class ApiError(Exception):
    """A failure that maps directly to an HTTP error response.

    ``status`` is a class attribute on the subclasses so each one is a fixed
    status code; the base class accepts an explicit status for the rare
    one-off code (for example ``207``) without needing a subclass.
    """

    status: int = 500

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.message = message
        if status is not None:
            self.status = status

    def to_response(self) -> tuple[dict[str, str], int]:
        """The ``(body, status)`` tuple this error stands in for."""
        return {'error': self.message}, self.status


class InvalidRequest(ApiError):
    """400: the request body, query, or path parameter is malformed."""

    status = 400


class NotFound(ApiError):
    """404: the referenced project, file, or version does not exist."""

    status = 404


class Conflict(ApiError):
    """409: the request is valid but the current state rejects it."""

    status = 409


class PayloadTooLarge(ApiError):
    """413: an input or the resulting file exceeds a size limit."""

    status = 413


class UnprocessableContent(ApiError):
    """422: the input is well-formed but semantically invalid."""

    status = 422


class InternalError(ApiError):
    """500: an operation failed for a reason the client cannot fix."""

    status = 500


class Unavailable(ApiError):
    """503: a required local component (parser, tool) is not available."""

    status = 503


class UserFacingError(Exception):
    """A non-HTTP failure whose message was written for the user to read.

    ``ApiError`` covers failures raised inside a request; this covers the ones
    raised inside a stream or another error boundary that reports a caught
    exception to the client (see ``client_error_message``). Put it ahead of
    the built-in base an existing ``except`` clause relies on, for example
    ``class KiroCliIncompatible(UserFacingError, RuntimeError)``.
    """

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def log_location(log_file: PurePath = LOG_FILE, home: PurePath | None = None) -> str:
    """The backend log's configured location, with the home folder written the
    way the user guides write it: ``~/<path>`` on macOS and Linux, and
    ``%USERPROFILE%\\<path>`` on Windows (as the Windows guide names the
    projects folder). Messages that name the log are saved in the chat log and
    TRANSCRIPT.md, so they must not carry the user name. A log configured
    outside the home folder is shown as configured."""
    try:
        relative = log_file.relative_to(home or Path.home())
    except ValueError:
        return str(log_file)  # configured outside the home folder
    if IS_WINDOWS:
        return '%USERPROFILE%\\' + str(PureWindowsPath(*relative.parts))
    return '~/' + relative.as_posix()


# The fallback that tells the user where the details of a failure went.
APP_LOG_HINT = f'Details are in the app log ({log_location()}).'

_WRITE_PERMISSION_MESSAGE = ("The app doesn't have permission to write the project files. "
                             "Check the folder's permissions.")

# What to tell the user for an OSError they can act on, chosen by its errno
# alone: the exception's text and filename can name local paths.
_OS_ERROR_MESSAGES = {
    errno.ENOSPC: 'Your disk is full. Free up space and try again.',
    errno.EACCES: _WRITE_PERMISSION_MESSAGE,
    errno.EPERM: _WRITE_PERMISSION_MESSAGE,
    errno.EROFS: 'The project folder is read-only.',
}


def program_start_failure(exc: BaseException, default_name: str,
                          cwd: str | os.PathLike[str] | None = None) -> str | None:
    """Why a program could not be started, for the ``OSError`` raised by
    starting it (``subprocess.Popen``): "<program> was not found." or
    "<program> could not be run (permission denied).". None for any other
    exception, which the caller reports with its own fixed text.

    The program is named by its file name only: the exception's text and its
    full filename can name local paths. ``default_name`` names it when the
    exception carries no filename (Windows' CreateProcess sets none).

    ``cwd`` is the working folder the caller passed. On POSIX a missing or
    unopenable one fails the start with ENOENT, EACCES or EPERM and the
    folder as the filename, which would otherwise be reported as a program
    named after the folder. WSL (Kiro on
    Windows runs through it) is named as WSL rather than as wsl.exe.
    """
    if not isinstance(exc, OSError) or exc.errno not in (errno.ENOENT, errno.EACCES, errno.EPERM):
        return None
    filename = exc.filename
    is_path = isinstance(filename, (str, bytes, os.PathLike))
    if cwd is not None and is_path and os.fsdecode(filename) == os.fsdecode(cwd):
        if exc.errno == errno.ENOENT:
            return 'the project folder was not found.'
        return 'the project folder could not be opened (permission denied).'
    name = Path(os.fsdecode(filename)).name[:80] if is_path else ''
    name = name or default_name
    if name.casefold() in ('wsl.exe', 'wsl'):
        if exc.errno == errno.ENOENT:
            return 'WSL was not found. Install WSL, then try again.'
        return 'WSL could not be run (permission denied).'
    if exc.errno == errno.ENOENT:
        return f'{name} was not found.'
    return f'{name} could not be run (permission denied).'


def client_error_message(exc: BaseException, fallback: str) -> str:
    """The text a client may see for an exception caught at an error boundary.

    ``ApiError`` and ``UserFacingError`` messages were written for the client
    and pass through unchanged. An ``OSError`` whose errno the user can act on
    (disk full, permission denied, read-only) gets a fixed message for that
    errno. Any other exception is unexpected: its text can name local paths or
    library internals, so the client gets ``fallback`` instead and the caller
    logs the exception itself.
    """
    if isinstance(exc, (ApiError, UserFacingError)):
        return exc.message
    if isinstance(exc, OSError):
        actionable = _OS_ERROR_MESSAGES.get(exc.errno) if exc.errno is not None else None
        if actionable is not None:
            return actionable
    return fallback
