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
