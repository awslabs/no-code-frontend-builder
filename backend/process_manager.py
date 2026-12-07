# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Process lifecycle management: start/stop dev servers, kill process trees."""

import collections
import contextlib
import errno
import os
import re
import sys
import signal
import socket
import time
import shutil
import subprocess
import logging
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import local_server
from config import PROJECTS_DIR, logger
from errors import APP_LOG_HINT, InternalError, NotFound, program_start_failure
from project_catalog import restore_run_config
from project_files import authorized_project_root
from platform_utils import find_npm_executable, IS_WINDOWS
from sse import sse_event
from validation import (
    CONFIG_ALLOWED_LAUNCHERS, CONFIG_ALLOWED_OPTION_TOKENS, ProjectConfigError,
    validate_path_within_directory, validate_project_config,
    validate_unlinked_project_path,
)


# How long a launched dev server gets to accept connections before the
# preview is reported unavailable. The restart path always waited this long.
PREVIEW_READY_TIMEOUT_S = 30.0
# Install deadlines (unchanged): opening a project allows 120 s; the build,
# restart and configured-import installs allow 180 s.
START_INSTALL_TIMEOUT_S = 120
INSTALL_TIMEOUT_S = 180

_NETWORK_HINT = 'Check your network connection and any npm proxy or registry settings, then retry the preview.'


class PreviewStartError(InternalError):
    """A dev server could not be started for a project.

    ``kind`` is a stable code (``InstallFailed``, ``InstallTimeout``,
    ``PortInUse``, ``PreviewLaunchFailed``, ``PreviewExited``,
    ``PreviewNotReady``) and ``hint`` says what to try; both travel in the
    JSON body next to ``error`` so the renderer can show them instead of an
    HTML 500.
    """

    def __init__(self, kind: str, message: str, hint: str):
        super().__init__(message)
        self.kind = kind
        self.hint = hint

    def to_response(self) -> tuple[dict[str, str], int]:
        return {'error': self.message, 'type': self.kind, 'hint': self.hint}, self.status


def _launch_failure(exc: BaseException | None = None, cwd: str | None = None) -> PreviewStartError:
    """The typed error for a dev server that could not even be launched.

    Pass the exception only when it came from starting the program
    (``subprocess.Popen``): then a program that is missing or cannot be run
    is named by its file name (``errors.program_start_failure``), because the
    user can act on that (an imported project whose yarn or pnpm is not
    installed). The same errnos from any other step are about something else
    (a folder, a signal), so those steps, like any other failure, get fixed
    text. The exception's own text, which can name local paths, is never
    used; the caller logs it.
    """
    reason = program_start_failure(exc, 'the start command', cwd) if exc is not None else None
    if reason is not None:
        message = f'The preview server could not be started: {reason}'
    else:
        message = f'The preview server could not be started. {APP_LOG_HINT}'
    return PreviewStartError('PreviewLaunchFailed', message, 'Retry the preview.')


def _loopback_listener(port: int) -> bool:
    """True when a loopback listener accepts a TCP connection on ``port``.

    ``localhost`` tries both address families: a configured import's dev
    server may bind ``::1`` only. A connection whose two ends are the same
    address is TCP self-connect on an unbound ephemeral port, not a listener.
    """
    try:
        with socket.create_connection(('localhost', port), timeout=0.5) as conn:
            return conn.getsockname() != conn.getpeername()
    except OSError:
        return False


def _port_accepts(port: int) -> bool:
    """The launched dev server's port accepts connections (not yet proof that it is the server's)."""
    return _loopback_listener(port)


# lsof is part of the macOS base system; on Linux it is optional. Only these
# fixed system paths are run, never a PATH lookup.
_LSOF_PATHS = ('/usr/sbin/lsof', '/usr/bin/lsof', '/bin/lsof')
_LSOF_TIMEOUT_S = 3.0
# The loopback addresses a ``localhost`` URL can reach (a browser may resolve
# it to either), with the address family lsof reports for each.
_LOCALHOST_ADDRESSES = ('127.0.0.1', '::1')
_LOOPBACK_FAMILY = {'127.0.0.1': 'IPv4', '::1': 'IPv6'}
# The unspecified address of each family as lsof may print it (``*`` for both).
_UNSPECIFIED = {'IPv4': frozenset({'*', '0.0.0.0'}), 'IPv6': frozenset({'*', '::'})}


def _lsof_executable() -> str | None:
    if IS_WINDOWS:
        return None
    return next((path for path in _LSOF_PATHS if os.path.isfile(path) and os.access(path, os.X_OK)), None)


def _loopback_answers(port: int, hosts: tuple[str, ...] = _LOCALHOST_ADDRESSES) -> set[str]:
    """The loopback addresses in ``hosts`` at which something accepts a TCP connection on ``port``.

    By default both families: a URL that says ``localhost`` may be resolved
    to either. A connection to itself (an unbound ephemeral port) is not an
    answer.
    """
    answers = set()
    for host in hosts:
        family = socket.AF_INET6 if _LOOPBACK_FAMILY[host] == 'IPv6' else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as conn:
                conn.settimeout(0.5)
                conn.connect((host, port))
                if conn.getsockname()[:2] != conn.getpeername()[:2]:
                    answers.add(host)
        except OSError:
            continue
    return answers


def _address_family(address: str) -> str | None:
    """The family a literal local address belongs to; None for lsof's ``*``, which names either."""
    if address == '*':
        return None
    return 'IPv6' if ':' in address else 'IPv4'


