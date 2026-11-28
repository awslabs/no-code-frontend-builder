# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Integration tests for /api/health and the starter routes."""


class TestHealth:
    def test_health(self, client, fresh_app_state):
        r = client.get('/api/health')
        assert r.status_code == 200
        assert r.get_json() == {'status': 'ok'}


class TestStarterRoutes:
    def test_list_and_get(self, client):
        r = client.get('/api/starters')
        assert r.status_code == 200
        starters = r.get_json()['starters']
        assert len(starters) == 8
        assert all('prompt' not in s for s in starters)
        one = client.get(f"/api/starters/{starters[0]['id']}")
        assert one.status_code == 200
        assert len(one.get_json()['starter']['prompt']) >= 300

    def test_missing_and_invalid_ids(self, client):
        assert client.get('/api/starters/does-not-exist').status_code == 404
        assert client.get('/api/starters/..%2Fprompt').status_code in (400, 404)
        assert client.get('/api/starters/Bad_Id').status_code == 400
