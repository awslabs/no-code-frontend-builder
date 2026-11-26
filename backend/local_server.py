# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Serve the backend on loopback and report readiness to the desktop shell.

The desktop shell (``desktop/backend-process.js``) starts this backend and
must not send its per-launch API token to whatever else might be listening
on the port. It therefore passes a per-launch readiness line in
``NO_CODE_FRONTEND_BUILDER_READY_LINE``; ``serve`` prints that line on stdout
only after its own socket is bound and listening. Only the shell's own child
writes to that pipe, so the line proves the listener is that child.

When the port is already taken the backend exits with
``PORT_IN_USE_EXIT_CODE`` instead, without contacting the other program,
and the shell reports that the port is in use.

A backend started by the shell also exits when the shell itself is gone
(POSIX). The shell no longer frees the port by killing whatever listens on
it, so a backend left behind by a crashed app would otherwise block every
later launch. Before it goes it stops the dev-server groups it reported and
has not reaped, which nothing else would stop once the shell is gone.

Project dev servers run in their own process groups, beyond the reach of a
signal to this backend's group. After readiness, the backend reports each
such group it starts and stops on the same stdout, as the readiness line
followed by ``GROUP_STARTED`` or ``GROUP_STOPPED`` and the group's ID. A
started report also carries the leader's start time as ``/bin/ps`` shows it
(POSIX), read while the leader is this backend's unreaped child; the shell
signals the group only while ps still shows that PID with that start time.
A group is reported stopped as soon as anything in the backend reaps its
leader (``poll()`` or ``wait()`` on its ``Popen``, by any caller), since its
ID is free from then on. The shell stops the groups still open once this
backend has exited and its output has been read to the end, and never looks
for processes by name or command line.
"""

import errno
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any

from werkzeug.serving import make_server

from config import logger

READY_LINE_ENV = 'NO_CODE_FRONTEND_BUILDER_READY_LINE'
# Must equal BACKEND_PORT_IN_USE_EXIT_CODE in desktop/backend-process.js
# (checked by desktop/tests/backend-process.test.mjs).
PORT_IN_USE_EXIT_CODE = 98
# Must equal BACKEND_GROUP_STARTED / BACKEND_GROUP_STOPPED in
# desktop/backend-process.js (checked by the same test).
GROUP_STARTED = 'group-started'
GROUP_STOPPED = 'group-stopped'
_ADDRESS_IN_USE = {errno.EADDRINUSE, 10048}  # 10048 is WSAEADDRINUSE on Windows
_LISTEN_BACKLOG = 128
_PARENT_POLL_SECONDS = 1.0

# The readiness line once serve() has printed it; empty when no shell is
# listening (source runs, tests), which makes the reports below no-ops.
_owner_line = ''
_report_lock = threading.Lock()
# The processes leading the groups reported started and not yet reported
# stopped, by PID. Holding each Popen keeps Python from reaping it behind
# our back, so while its poll() is None its PID, and the group ID, are still
# its own.
_open_groups: dict[int, Any] = {}


def _write_report(event: str, pid: int, started: str = '') -> None:
    """Write one report line; the caller holds ``_report_lock``."""
    try:
        sys.stdout.write(f'{_owner_line} {event} {pid} {started}\n' if started else f'{_owner_line} {event} {pid}\n')
        sys.stdout.flush()
    except (OSError, ValueError) as exc:  # the shell's pipe is gone
        logger.debug('process group report skipped: %s', exc)


def _report_reaped(process) -> None:
    """Report ``process``'s group stopped, once, if it is still open."""
    pid = getattr(process, 'pid', None)
    with _report_lock:
        if isinstance(pid, int) and _open_groups.get(pid) is process:
            del _open_groups[pid]
            _write_report(GROUP_STOPPED, pid)


def _report_when_reaped(process, name: str) -> None:
    """Make ``process.<name>()`` report the group stopped once it sees the exit.

    ``poll()`` and ``wait()`` are where Popen reaps its child (``communicate``
    and the context manager go through ``wait()``, and on POSIX
    ``send_signal``, ``terminate`` and ``kill`` through ``poll()``), so every
    caller reports the moment the ID is freed, not only kill_process_tree.
    Popen's own ``__del__`` cleanup never runs while ``_open_groups`` holds
    the process. On Windows the process handle keeps the ID reserved until
    then, so the next ``poll()`` reports it.
    """
    original = getattr(process, name, None)
    if not callable(original):
        return

    def reaping(*args, **kwargs):
        code = original(*args, **kwargs)
        if code is not None:
            _report_reaped(process)
        return code

    reaping.reports_group = True  # type: ignore[attr-defined]
    setattr(process, name, reaping)