def _tcp_listeners(lsof: str, port: int, timeout: float) -> list[tuple[int, str | None, str]] | None:
    """(process group, address family, local address) of every TCP listener
    on ``port`` that lsof can see, or None when lsof could not run.

    The family is lsof's file type (``IPv4`` or ``IPv6``): it is the only
    thing that tells the two unspecified addresses apart, which lsof prints
    alike as ``*``. Without it a literal address still gives its family, and
    ``*`` gets None. Processes of other users are invisible to an
    unprivileged lsof.
    """
    try:
        result = subprocess.run(
            [lsof, '-nP', '-w', '-a', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fpgtn'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(f"[START] Could not list the listeners on port {port}: {exc}")
        return None
    if result.returncode not in (0, 1):  # 1: no listener matched
        logger.warning(f"[START] lsof exited {result.returncode} listing the listeners on port {port}")
        return None
    listeners = []
    group = -1
    family = None
    for line in result.stdout.splitlines():
        tag, value = line[:1], line[1:]
        if tag == 'p':
            group = -1  # a process whose group lsof does not report is nobody's
            family = None
        elif tag == 'g':
            group = int(value) if value.isdigit() else -1
        elif tag == 'f':
            family = None  # a new file; its type line follows
        elif tag == 't':
            family = value if value in ('IPv4', 'IPv6') else None
        elif tag == 'n':
            address = value.rsplit(':', 1)[0].strip('[]')
            listeners.append((group, family or _address_family(address), address))
    return listeners


def _group_listen_ports(process) -> list[int] | None:
    """The TCP ports the process group led by ``process`` listens on, or
    None when that can't be seen (no lsof, or lsof failed).

    Diagnostic only: when a preview never answers on the assigned port, the
    port it did open says why (a dev server that ignored the port it was
    given starts on its own default).
    """
    lsof = _lsof_executable()
    pid = getattr(process, 'pid', None)
    if lsof is None or not isinstance(pid, int) or pid <= 1:
        return None
    try:
        result = subprocess.run(
            [lsof, '-nP', '-w', '-a', '-g', str(pid), '-iTCP', '-sTCP:LISTEN', '-Fn'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=_LSOF_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode not in (0, 1):
        return None
    ports = set()
    for line in result.stdout.splitlines():
        if line.startswith('n'):
            port = line.rsplit(':', 1)[-1]
            if port.isdigit():
                ports.add(int(port))
    return sorted(ports)


def _log_not_ready(project_id, process, port: int, failure: 'PreviewStartError') -> None:
    """Log where a preview that never answered on ``port`` is listening instead."""
    if failure.kind != 'PreviewNotReady':
        return
    ports = _group_listen_ports(process)
    if ports is None:
        return
    if ports:
        logger.error(f"[START] {project_id}: the preview server listens on {', '.join(map(str, ports))}, "
                     f"not on the assigned port {port}")
    else:
        logger.error(f"[START] {project_id}: the preview server listens on no TCP port")


_OUTPUT_TAIL_LINES = 40
_OUTPUT_CHUNK_BYTES = 4096
_OUTPUT_LINE_CHARS = 400
_OUTPUT_DRAIN_WAIT_S = 1.0


class _OutputTail:
    """The last lines a dev server wrote, kept for the app log if it fails to start.

    A daemon thread drains the pipe for as long as the server runs, so the
    pipe never fills and stalls the server, and memory stays bounded: reads
    are at most ``_OUTPUT_CHUNK_BYTES`` (a long line without a newline is
    kept in pieces), only the last ``_OUTPUT_TAIL_LINES`` are kept, and each
    is cut to ``_OUTPUT_LINE_CHARS`` characters. Nothing here reaches the client.
    """

    def __init__(self, stream):
        self._lines: collections.deque[str] = collections.deque(maxlen=_OUTPUT_TAIL_LINES)
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._drain, args=(stream,), daemon=True,
                                        name='dev-server-output')
        self._thread.start()

    def _drain(self, stream) -> None:
        try:
            for chunk in iter(lambda: stream.readline(_OUTPUT_CHUNK_BYTES), b''):
                line = chunk.decode('utf-8', 'replace').rstrip()[:_OUTPUT_LINE_CHARS]
                with self._lock:
                    self._lines.append(line)
        except (OSError, ValueError):
            pass  # the pipe was closed under the reader
        finally:
            with contextlib.suppress(OSError):
                stream.close()

    def lines(self) -> list[str]:
        """The kept lines, after giving a just-stopped server's last writes time to arrive."""
        self._thread.join(_OUTPUT_DRAIN_WAIT_S)
        with self._lock:
            return list(self._lines)


def _log_output_tail(project_id, tail: '_OutputTail | None') -> None:
    lines = [line for line in tail.lines() if line.strip()] if tail is not None else []
    if lines:
        logger.error(f"[START] {project_id}: the preview server's last output:\n" + '\n'.join(lines))
    else:
        logger.error(f"[START] {project_id}: the preview server wrote no output")


def _serves_address(family: str | None, local: str, address: str) -> bool:
    """Whether a listener on ``local`` of ``family`` is the one that answers at loopback ``address``.

    Only a listener of the address's own family counts, bound to that
    address or to its family's unspecified address: an IPv4 wildcard proves
    127.0.0.1 only, and an IPv6 wildcard ::1 only (lsof cannot tell whether
    an IPv6 socket also accepts IPv4).
    """
    wanted = _LOOPBACK_FAMILY[address]
    return family == wanted and (local == address or local in _UNSPECIFIED[wanted])


def _listener_owner(process, port: int, hosts: tuple[str, ...] = _LOCALHOST_ADDRESSES) -> str:
    """Who answers on ``port`` at ``hosts``: this launch, another program, or nobody yet.

    ``hosts`` are the loopback addresses the URL to be advertised can reach:
    both for one that says ``localhost`` (the default), or the one address a
    URL names.

    - ``'child'``: something answers at ``hosts``, every listener lsof sees
      on the port is in ``process``'s group (dev servers are spawned as
      group leaders, so the group id is the child's pid; npm's vite child is
      in it), and each address in ``hosts`` that answers is served by one of
      those listeners of its own family (``_serves_address``).
    - ``'other'``: a process outside that group listens on the port.
    - ``'none'``: nothing answers at ``hosts``, an answer there has no
      listener lsof can see of its family (another user's), or lsof failed:
      not ready, check again.
    - ``'unchecked'``: no lsof (Windows, a Linux without it), so the answer
      alone has to do. macOS always has lsof; without it, nothing is ready.
    """
    answers = _loopback_answers(port, hosts)
    if not answers:
        return 'none'
    lsof = _lsof_executable()
    if lsof is None:
        return 'none' if sys.platform == 'darwin' else 'unchecked'
    listeners = _tcp_listeners(lsof, port, _LSOF_TIMEOUT_S)
    if listeners is None:
        return 'none'
    if any(group != process.pid for group, _family, _local in listeners):
        return 'other'
    if all(any(_serves_address(family, local, address) for _group, family, local in listeners)
           for address in answers):
        return 'child'
    return 'none'


def _port_in_use(port: int) -> PreviewStartError:
    return PreviewStartError('PortInUse', f'Another program is already using port {port}.',
                             'Retry the preview to start it on a free port.')


def _port_taken(port: int) -> PreviewStartError | None:
    """The error for a port that already has a listener before a launch.

    Checked just before spawning: no child of this launch exists yet, so a
    listener belongs to another program (or a server this app no longer
    tracks). A listener that appears after this check is caught by
    ``_wait_for_preview``, which accepts only this launch's own listener.
    """
    if not _loopback_listener(port):
        return None
    logger.warning(f"[START] Port {port} already has a listener; not launching the preview there")
    return _port_in_use(port)


# npm's error code line: "npm error code E404" (npm 10 and later) or
# "npm ERR! code E404" (npm 6 to 9). Codes come from a fixed vocabulary
# (ENOTFOUND, ECONNREFUSED, ETIMEDOUT, E404, ERESOLVE, EINTEGRITY, ...) and
# never name a path.
_NPM_ERROR_CODE = re.compile(r'^npm (?:error|ERR!) code ([A-Z][A-Z0-9_]{1,63})\s*$', re.M)
# How much of a failed install's stderr is logged: the head holds npm's error
# code, and the tail its debug-log path.
_STDERR_LOG_HEAD = 1500
_STDERR_LOG_TAIL = 500


def _npm_error_code(stderr: str) -> str | None:
    """The error code npm printed for a failed command, or None."""
    match = _NPM_ERROR_CODE.search(stderr)
    return match.group(1) if match else None


def _stderr_for_log(stderr: str) -> str:
    """A failed install's stderr for the app log: all of it when short,
    else its first and last characters."""
    if len(stderr) <= _STDERR_LOG_HEAD + _STDERR_LOG_TAIL:
        return stderr
    return f'{stderr[:_STDERR_LOG_HEAD]}\n[...]\n{stderr[-_STDERR_LOG_TAIL:]}'


def _run_install(argv: list[str], cwd: Path, log_tag: str, timeout: float) -> PreviewStartError | None:
    """Run one dependency install. Returns None on success, else the failure.

    Output is captured (the command exits, so the capture is bounded) and
    its head and tail are logged. The message names the exit code and,
    for npm, npm's error code. It never quotes the output: npm's last line
    is the path of its debug log, which names the user's home folder.
    """
    tool = Path(argv[0]).stem or 'install'
    label = f"{tool} {' '.join(argv[1:])}".strip()
    logger.info(f"[{log_tag}] {label} starting in {cwd}")
    try:
        result = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        logger.error(f"[{log_tag}] {label} timed out after {timeout}s in {cwd}")
        return PreviewStartError('InstallTimeout',
                                 f'{label} did not finish within {timeout:g} seconds.', _NETWORK_HINT)
    except (OSError, subprocess.SubprocessError) as e:
        # The exception text names local paths: it stays in the log.
        logger.error(f"[{log_tag}] {label} error in {cwd}: {e}")
        return PreviewStartError('InstallFailed', f'{label} could not run.', _NETWORK_HINT)
    if result.returncode != 0:
        stderr = result.stderr or ''
        logger.error(f"[{log_tag}] {label} failed (exit {result.returncode}) in {cwd}: "
                     f"{_stderr_for_log(stderr) if stderr else 'no stderr'}")
        # Yarn, pnpm and bun print no npm code line, so they get none.
        code = _npm_error_code(stderr) if tool == 'npm' else None
        detail = f' (npm error {code})' if code else ''
        return PreviewStartError('InstallFailed',
                                 f'{label} failed with exit code {result.returncode}{detail}.', _NETWORK_HINT)
    logger.info(f"[{log_tag}] {label} succeeded in {cwd}")
    return None


def _wait_for_preview(process, port: int, timeout: float,
                      hosts: tuple[str, ...] = _LOCALHOST_ADDRESSES) -> PreviewStartError | None:
    """Wait until this launch's child is alive AND serves ``port`` itself at ``hosts``.

    Returns None when ready. ``hosts`` are the loopback addresses the URL
    the caller advertises can reach (``localhost``: both, by default). A
    port that accepts is not enough: another program can start listening
    after the pre-spawn check, while the child is still starting (it then
    exits on the taken port). The answer counts only when its listener is in
    the child's process group and of the answering address's family
    (``_listener_owner``); another program's listener is ``PortInUse`` at
    once. Never reads the child's output, so a quiet or slow server cannot
    hold the caller (and its project lock) past ``timeout`` plus one lsof
    run (``_LSOF_TIMEOUT_S``).
    """
    deadline = time.monotonic() + timeout
    while True:
        code = process.poll()
        if code is not None:
            if _port_accepts(port) and _listener_owner(process, port, hosts) == 'other':
                return _port_in_use(port)  # it lost the port to another program
            return PreviewStartError(
                'PreviewExited', f'The preview server stopped (exit code {code}) before it was ready.',
                "The project's dependencies may be missing or need a newer Node.js. Retry the preview.")
        if _port_accepts(port):
            owner = _listener_owner(process, port, hosts)
            if owner == 'other':
                logger.warning(f"[START] Another program answers on port {port}; not advertising it")
                return _port_in_use(port)
            if owner in ('child', 'unchecked'):
                if process.poll() is None:
                    return None
                continue  # exited between the checks; report it above
        if time.monotonic() >= deadline:
            return PreviewStartError(
                'PreviewNotReady', f'The preview server did not accept connections within {timeout:g} seconds.',
                'Retry the preview.')
        time.sleep(0.25)


def _remove_vite_cache(dev_cwd: Path, log_tag: str, root: Path | None = None) -> None:
    """Delete Vite's dependency cache, but only a plain directory inside the project.

    ``node_modules`` (or ``.vite``) can be a link: an imported workspace, a
    pnpm layout, or one planted by the agent. Following it would delete a
    cache outside the project, so anything linked or resolving outside is
    skipped. ``root`` is the project root when the dev server runs in a
    subfolder (``dev_cwd``): a linked subfolder is skipped too. A stale
    cache only slows the next start; it never fails the edit.
    """
    vite_cache = dev_cwd / 'node_modules' / '.vite'
    try:
        if not os.path.lexists(vite_cache):
            return
        if not validate_unlinked_project_path(vite_cache, root or dev_cwd) or not vite_cache.is_dir():
            logger.warning(f"[{log_tag}] Skipping Vite cache cleanup: {vite_cache} is linked or not inside the project")
            return
        shutil.rmtree(vite_cache, ignore_errors=True)
    except OSError as exc:
        logger.warning(f"[{log_tag}] Skipping Vite cache cleanup: {exc}")


class _OwnershipLost(Exception):
    """The caller's ownership check failed before a restart step."""


def _require_owner(owns_project: Callable[[], bool] | None, log_tag: str, step: str) -> None:
    """Raise _OwnershipLost unless the caller still owns the folder."""
    if owns_project is None:
        return
    try:
        owned = owns_project()
    # Deliberately broad: a check that cannot run establishes nothing, so
    # it counts as lost (fail closed) rather than as a preview failure.
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[{log_tag}] Ownership check failed: {exc}")
        owned = False
    if not owned:
        logger.warning(f"[{log_tag}] The project folder is no longer the caller's; skipping {step} "
                       "and the rest of the dev server restart")
        raise _OwnershipLost(step)


def restart_dev_server_after_change(project: dict, project_path: Path, log_tag: str, *,
                                    owns_project: Callable[[], bool] | None = None,
                                    on_spawn: Callable[[Any], None] | None = None):
    """Restart a running dev server after project source changed.

    Generator yielding SSE lines. Kills the current dev process, clears Vite's
    dependency cache, re-runs ``npm install`` (source edits may add packages),
    relaunches ``npm run dev``, and waits for the port. No-op if the project
    has no running dev server or port.

    A failed install yields a ``warning`` and the launch is still tried. If
    the new server is not up by the deadline, or any step after
    ``restarting`` raises (the kill, the cache removal, the install, the
    spawn or the readiness wait), the server this restart is responsible for
    is stopped, the project's port is cleared, and ``preview_unavailable`` is
    yielded: the source is saved but there is no preview until the start
    endpoint is called again. Callers have already saved the change, so
    nothing here may raise past them.

    ``owns_project``, when given, is checked before each step that uses the
    folder (the cache removal, the install and the spawn). Once it fails,
    none of the remaining steps runs, the project's port is cleared, and the
    restart ends without an event: the caller, whose check it is, must check
    again and report it. ``on_spawn`` receives the new server as soon as it
    exists, so the caller can later stop exactly what this restart started.

    Used after chat edits, initial builds, and rewinds so all three behave the
    same way; only the build passes the two callbacks.
    """
    dev_process = project.get('dev_process')
    port = project.get('port')
    if not dev_process or not port:
        return

    yield sse_event({'status': 'restarting', 'message': 'Refreshing dev server...'})

    new_process = None
    old_stopped = False
    try:
        # An imported project restarts with its own run config (command,
        # folder, installs, port form), validated again as at the first
        # start; a project this app created restarts as a Vite project.
        imported = validate_project_config(project['config']) if project.get('config') else None
        npm_path = ''
        if imported is None:
            npm_path = find_npm_executable() or ''
            if not npm_path:
                yield sse_event({'status': 'warning', 'message': 'npm not found, skipping server restart'})
                return

        kill_process_tree(dev_process)
        old_stopped = True
        time.sleep(2)

        dev_cwd = (_contained_cwd(project_path, imported.get('dev_cwd', '.'), 'dev_cwd')
                   if imported is not None else project_path)
        _require_owner(owns_project, log_tag, 'the Vite cache removal')
        _remove_vite_cache(dev_cwd, log_tag, project_path)

        # An install failure is not final: the dependencies from the previous
        # install may still serve. Say so, then let the launch below decide.
        _require_owner(owns_project, log_tag, 'the install')
        installs: list[tuple[list[str], Path]]
        if imported is None:
            installs = [([npm_path, 'install'], project_path)]
        else:
            installs = []
            for i, item in enumerate(imported.get('install_commands', [])):
                install_parts = item['cmd'].split()
                install_cwd = _contained_cwd(project_path, item['cwd'], f'install_commands[{i}].cwd')
                if (_subcommand(install_parts) in _CLEAN_INSTALL_SUBCOMMANDS
                        and (install_cwd / 'node_modules').exists()):
                    # A clean install (npm ci) deletes node_modules before it
                    # installs: run after every edit it would take away the
                    # dependencies that still serve if it then fails.
                    continue
                installs.append((_resolve_launcher(install_parts), install_cwd))
        for install_argv, install_cwd in installs:
            install_failure = _run_install(install_argv, install_cwd, log_tag, INSTALL_TIMEOUT_S)
            if install_failure:
                yield sse_event({'status': 'warning',
                                 'message': f'{install_failure.message} Starting the preview with the dependencies already installed.'})
                break

        # The old server is gone, so a listener on its port now is someone
        # else's; --strictPort makes Vite exit if one appears during startup.
        failure = _port_taken(port)
        if failure is None:
            _require_owner(owns_project, log_tag, 'the dev server launch')
            launch_env: dict[str, str] | None = None
            if imported is None:
                launch_argv = [npm_path, 'run', 'dev', '--', '--port', str(port), '--strictPort',
                               '--host', '127.0.0.1']
                launch_cwd = project_path
            else:
                launch_argv, launch_cwd, launch_env = _config_dev_launch(imported, project_path, port)
            try:
                new_process = subprocess.Popen(
                    launch_argv,
                    cwd=str(launch_cwd),
                    env=launch_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    # Own process group/session so kill_process_tree can reach the whole
                    # npm -> node -> vite tree (matches the initial-start spawns).
                    **({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if IS_WINDOWS  # type: ignore[attr-defined]  # Windows-only attr
                       else {'start_new_session': True}),
                )
            except OSError as exc:
                # Only this step's errno is about the program; see _launch_failure.
                logger.error(f"[{log_tag}] Could not launch the dev server: {exc}", exc_info=True)
                raise _launch_failure(exc, str(launch_cwd)) from exc
            if on_spawn is not None:
                on_spawn(new_process)
            local_server.report_group_started(new_process)
            project['dev_process'] = new_process

            failure = _wait_for_preview(new_process, port, PREVIEW_READY_TIMEOUT_S)
    except _OwnershipLost:
        # Nothing was started in the folder; the old server (the caller's
        # own) is already stopped. No preview_unavailable: a retry would
        # start one in a folder that is no longer the caller's.
        project['dev_process'] = None
        project['port'] = None
        return
    # Deliberately broad: the caller has already cut the version, so an
    # unexpected error here is a preview failure, not a failed edit or build.
    # GeneratorExit (client gone) is a BaseException and still propagates.
    except PreviewStartError as exc:
        failure = exc  # the launch itself failed; already logged
    except Exception as exc:  # noqa: BLE001
        # The failure's message carries no exception text: log the exception.
        # A kill, cache or install step's ENOENT/EACCES/EPERM is not about the
        # program, so it gets the fixed text too.
        logger.error(f"[{log_tag}] Dev server restart raised: {exc}", exc_info=True)
        failure = _launch_failure()
    if failure:
        # The source is saved; only the preview is down. Drop the dead or
        # silent server so Retry (the start endpoint) launches a fresh one
        # instead of trusting this port. The old server is stopped again
        # only if its own kill never completed.
        logger.error(f"[{log_tag}] Dev server restart failed: {failure.message}")
        leftover = new_process if new_process is not None else (None if old_stopped else dev_process)
        if leftover is not None:
            try:
                kill_process_tree(leftover)
            # Deliberately broad: reporting the unavailable preview matters
            # more than a second failed kill.
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[{log_tag}] Could not stop the preview server: {exc}")
        project['dev_process'] = None
        project['port'] = None
        yield sse_event({'status': 'preview_unavailable', 'message': f'{failure.message} {failure.hint}'})


# macOS's siginfo_t is 104 bytes; this buffer is larger. Its fourth int is
# si_pid, which waitid leaves 0 while the child is still running.
_SIGINFO_INTS = 32
_SI_PID_INDEX = 3
_libc = None


def _libc_waitid():
    global _libc
    if _libc is None:
        import ctypes  # only where os.waitid is missing (CPython before 3.13 on macOS)
        libc = ctypes.CDLL(None, use_errno=True)
        libc.waitid.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
        libc.waitid.restype = ctypes.c_int
        _libc = (ctypes, libc)
    return _libc


def _peek_exit(pid: int) -> bool | None:
    """Whether child ``pid`` has exited, found out without reaping it.

    True: it exited and is not reaped yet. As a zombie it keeps its PID,
    and so its process group's ID, from passing to another process.
    False: it is running. None: it is not an unreaped child of this
    process (reaped already, or never ours), so its ID may be another
    process's by now. POSIX only.
    """
    waitid = getattr(os, 'waitid', None)
    if waitid is not None:
        try:
            return waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
        except ChildProcessError:
            return None
    if sys.platform != 'darwin':
        return None  # no way to look without reaping: prove nothing
    ctypes, libc = _libc_waitid()
    info = (ctypes.c_int * _SIGINFO_INTS)()
    while libc.waitid(os.P_PID, pid, info, os.WEXITED | os.WNOHANG | os.WNOWAIT) != 0:
        err = ctypes.get_errno()
        if err == errno.ECHILD:
            return None
        if err != errno.EINTR:
            raise OSError(err, os.strerror(err))
    return info[_SI_PID_INDEX] != 0


def _leader_state(proc) -> str:
    """``'running'``, ``'exited'`` (not yet reaped) or ``'gone'``, without reaping.

    ``'gone'``: Popen has reaped it (``returncode`` is set) or the kernel no
    longer has it as this process's child; either way its ID, and its
    group's, may belong to another process now. POSIX only.
    """
    if getattr(proc, 'returncode', None) is not None:
        return 'gone'
    exited = _peek_exit(proc.pid)
    if exited is None:
        return 'gone'
    return 'exited' if exited else 'running'


def _leader_running(proc) -> bool:
    """True while ``proc`` runs. On POSIX this never reaps it, so a leader
    that has exited can still have its group stopped (kill_process_tree)."""
    if sys.platform == 'win32':
        return proc.poll() is None  # the open process handle keeps its ID reserved
    return _leader_state(proc) == 'running'


# How long kill_process_tree waits for a wait() elsewhere to let go of the
# leader before it leaves the group alone (nothing here waits unbounded).
_REAP_LOCK_TIMEOUT_S = 5.0


def _stop_group_while_reserved(proc) -> None:
    """SIGTERM, then SIGKILL, the group ``proc`` leads, only while its ID is still its.

    The group ID is the leader's PID, reserved for as long as the leader is
    unreaped, even after it exits. Leader exit alone does not mean the group
    is empty (npm can exit while its Vite child runs), so an exited leader's
    group is still signalled, while that leader holds the ID. Popen's own
    reaping lock is held throughout, so no poll() or wait() elsewhere reaps
    it in between (they see "no result yet"). A leader already reaped is not
    signalled at all: its ID may be another process's, and whatever it left
    in its group can no longer be told apart from that process, so it is
    reported as possibly left running instead.
    """
    lock = getattr(proc, '_waitpid_lock', None)
    if lock is not None and not lock.acquire(timeout=_REAP_LOCK_TIMEOUT_S):
        logger.warning('kill_process_tree: pid %s is being waited for elsewhere; its group is not signalled',
                       proc.pid)
        return
    try:
        state = _leader_state(proc)
        if state == 'gone':
            logger.warning('kill_process_tree: pid %s was reaped before its group could be stopped, so the group is '
                           'not signalled (its ID may belong to another process); anything it left running in it '
                           'may still be running', proc.pid)
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            # No group with this ID: the process was not started as a
            # session leader. Signal it alone while it runs (unreaped, so
            # its PID is still its own).
            if state == 'running':
                proc.terminate()
                time.sleep(0.3)
                proc.kill()
            return
        except PermissionError:
            return  # macOS: only the exited, unreaped leader is left in the group
        time.sleep(0.5)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # the group exited after SIGTERM (macOS: all but the unreaped leader)
    finally:
        if lock is not None:
            lock.release()


def kill_process_tree(proc):
    """Kill a process and all its children on both Windows and Unix.

    This is critical for npm/node processes which spawn child processes.
    Simply calling terminate() only kills the parent, leaving orphaned children.
    On POSIX the group is signalled only while its leader is unreaped
    (``_stop_group_while_reserved``); the leader is reaped afterwards.
    """
    if proc is None:
        return

    try:
        pid = proc.pid
        if sys.platform == 'win32':
            # On Windows, use taskkill to kill the process tree
            try:
                taskkill = shutil.which('taskkill') or os.path.join(
                    os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'taskkill.exe')
                subprocess.run([taskkill, '/F', '/T', '/PID', str(pid)],
                               capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError as exc:
                    logger.debug('kill_process_tree: ignoring %s', exc, exc_info=True)
        else:
            # Processes started with start_new_session=True lead their own
            # process group, whose ID is their PID.
            try:
                _stop_group_while_reserved(proc)
            except OSError as exc:
                logger.debug('kill_process_tree: ignoring %s', exc, exc_info=True)

        # Wait for process to fully terminate
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired as exc:
            logger.debug('kill_process_tree: ignoring %s', exc, exc_info=True)
        # Reaped, so its ID may be reused: the desktop shell must drop it.
        local_server.report_group_stopped(proc)
    # Last-resort guard, deliberately broad: this runs from finally/cleanup
    # paths (build cancel, stop, delete) where a raise would mask the original
    # failure and leave the caller's state half torn down.
    except Exception as e:  # noqa: BLE001
        logging.getLogger('no_code_frontend_builder').warning(f"Error killing process tree: {e}")


def _infer_component_lib(project_path: Path) -> str:
    """Infer the component library from package.json dependencies."""
    for pkg_location in [
        project_path / 'package.json',
    ]:
        if pkg_location.exists():
            try:
                pkg = json.loads(pkg_location.read_text(encoding='utf-8'))
                deps = {**pkg.get('dependencies', {}), **pkg.get('devDependencies', {})}
                if '@mui/material' in deps:
                    return 'mui'
                if 'antd' in deps:
                    return 'antd'
                if '@chakra-ui/react' in deps:
                    return 'chakra'
                if '@cloudscape-design/components' in deps:
                    return 'cloudscape'
                if any('tailwind' in k.lower() for k in deps):
                    return 'shadcn'
            # ValueError covers JSONDecodeError/UnicodeDecodeError; TypeError and
            # AttributeError cover a package.json whose top level or dependency
            # maps are not objects.
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                logger.debug('_infer_component_lib: ignoring %s', exc, exc_info=True)
    return 'cloudscape'




def stop_project_dev_server(project_id, app_state):
    with app_state.project_lock(project_id):
        return _stop_project_dev_server_locked(project_id, app_state)


def stop_all_project_dev_servers(app_state):
    """Stop only registered projects, using their existing lifecycle cleanup."""
    failed = False
    for project_id in app_state.list_projects().copy():
        try:
            result = stop_project_dev_server(project_id, app_state)
            if isinstance(result, tuple) and result[1] >= 400:
                failed = True
        # Per-project aggregation must continue even if one cleanup fails.
        except Exception:  # noqa: BLE001
            failed = True
    if failed:
        raise InternalError('Some project dev servers could not be stopped')
    return {'status': 'stopped'}


def _stop_project_dev_server_locked(project_id, app_state):
    """Stop project servers with ``project_lock(project_id)`` already held."""
    project = app_state.get_project(project_id)
    if not project:
        return {'error': 'Project not found'}, 404

    # A version preview server belongs to the project too. Deferred on purpose:
    # version_preview_service imports snapshot_service, which imports this
    # module at call time, so a module-level import would close the cycle.
    from version_preview_service import _stop_version_preview_locked
    _stop_version_preview_locked(project_id, app_state)

    # Use kill_process_tree to properly kill npm + child node/vite processes
    for proc_key in ('dev_process', 'lambda_process'):
        proc = project.get(proc_key)
        if proc:
            kill_process_tree(proc)
            if proc.poll() is None:
                logger.warning('stop_project_dev_server: %s pid %s still alive after kill', proc_key, proc.pid)
            project[proc_key] = None
    project['port'] = None

    return {'status': 'stopped'}


def start_project_dev_server_v2(project_id, app_state):
    """Start the dev server for a project (supports imported projects with custom configs).

    Serialized per project: without the lock, two concurrent starts both pass
    the already-running check and spawn twice.
    """
    with app_state.project_lock(project_id):
        return _start_project_dev_server_v2_locked(project_id, app_state)


def _start_project_dev_server_v2_locked(project_id, app_state):
    # The project's authorized root: its own folder, or the folder a linked
    # import was adopted for. A stale or unrecorded link is never followed.
    actual_path = authorized_project_root(project_id, app_state.get_project(project_id),
                                          projects_dir=PROJECTS_DIR)
    if actual_path is None:
        raise NotFound('Project directory not found')

    # Touch the project directory to update mtime for recency tracking.
    try:
        os.utime(str(actual_path), None)
    except OSError:
        pass

    # Get or create project entry
    if not app_state.get_project(project_id):
        inferred_lib = _infer_component_lib(actual_path)
        app_state.set_project(project_id, {
            'id': project_id,
            'name': project_id,
            'safe_name': project_id,
            'path': str(PROJECTS_DIR / project_id),
            'status': 'built',
            'port': None,
            'dev_process': None,
            'component_lib': inferred_lib,
            'theme_mode': 'dark',
        })

    project = app_state.get_project(project_id)
    # Deferred on purpose: settings_service imports _infer_component_lib from
    # this module at call time (cycle), and test_start_lock monkeypatches
    # settings_service.effective_project_settings.
    from settings_service import effective_project_settings
    effective_project_settings(project)
    # An imported project's run config lives in the app's catalog; without
    # it a reopened CRA/Next import would be started as a Vite project.
    # start_with_config validates it again below.
    restore_run_config(project)
    config = project.get('config', {})

    # App-owned preview plugins (inspector, a11y, errors, source tags) are
    # refreshed from the template so fixes reach existing projects. They are
    # ignored by the change fingerprint, so this never looks like a user edit.
    # Deferred on purpose: tests monkeypatch preview_plugins.sync_preview_plugins.
    try:
        from preview_plugins import sync_preview_plugins
        sync_preview_plugins(actual_path)
    except OSError as e:
        logger.warning(f"[PLUGINS] Plugin refresh failed for {project_id}: {e}")

    # Every open project has a version behind it: v0 for imports, or an
    # "External changes" version when the source was edited outside the app.
    # Deferred on purpose: snapshot_service -> version_preview_service ->
    # process_manager cycle, and tests monkeypatch
    # snapshot_service.ensure_baseline_version.
    try:
        from snapshot_service import ensure_baseline_version
        ensure_baseline_version(actual_path)
    except OSError as e:
        logger.warning(f"[VERSION] Baseline check failed for {project_id}: {e}")

    # Already running: reuse the port only while this project's own child is
    # alive and still the one serving it. A listener on a port whose child
    # has exited, or that is not in the child's group, belongs to someone
    # else, so drop the stale entry and launch afresh. The check does not
    # reap the child: an exited leader's group (npm's Vite child can outlive
    # it) is stopped while that leader still holds the group's ID.
    if project.get('port'):
        proc = project.get('dev_process')
        if (proc is not None and _leader_running(proc) and _port_accepts(project['port'])
                and _listener_owner(proc, project['port']) in ('child', 'unchecked')):
            return {
                'port': project['port'],
                'url': f"http://localhost:{project['port']}",
                'type': config.get('type', 'frontend'),
            }
        if proc is not None:
            kill_process_tree(proc)
        project['dev_process'] = None
        project['port'] = None

    # If we have a config from Kiro analysis, use it
    if config:
        return start_with_config(project_id, actual_path, config, project, app_state)

    return start_frontend_project(project_id, actual_path, project, app_state)


def _resolve_launcher(cmd_parts: list[str]) -> list[str]:
    """Replace the allowlisted launcher name in ``cmd_parts[0]`` with a
    resolved executable so the stored config never chooses the program.

    npm is resolved via find_npm_executable (bundled locations first on
    Windows); the other launchers via PATH. Raises InternalError if the
    launcher is not installed rather than falling through to Popen on an
    arbitrary name.
    """
    launcher = cmd_parts[0]
    if launcher not in CONFIG_ALLOWED_LAUNCHERS:
        # validate_project_config already rejects this; the check here is the
        # last line before Popen.
        raise InternalError(f'Refusing to run unsupported launcher {launcher!r}')
    resolved = find_npm_executable() if launcher == 'npm' else shutil.which(launcher)
    if not resolved:
        raise InternalError(f'{launcher} not found. Please ensure Node.js is installed and in PATH.')
    return [resolved, *cmd_parts[1:]]


def _contained_cwd(project_path: Path, relative: str, field: str) -> Path:
    """Join ``relative`` onto the project root and require the result to stay
    inside it after resolving symlinks."""
    cwd = project_path / relative
    if not validate_path_within_directory(cwd, project_path):
        raise InternalError(f'{field} escapes the project directory')
    return cwd


def _find_free_port() -> int:
    """A port nothing is bound to right now (the OS picks it).

    Another program can still take it before the dev server binds: each
    launch checks it again just before spawning (``_port_taken``), Vite
    launches pass ``--strictPort`` so Vite exits instead of moving to the
    next port, and ``_wait_for_preview`` accepts only a listener in the
    launched server's own process group.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _spawn_dev_server(argv: list[str], **kwargs):
    """Popen a dev server; a launch that fails outright is a typed start error."""
    try:
        return subprocess.Popen(argv, **kwargs)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.error(f"[START] Could not launch {Path(argv[0]).name}: {exc}")
        raise _launch_failure(exc, kwargs.get('cwd')) from exc


# npm's clean install and its aliases (bun ci too): each deletes
# node_modules before installing.
_CLEAN_INSTALL_SUBCOMMANDS = frozenset({
    'ci', 'clean-install', 'ic', 'install-clean', 'isntall-clean',
    'cit', 'clean-install-test', 'install-ci-test', 'sit',
})


def _subcommand(cmd_parts: list[str]) -> str | None:
    """The launcher's subcommand in a validated command: the first token
    after the launcher that is not an allowlisted option or that option's
    ``true``/``false`` value (see ``_is_npm_script``). None for a bare
    launcher (``yarn``)."""
    previous = None
    for token in cmd_parts[1:]:
        if token.startswith('-') or (previous in CONFIG_ALLOWED_OPTION_TOKENS
                                     and token in ('true', 'false')):
            previous = token
            continue
        return token
    return None


def _is_npm_script(cmd_parts: list[str]) -> bool:
    """``npm start``, ``npm run <script>`` or ``npm run-script <script>``,
    with any launcher options before the subcommand.

    Every allowlisted launcher option is a Boolean flag, and npm reads a
    ``true`` or ``false`` directly after one as the flag's value: the
    subcommand of ``npm --legacy-peer-deps true run dev`` is ``run``.
    """
    if cmd_parts[0] != 'npm':
        return False
    previous = None
    for token in cmd_parts[1:]:
        if token.startswith('-') or (previous in CONFIG_ALLOWED_OPTION_TOKENS
                                     and token in ('true', 'false')):
            previous = token
            continue
        return token in ('start', 'run', 'run-script')
    return False


def _config_dev_launch(config: dict, project_path: Path, port: int) -> tuple[list[str], Path, dict[str, str]]:
    """argv, working folder and environment that start a validated imported
    project's dev server on ``port``.

    Shared by the first start and the restart after an edit, so an imported
    project is relaunched with its own command, folder and port form rather
    than as the app's own Vite projects are.
    """
    dev_command = config.get('dev_command', 'npm run dev')
    dev_cwd = _contained_cwd(project_path, config.get('dev_cwd', '.'), 'dev_cwd')
    port_arg = config.get('port_arg')

    cmd_parts = dev_command.split()
    env = os.environ.copy()
    script_args: list[str] = []  # for the project's script (vite, next, ...)

    if port_arg:
        if port_arg.startswith('env:'):
            # Port via environment variable (name constrained by the validator
            # to [A-Z][A-Z0-9_]*, so this cannot clobber PATH/LD_PRELOAD-style
            # lowercase/mixed names or inject arbitrary env).
            env_var = port_arg.split(':', 1)[1]
            env[env_var] = str(port)
            if config.get('type') == 'vite':
                # The vite CLI ignores PORT; a vite.config or a custom server
                # may read it. Pass both, so either form gets the port (a
                # vite --port given on the command line wins over the config).
                port_arg = 'cli:--port'
        if port_arg.startswith('cli:'):
            # Port via CLI argument
            arg = port_arg.split(':', 1)[1]
            script_args.extend([arg, str(port)])

            # Bind the preview to loopback; a bare --host would expose it on
            # every interface. --strictPort: on a taken port Vite exits rather
            # than moving to the next one while another program answers on
            # the port this function advertises.
            if config.get('type') == 'vite':
                script_args.extend(['--strictPort', '--host', '127.0.0.1'])

    if config.get('type') == 'nextjs':
        # Without -H, next dev listens like Node's listen(port): one
        # dual-stack socket on '::', on every interface. lsof shows it as an
        # IPv6 wildcard, which proves ::1 only (_serves_address), so its
        # 127.0.0.1 answer could never be shown to be the preview's.
        script_args.extend(['-H', '127.0.0.1'])
    elif config.get('type') == 'cra':
        # react-scripts start listens on HOST, and on every interface
        # (0.0.0.0) without it; it takes no host flag.
        env['HOST'] = '127.0.0.1'

    if script_args:
        # npm reads options such as -p and -H as its own (npm start -H
        # prints npm's usage); only arguments after one '--' reach the
        # script, and a second '--' would reach it as an argument.
        if _is_npm_script(cmd_parts) and '--' not in cmd_parts:
            cmd_parts.append('--')
        cmd_parts.extend(script_args)

    return _resolve_launcher(cmd_parts), dev_cwd, env


def start_with_config(project_id, project_path, config, project, app_state):
    """Start a project using Kiro-provided config"""
    # Re-validate at the sink. The config was validated when stored, but it
    # is also the only input to argv/cwd/env below, so a stale registry entry
    # written by an older build must not get a free pass.
    try:
        config = validate_project_config(config)
    except ProjectConfigError as e:
        raise InternalError(f'Stored project config is invalid: {e}') from e

    # Clean up any existing process before starting new one
    if project.get('dev_process'):
        kill_process_tree(project['dev_process'])
        project['dev_process'] = None

    port = _find_free_port()

    # Install dependencies if needed
    for i, install in enumerate(config.get('install_commands', [])):
        cwd = _contained_cwd(project_path, install['cwd'], f'install_commands[{i}].cwd')
        node_modules = cwd / 'node_modules'

        if not node_modules.exists():
            failure = _run_install(_resolve_launcher(install['cmd'].split()), cwd, 'START',
                                   INSTALL_TIMEOUT_S)
            if failure:
                raise failure

    argv, dev_cwd, env = _config_dev_launch(config, project_path, port)
    logger.info(f"[START] {project_id}: type {config.get('type', 'unknown')}, "
                f"port_arg {config.get('port_arg') or 'none'}, port {port}")

    # Start the process
    taken = _port_taken(port)
    if taken:
        raise taken
    # An imported project's dev server is not one this app wrote, so when it
    # fails to start, its own output is the best account of why. A thread
    # drains the pipe (see _OutputTail); the tail goes to the app log only.
    process = _spawn_dev_server(
        argv,
        cwd=str(dev_cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        env=env
    )
    stream = getattr(process, 'stdout', None)
    tail = _OutputTail(stream) if stream is not None else None
    local_server.report_group_started(process)

    failure = _wait_for_preview(process, port, PREVIEW_READY_TIMEOUT_S)
    if failure:
        logger.error(f"[START] {project_id}: {failure.message}")
        _log_not_ready(project_id, process, port, failure)
        kill_process_tree(process)
        _log_output_tail(project_id, tail)
        raise failure

    project['port'] = port
    project['dev_process'] = process

    return {
        'port': port,
        'url': f'http://localhost:{port}',
        'type': config.get('type', 'unknown')
    }


def start_frontend_project(project_id, project_path, project, app_state):
    """Start a standard frontend-only project"""
    # Clean up any existing process before starting new one
    if project.get('dev_process'):
        kill_process_tree(project['dev_process'])
        project['dev_process'] = None

    node_modules = project_path / 'node_modules'
    vite_bin = node_modules / '.bin' / 'vite'

    npm_path = find_npm_executable()
    if not npm_path:
        raise InternalError('npm not found')

    if not node_modules.exists() or not vite_bin.exists():
        failure = _run_install([npm_path, 'install'], project_path, 'START', START_INSTALL_TIMEOUT_S)
        if failure:
            raise failure

    port = _find_free_port()

    taken = _port_taken(port)
    if taken:
        raise taken
    # Output is discarded: a pipe that nobody drains would block on read
    # (holding the project lock) or, once full, stall the server itself.
    # (start_with_config drains its pipe on a thread; see _OutputTail.)
    process = _spawn_dev_server(
        [npm_path, 'run', 'dev', '--', '--port', str(port), '--strictPort', '--host', '127.0.0.1'],
        cwd=str(project_path),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True
    )
    local_server.report_group_started(process)

    failure = _wait_for_preview(process, port, PREVIEW_READY_TIMEOUT_S)
    if failure:
        logger.error(f"[DEV-SERVER] {project_id}: {failure.message}")
        kill_process_tree(process)
        raise failure

    project['port'] = port
    project['dev_process'] = process

    return {'port': port, 'url': f'http://localhost:{port}', 'type': 'vite'}


def start_project_dev_server_legacy(project_id, app_state):
    """Legacy start endpoint - redirects to new v2"""
    return start_project_dev_server_v2(project_id, app_state)
