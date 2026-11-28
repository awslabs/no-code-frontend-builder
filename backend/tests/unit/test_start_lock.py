# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Concurrent /start calls for one project must spawn exactly one dev server."""

import socket
import threading
import time

import process_manager
from state import AppState


def test_concurrent_starts_spawn_once(tmp_path, monkeypatch):
    (tmp_path / 'proj' / 'src').mkdir(parents=True)
    (tmp_path / 'proj' / 'package.json').write_text('{"dependencies": {"react": "1"}}')
    monkeypatch.setattr(process_manager, 'PROJECTS_DIR', tmp_path)
    # keep the start path free of side effects
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda p: None)
    monkeypatch.setattr('snapshot_service.ensure_baseline_version', lambda p: None)
    monkeypatch.setattr('settings_service.effective_project_settings', lambda p: {})

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(('127.0.0.1', 0))
    listener.listen(8)
    port = listener.getsockname()[1]

    spawns = []

    class LiveChild:
        pid = 4242

        def poll(self):
            return None

    def fake_start(project_id, project_path, project, app_state):
        spawns.append(project_id)
        time.sleep(0.2)  # widen the race window
        # A port is reused only while the project's own child is alive.
        project['port'] = port
        project['dev_process'] = LiveChild()
        return {'port': port, 'url': f'http://localhost:{port}', 'type': 'frontend'}

    monkeypatch.setattr(process_manager, 'start_frontend_project', fake_start)
    # LiveChild listens nowhere: the test's listener stands in for its own,
    # and pid 4242 is never signalled.
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port: 'child')
    monkeypatch.setattr(process_manager, 'kill_process_tree', lambda proc: None)
    # Liveness is read without reaping (waitid); LiveChild is running there too.
    monkeypatch.setattr(process_manager, '_peek_exit', lambda pid: False)

    state = AppState()
    results = []

    def call():
        results.append(process_manager.start_project_dev_server_v2('proj', state))

    threads = [threading.Thread(target=call) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    listener.close()

    assert len(spawns) == 1, f'expected one spawn, got {len(spawns)}'
    assert all(r.get('port') == port for r in results), results


def test_project_lock_is_stable_per_id():
    state = AppState()
    assert state.project_lock('a') is state.project_lock('a')
    assert state.project_lock('a') is not state.project_lock('b')