def _leader_start_time(pid: int) -> str:
    """The start time ``/bin/ps`` shows for ``pid``, or '' if it cannot tell.

    The same command and locale the desktop shell uses before it signals a
    reported group (``defaultProcessStartTime`` in desktop/backend-process.js),
    so the two compare equal while ``pid`` is the same process. Always ''
    on Windows, where the shell does not compare start times.
    """
    if os.name != 'posix':
        return ''
    try:
        shown = subprocess.run(['/bin/ps', '-o', 'lstart=', '-p', str(pid)], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, encoding='utf-8',
                               env={**os.environ, 'LC_ALL': 'C'}, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning('dev-server group %s: its leader\'s start time could not be read: %s', pid, exc)
        return ''
    return shown.stdout.strip() if shown.returncode == 0 else ''


def report_group_started(process) -> None:
    """Tell the desktop shell that ``process`` leads a new process group.

    Call right after starting a project dev server with
    ``start_new_session=True`` (or ``CREATE_NEW_PROCESS_GROUP`` on Windows),
    before anything else can see ``process``, so the shell can stop it even
    if this backend is gone. Nothing has reaped ``process`` yet, so its PID
    is still its own when its start time is read for the report; without
    one the shell never signals the group (POSIX). From then on the group is
    reported stopped as soon as anything reaps it.
    """
    if not _owner_line:
        return
    pid = getattr(process, 'pid', None)
    if not isinstance(pid, int) or pid <= 1:
        return
    started = _leader_start_time(pid)
    with _report_lock:
        _open_groups[pid] = process
        _write_report(GROUP_STARTED, pid, started)
    for name in ('poll', 'wait'):
        _report_when_reaped(process, name)


def report_group_stopped(process) -> None:
    """Tell the shell that ``process`` has exited and been reaped.

    Its ID may then pass to another process, so the shell must no longer
    signal it. Nothing is reported while the process is still running. For
    a process reported started, the report has already gone out when
    ``poll()`` or ``wait()`` reaped it, so this adds nothing.
    """
    if not _owner_line or process.poll() is None:
        return
    if getattr(process.poll, 'reports_group', False):
        return
    pid = getattr(process, 'pid', None)
    if not isinstance(pid, int) or pid <= 1:
        return
    with _report_lock:
        if _open_groups.get(pid) is process:
            del _open_groups[pid]
        _write_report(GROUP_STOPPED, pid)


def _stop_open_groups(killpg=None) -> None:
    """SIGKILL each reported group whose leader this backend has not reaped.

    Only for when the desktop shell is gone (force-quit or crash) and can no
    longer stop them. A leader that has exited is reaped by ``poll()`` here
    and its group is left alone, as the shell does: its ID may be reused.
    """
    killpg = killpg or getattr(os, 'killpg', None)  # POSIX only, like the parent watch
    if killpg is None:
        return
    with _report_lock:
        groups = list(_open_groups.items())
        _open_groups.clear()
    for pid, process in groups:
        try:
            if process.poll() is None:
                killpg(pid, signal.SIGKILL)
        # Deliberately broad: one group that cannot be stopped must not keep
        # the others, or this backend, running.
        except Exception as exc:  # noqa: BLE001
            logger.debug('stopping dev-server group %s skipped: %s', pid, exc)


def bind_listener(host: str, port: int, *, windows: bool = os.name == 'nt',
                  make_socket=socket.socket) -> socket.socket:
    """A listening TCP socket on ``host:port``.

    Raises OSError (EADDRINUSE when the port is taken). ``windows`` and
    ``make_socket`` are injectable for tests.
    """
    sock = make_socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if not windows:
            # The option werkzeug's own server sets (allow_reuse_address),
            # so a quick relaunch is not refused while old connections are in
            # TIME_WAIT. On POSIX a second socket still cannot bind the same
            # address and port while this one is listening.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # On Windows SO_REUSEADDR means something else: it lets a socket bind
        # an address and port another socket is already listening on, so a
        # program holding the port would go undetected. No option is set
        # there (as socket.create_server does): the plain bind fails while
        # anything listens on the port, and Windows already allows binding a
        # port whose old connections are only in TIME_WAIT.
        sock.bind((host, port))
        sock.listen(_LISTEN_BACKLOG)
    except BaseException:
        sock.close()
        raise
    return sock


def watch_parent(parent_pid: int, *, getppid=os.getppid, stop=None,
                 sleep=time.sleep, poll_seconds: float = _PARENT_POLL_SECONDS) -> bool:
    """Block until the parent process is gone, then stop this backend.

    A POSIX child whose parent dies is re-parented, so ``getppid`` changes.
    Returns True after calling ``stop`` (default: stop the dev-server groups
    still open, then terminate this process group, which the shell created
    for this backend). Injected arguments keep it testable without real
    processes.
    """
    while getppid() == parent_pid:
        sleep(poll_seconds)
    logger.warning('The desktop app that started this backend has exited; stopping')
    (stop or _stop_after_parent_exit)()
    return True


def _stop_after_parent_exit() -> None:
    _stop_open_groups()
    _stop_own_process_group()


def _stop_own_process_group() -> None:
    if os.getpgrp() == os.getpid():
        os.killpg(os.getpgrp(), signal.SIGTERM)
    else:
        os.kill(os.getpid(), signal.SIGTERM)


def serve(app, host: str, port: int) -> None:
    """Bind, report readiness on stdout, then serve ``app`` until stopped."""
    global _owner_line
    ready_line = os.environ.pop(READY_LINE_ENV, '').strip()
    try:
        listener = bind_listener(host, port)
    except OSError as exc:
        if exc.errno in _ADDRESS_IN_USE:
            print(f'Port {port} on {host} is already in use by another program.',
                  file=sys.stderr, flush=True)
            sys.exit(PORT_IN_USE_EXIT_CODE)
        raise
    # werkzeug serves on a duplicate of the descriptor; close the original.
    server = make_server(host, port, app, threaded=True, fd=listener.fileno())
    listener.close()
    if ready_line:
        if os.name == 'posix':
            threading.Thread(target=watch_parent, args=(os.getppid(),),
                             name='parent-watch', daemon=True).start()
        print(ready_line, flush=True)
        _owner_line = ready_line
    server.log_startup()
    server.serve_forever()
