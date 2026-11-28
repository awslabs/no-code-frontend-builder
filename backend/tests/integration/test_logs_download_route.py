# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GET /api/logs/download: the debug-mode "Download debug logs" button."""

import logging

import app


def test_serves_the_backend_log_as_an_attachment(client, tmp_path, monkeypatch):
    log_file = tmp_path / 'no-code-frontend-builder-build.log'
    log_file.write_text('2026-10-12 [INFO] first line\n', encoding='utf-8')
    monkeypatch.setattr(app, 'LOG_FILE', log_file)

    res = client.get('/api/logs/download')

    assert res.status_code == 200
    assert res.mimetype == 'text/plain'
    assert 'attachment' in res.headers['Content-Disposition']
    assert 'no-code-frontend-builder-build.log' in res.headers['Content-Disposition']
    assert res.get_data(as_text=True) == '2026-10-12 [INFO] first line\n'
    assert res.headers.get('Cache-Control') == 'no-cache, max-age=0'


class _UnflushedHandler(logging.StreamHandler):
    """Writes into a large buffer and never flushes on its own."""

    def emit(self, record):
        self.stream.write(self.format(record) + '\n')


def test_flushes_handlers_so_recent_lines_are_included(client, tmp_path, monkeypatch):
    log_file = tmp_path / 'live.log'
    stream = open(log_file, 'w', encoding='utf-8', buffering=1 << 16)
    handler = _UnflushedHandler(stream)
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        monkeypatch.setattr(app, 'LOG_FILE', log_file)
        logging.getLogger('no_code_frontend_builder').warning('line written just before the download')
        assert 'line written' not in log_file.read_text(encoding='utf-8'), 'precondition: still buffered'
        res = client.get('/api/logs/download')
    finally:
        root.removeHandler(handler)
        stream.close()

    assert res.status_code == 200
    assert 'line written just before the download' in res.get_data(as_text=True)


def test_missing_log_is_a_json_404(client, tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'LOG_FILE', tmp_path / 'never-written.log')
    res = client.get('/api/logs/download')
    assert res.status_code == 404
    assert res.get_json() == {'error': 'No log file has been written yet'}


def test_requires_the_per_launch_token(flask_app, tmp_path, monkeypatch):
    log_file = tmp_path / 'secret.log'
    log_file.write_text('local paths and subprocess output\n', encoding='utf-8')
    monkeypatch.setattr(app, 'LOG_FILE', log_file)
    monkeypatch.setattr(app, 'API_TOKEN', 'expected-token')
    monkeypatch.setattr(app, 'API_ALLOW_UNAUTHENTICATED', False)

    with flask_app.test_client() as c:
        anonymous = c.get('/api/logs/download')
        authorized = c.get('/api/logs/download', headers={app.API_AUTH_HEADER_NAME: 'expected-token'})

    assert anonymous.status_code == 401
    assert b'local paths' not in anonymous.get_data()
    assert authorized.status_code == 200
