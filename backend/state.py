# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Centralized mutable state for the No-Code Frontend Builder backend."""

import threading


class AppState:
    """Encapsulates all shared mutable state for the application."""

    def __init__(self):
        self.projects: dict = {}
        self.running_processes: dict = {}
        self._lock = threading.Lock()
        self._project_locks: dict = {}

    # ── Project state ──────────────────────────────────────────────

    def get_project(self, project_id: str) -> dict | None:
        return self.projects.get(project_id)

    def set_project(self, project_id: str, data: dict):
        # Direct in-process registrations can point at an ordinary directory
        # outside the managed catalog. Remember its identity, not just its name.
        from project_files import registered_directory_witness
        witness = registered_directory_witness(project_id, data)
        if witness is not None:
            data['_registered_directory'] = witness
        else:
            data.pop('_registered_directory', None)
        self.projects[project_id] = data

    def remove_project(self, project_id: str):
        self.projects.pop(project_id, None)

    def project_lock(self, project_id: str) -> threading.Lock:
        """A stable per-project lock for check-then-act sections (dev-server
        start/stop): two concurrent starts of one project used to both pass
        the not-running check, run npm install twice in the same directory,
        and leak the first spawned Vite process."""
        with self._lock:
            return self._project_locks.setdefault(project_id, threading.Lock())

    def list_projects(self) -> dict:
        return self.projects

    # ── Process state (thread-safe) ────────────────────────────────

    def register_process(self, project_id: str, proc):
        with self._lock:
            self.running_processes[project_id] = proc

    def get_process(self, project_id: str):
        with self._lock:
            return self.running_processes.get(project_id)

    def remove_process(self, project_id: str):
        with self._lock:
            self.running_processes.pop(project_id, None)

    def get_running_project_ids(self) -> list[str]:
        with self._lock:
            return list(self.running_processes.keys())


# Singleton instance — imported by all modules that need shared state
app_state = AppState()
