# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The ApiError handler must render exactly what the tuple convention renders.

Service modules are being migrated from ``return {'error': msg}, status`` to
``raise <ApiError subclass>(msg)``. These tests pin the contract that makes the
migration invisible to clients: for every subclass, a raised error and the
equivalent returned tuple produce the same status code and the same response
bytes through the same route.
"""

from unittest.mock import patch

import pytest

import errors
from errors import (
    ApiError,
    Conflict,
    InternalError,
    InvalidRequest,
    NotFound,
    PayloadTooLarge,
    Unavailable,
    UnprocessableContent,
)

SUBCLASSES = [
    (InvalidRequest, 400),
    (NotFound, 404),
    (Conflict, 409),
    (PayloadTooLarge, 413),
    (UnprocessableContent, 422),
    (InternalError, 500),
    (Unavailable, 503),
]


def _get(client, route_target):
    with patch('app.project_service.get_project', **route_target):
        return client.get('/api/projects/x')


class TestApiErrorHandler:
    @pytest.mark.parametrize('cls,status', SUBCLASSES)
    def test_raised_error_matches_returned_tuple(self, client, cls, status):
        message = f'{cls.__name__} happened'
        raised = _get(client, {'side_effect': cls(message)})
        returned = _get(client, {'return_value': ({'error': message}, status)})

        assert raised.status_code == status
        assert raised.status_code == returned.status_code
        assert raised.get_json() == {'error': message}
        assert raised.data == returned.data
        assert raised.content_type == returned.content_type

    def test_base_class_with_explicit_status(self, client):
        raised = _get(client, {'side_effect': ApiError('partial', status=207)})
        returned = _get(client, {'return_value': ({'error': 'partial'}, 207)})
        assert raised.status_code == 207
        assert raised.data == returned.data

    def test_non_ascii_message_matches(self, client):
        # jsonify's escaping rules apply identically on both paths.
        message = 'Text must be 1–20000 characters'
        raised = _get(client, {'side_effect': InvalidRequest(message)})
        returned = _get(client, {'return_value': ({'error': message}, 400)})
        assert raised.data == returned.data

    def test_unrelated_exceptions_are_not_handled(self, client):
        # The handler is scoped to ApiError; other exceptions keep Flask's
        # default behaviour (500 through the test client's propagation off).
        from app import app
        app.config['PROPAGATE_EXCEPTIONS'] = False
        try:
            r = _get(client, {'side_effect': RuntimeError('boom')})
            assert r.status_code == 500
            assert r.get_json() is None
        finally:
            app.config['PROPAGATE_EXCEPTIONS'] = None


class TestErrorsModule:
    @pytest.mark.parametrize('cls,status', SUBCLASSES)
    def test_subclass_status_and_response(self, cls, status):
        err = cls('why')
        assert isinstance(err, ApiError)
        assert err.status == status
        assert err.message == 'why'
        assert str(err) == 'why'
        assert err.to_response() == ({'error': 'why'}, status)

    def test_every_subclass_has_a_distinct_status(self):
        statuses = [
            cls.status for cls in vars(errors).values()
            if isinstance(cls, type) and issubclass(cls, ApiError) and cls is not ApiError
        ]
        assert len(statuses) == len(set(statuses)) == len(SUBCLASSES)

    def test_explicit_status_overrides_default(self):
        assert ApiError('x', status=207).to_response() == ({'error': 'x'}, 207)
        assert NotFound('x').status == 404
