# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Process lifecycle management: start/stop dev servers, kill process trees."""

import os
import sys
import signal
import socket
import time
import shutil
import subprocess
import logging
import json
from pathlib import Path

from config import PROJECTS_DIR, logger
from errors import InternalError, NotFound
from platform_utils import find_npm_executable, IS_WINDOWS
from sse import sse_event
from validation import (
    CONFIG_ALLOWED_LAUNCHERS, ProjectConfigError,
    validate_path_within_directory, validate_project_config,
)


def restart_dev_server_after_change(project: dict, project_path: Path, log_tag: str):
    """Restart a running dev server after project source changed.

    Generator yielding SSE lines. Kills the current dev process, clears Vite's
    dependency cache, re-runs ``npm install`` (source edits may add packages),
    relaunches ``npm run dev``, and waits for the port. No-op if the project
    has no running dev server or port.

    Used after chat edits, initial builds, and rewinds so all three behave the
    same way.
    """
    dev_process = project.get('dev_process')
    port = project.get('port')
    if not dev_process or not port:
        return

    yield sse_event({'status': 'restarting', 'message': 'Refreshing dev server...'})

    npm_path = find_npm_executable()
    if not npm_path:
        yield sse_event({'status': 'warning', 'message': 'npm not found, skipping server restart'})
        return

    kill_process_tree(dev_process)
    time.sleep(2)

    vite_cache = project_path / 'node_modules' / '.vite'
    if vite_cache.exists():
        shutil.rmtree(vite_cache, ignore_errors=True)

    install_cwd = str(project_path)
    logger.info(f"[{log_tag}] npm install starting in {install_cwd}")
    try:
        npm_result = subprocess.run(
            [npm_path, 'install'],
            cwd=install_cwd,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=180,
        )
        if npm_result.returncode == 0:
            logger.info(f"[{log_tag}] npm install succeeded in {install_cwd}")
        else:
            stderr = npm_result.stderr[:500] if npm_result.stderr else 'no stderr'
            logger.error(f"[{log_tag}] npm install failed (exit {npm_result.returncode}) in {install_cwd}: {stderr}")
    except subprocess.TimeoutExpired:
        logger.error(f"[{log_tag}] npm install timed out after 180s in {install_cwd}")
    except (OSError, subprocess.SubprocessError) as e:
        logger.error(f"[{log_tag}] npm install error in {install_cwd}: {e}")

    new_process = subprocess.Popen(
        [npm_path, 'run', 'dev', '--', '--port', str(port), '--host', '127.0.0.1'],
        cwd=str(project_path),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # Own process group/session so kill_process_tree can reach the whole
        # npm -> node -> vite tree (matches the initial-start spawns).
        **({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if IS_WINDOWS  # type: ignore[attr-defined]  # Windows-only attr
           else {'start_new_session': True}),
    )
    project['dev_process'] = new_process

    server_ready = False
    for _ in range(60):
        time.sleep(0.5)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(('localhost', port)) == 0:
                    server_ready = True
                    break
        except OSError:
            pass

    if not server_ready:
        yield sse_event({'status': 'warning', 'message': 'Dev server may still be starting...'})


def kill_process_tree(proc):
    """Kill a process and all its children on both Windows and Unix.

    This is critical for npm/node processes which spawn child processes.
    Simply calling terminate() only kills the parent, leaving orphaned children.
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
            # On Unix, kill the process group
            # Processes started with start_new_session=True have their own process group
            try:
                # First try SIGTERM for graceful shutdown
                os.killpg(pid, signal.SIGTERM)
                time.sleep(0.5)
                # Then SIGKILL to ensure it's dead
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass  # group exited after SIGTERM
            except ProcessLookupError:
                # No process group with this id (e.g. the process was not
                # started as a session leader). If the process itself is
                # still alive, kill it directly instead of assuming death.
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        time.sleep(0.3)
                        proc.kill()
                    except OSError as exc:
                        logger.debug('kill_process_tree: ignoring %s', exc, exc_info=True)
            except OSError:
                # Process group doesn't exist, try killing just the process
                try:
                    proc.terminate()
                    time.sleep(0.3)
                    proc.kill()
                except OSError as exc:
                    logger.debug('kill_process_tree: ignoring %s', exc, exc_info=True)

        # Wait for process to fully terminate
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired as exc:
            logger.debug('kill_process_tree: ignoring %s', exc, exc_info=True)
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
    project_path = PROJECTS_DIR / project_id

    # Handle symlinks - resolve to actual path
    if project_path.is_symlink():
        actual_path = project_path.resolve()
    else:
        actual_path = project_path

    if not actual_path.exists():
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
            'path': str(actual_path),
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

    # Check if already running
    if project.get('port'):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(('localhost', project['port'])) == 0:
                    return {
                        'port': project['port'],
                        'url': f"http://localhost:{project['port']}",
                        'type': config.get('type', 'frontend'),
                    }
        except OSError as exc:
            logger.debug('start_project_dev_server_v2: ignoring %s', exc, exc_info=True)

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


def start_with_config(project_id, project_path, config, project, app_state):
    """Start a project using Kiro-provided config"""
    def find_free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(('', 0))
            return s.getsockname()[1]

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

    port = find_free_port()

    # Install dependencies if needed
    for i, install in enumerate(config.get('install_commands', [])):
        cwd = _contained_cwd(project_path, install['cwd'], f'install_commands[{i}].cwd')
        node_modules = cwd / 'node_modules'

        if not node_modules.exists():
            subprocess.run(_resolve_launcher(install['cmd'].split()),
                           cwd=str(cwd), capture_output=True, timeout=180)

    # Build the dev command with port
    dev_command = config.get('dev_command', 'npm run dev')
    dev_cwd = _contained_cwd(project_path, config.get('dev_cwd', '.'), 'dev_cwd')
    port_arg = config.get('port_arg')

    cmd_parts = dev_command.split()
    env = os.environ.copy()

    if port_arg:
        if port_arg.startswith('env:'):
            # Port via environment variable (name constrained by the validator
            # to [A-Z][A-Z0-9_]*, so this cannot clobber PATH/LD_PRELOAD-style
            # lowercase/mixed names or inject arbitrary env).
            env_var = port_arg.split(':', 1)[1]
            env[env_var] = str(port)
        elif port_arg.startswith('cli:'):
            # Port via CLI argument
            arg = port_arg.split(':', 1)[1]
            # For npm run scripts, need -- before args
            if cmd_parts[0] == 'npm' and 'run' in cmd_parts:
                cmd_parts.extend(['--', arg, str(port)])
            else:
                cmd_parts.extend([arg, str(port)])

            # Bind the preview to loopback; a bare --host would expose it on
            # every interface.
            if config.get('type') == 'vite':
                cmd_parts.extend(['--host', '127.0.0.1'])

    # Start the process
    process = subprocess.Popen(
        _resolve_launcher(cmd_parts),
        cwd=str(dev_cwd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=env
    )

    # Wait for server to be ready
    for _ in range(20):
        time.sleep(0.5)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(('localhost', port)) == 0:
                    break
        except OSError as exc:
            logger.debug('find_free_port: ignoring %s', exc, exc_info=True)

    project['port'] = port
    project['dev_process'] = process

    return {
        'port': port,
        'url': f'http://localhost:{port}',
        'type': config.get('type', 'unknown')
    }


def start_frontend_project(project_id, project_path, project, app_state):
    """Start a standard frontend-only project"""
    def find_free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(('', 0))
            return s.getsockname()[1]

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
        subprocess.run([npm_path, 'install'], cwd=str(project_path), capture_output=True, timeout=120)

    port = find_free_port()

    process = subprocess.Popen(
        [npm_path, 'run', 'dev', '--', '--port', str(port), '--host', '127.0.0.1'],
        cwd=str(project_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True
    )

    for _ in range(20):
        time.sleep(0.5)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(('localhost', port)) == 0:
                    break
        except OSError as exc:
            logger.debug('find_free_port: ignoring %s', exc, exc_info=True)

    # Log any stderr output if the server didn't start
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('localhost', port)) != 0:
                stderr_output = process.stderr.read(4096).decode('utf-8', errors='replace') if process.stderr else ''
                stdout_output = process.stdout.read(4096).decode('utf-8', errors='replace') if process.stdout else ''
                logger.error(f"[DEV-SERVER] Failed to start on port {port}. stderr: {stderr_output}")
                logger.error(f"[DEV-SERVER] stdout: {stdout_output}")
                logger.error(f"[DEV-SERVER] Process poll: {process.poll()}")
    except (OSError, ValueError) as exc:
        logger.debug('find_free_port: ignoring %s', exc, exc_info=True)

    project['port'] = port
    project['dev_process'] = process

    return {'port': port, 'url': f'http://localhost:{port}', 'type': 'vite'}


def start_project_dev_server_legacy(project_id, app_state):
    """Legacy start endpoint - redirects to new v2"""
    return start_project_dev_server_v2(project_id, app_state)
