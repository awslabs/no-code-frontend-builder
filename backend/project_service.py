# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Project CRUD: listing, retrieval, deletion, import, and analysis."""

import os
import json
import stat
import time
import shutil
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from config import PROJECTS_DIR, logger
from validation import (
    ProjectConfigError, validate_project_name, sanitize_project_name,
    validate_path_within_directory, validate_project_config,
)
from process_manager import _stop_project_dev_server_locked
from settings_service import effective_project_settings, load_project_metadata, update_project_metadata
from snapshot_service import project_version_lock
from sse import sse_event
from errors import Conflict, InternalError, InvalidRequest, NotFound
from kiro_integration import load_prompt, run_kiro_for_json


def list_projects(app_state):
    """List all projects from disk, sorted by most recently modified first"""
    project_list = []
    if PROJECTS_DIR.exists():
        for project_path in PROJECTS_DIR.iterdir():
            project_id = project_path.name
            if project_id.startswith('.') or project_id.startswith('_template-'):
                continue
            with app_state.project_lock(project_id):
                # Recheck under the lifecycle lock: deletion/rename may have
                # removed this directory since iterdir yielded it.
                if not project_path.is_dir():
                    continue
                if not app_state.get_project(project_id):
                    app_state.set_project(project_id, {
                        'id': project_id,
                        'name': project_id,
                        'safe_name': project_id,
                        'path': str(project_path),
                        'status': 'built',
                        'port': None
                    })
                project = app_state.get_project(project_id)
                effective_project_settings(project)
                project_data = {k: v for k, v in project.items()
                               if k not in ('dev_process', 'lambda_process', '_version_preview')}
                try:
                    project_data['mtime'] = project_path.stat().st_mtime
                except OSError:
                    project_data['mtime'] = 0
                project_list.append(project_data)
    project_list.sort(key=lambda p: p.get('mtime', 0), reverse=True)
    return project_list


def get_project(project_id, app_state):
    """Get a single project by ID"""
    with app_state.project_lock(project_id):
        project = app_state.get_project(project_id)
        if not project:
            return None  # caller handles 404
        effective_project_settings(project)
        project_data = {k: v for k, v in project.items()
                       if k not in ('dev_process', 'lambda_process', '_version_preview')}
        return project_data


def _require_deletable_id(project_id: str) -> None:
    """Refuse an id that would place PROJECTS_DIR / id anywhere but directly
    under PROJECTS_DIR.

    Defence in depth behind the route-level id check: pathlib discards the
    base when the right-hand side is absolute, so an unvalidated id such as
    '/home/user/Documents' would otherwise be chmod-walked and rmtree'd. The
    check is lexical (no resolve()) so that legitimate linked imports —
    symlinks that resolve outside PROJECTS_DIR — are still handled by the
    symlink branch. Dot components need their own test: PROJECTS_DIR / '..'
    is lexically a child of PROJECTS_DIR yet names its parent.
    """
    candidate = PROJECTS_DIR / project_id
    id_parts = Path(project_id).parts
    if (
        not project_id
        or Path(project_id).is_absolute()
        or len(id_parts) != 1
        or id_parts[0] in ('.', '..')
        or candidate.parent != PROJECTS_DIR
        or candidate == PROJECTS_DIR
    ):
        logger.warning(f"[DELETE] refused id outside projects dir: {project_id!r}")
        raise InvalidRequest('Invalid project id')


def delete_project(project_id, app_state):
    """Delete a project"""
    _require_deletable_id(project_id)
    # Resolve unknown ids before taking either lock: project_lock and
    # project_version_lock both allocate and retain a lock per key, so a
    # bulk-delete of junk ids used to leak two lock objects and pay the
    # dev-server settle sleep per id.
    if app_state.get_project(project_id) is None and not (PROJECTS_DIR / project_id).exists():
        raise NotFound('Project not found')
    with app_state.project_lock(project_id):
        with project_version_lock(PROJECTS_DIR / project_id):
            return _delete_project_locked(project_id, app_state)


def _delete_project_locked(project_id, app_state):
    """Delete after serializing all server lifecycle work for this ID."""
    _require_deletable_id(project_id)

    def handle_remove_error(func, file_path, exc_info):
        try:
            path = Path(file_path)
            os.chmod(file_path, stat.S_IRWXU)
            if path.parent.exists():
                os.chmod(str(path.parent), stat.S_IRWXU)
            func(file_path)
        except OSError as exc:
            logger.debug('handle_remove_error: ignoring %s', exc, exc_info=True)

    def fix_permissions(target_path):
        for root, _dirs, files in os.walk(str(target_path), topdown=True):
            try:
                os.chmod(root, stat.S_IRWXU)
            except OSError as exc:
                logger.debug('fix_permissions: ignoring %s', exc, exc_info=True)
            for f in files:
                try:
                    os.chmod(os.path.join(root, f), stat.S_IRWXU)
                except OSError as exc:
                    logger.debug('fix_permissions: ignoring %s', exc, exc_info=True)

    project = app_state.get_project(project_id)
    had_running_server = bool(project and (project.get('port') or project.get('dev_process')))
    _stop_project_dev_server_locked(project_id, app_state)

    if had_running_server:
        # Let the killed Vite/node tree release its file handles before the
        # rmtree below; nothing to wait for when no server was running.
        time.sleep(0.5)

    app_state.remove_project(project_id)

    project_path = PROJECTS_DIR / project_id
    if project_path.is_symlink():
        # Linked import: remove only the link. Never chmod, walk, or delete
        # the user's external source tree it points at.
        try:
            project_path.unlink()
        except OSError as e:
            logger.warning(f"[DELETE] {project_id}: could not remove link: {e}")
            return {'status': 'partial', 'warning': 'Could not remove the project link'}, 207
        logger.info(f"[DELETE] {project_id}: removed link to external project (external files untouched)")
        return {'status': 'deleted'}
    if project_path.exists():
        try:
            os.chmod(str(project_path), stat.S_IRWXU)
        except OSError as exc:
            logger.debug('fix_permissions: ignoring %s', exc, exc_info=True)
        fix_permissions(project_path)

        remaining_before = list(project_path.rglob('*'))
        logger.info(f"[DELETE] {project_id}: found {len(remaining_before)} items in folder")

        for attempt in range(3):
            try:
                try:
                    shutil.rmtree(project_path, onexc=handle_remove_error)
                except TypeError:
                    shutil.rmtree(project_path, onerror=handle_remove_error)
                if not project_path.exists():
                    logger.info(f"[DELETE] {project_id}: rmtree succeeded on attempt {attempt + 1}")
                    break
            except OSError as e:
                logger.warning(f"[DELETE] {project_id}: rmtree attempt {attempt + 1} failed: {e}")
            if project_path.exists() and attempt < 2:
                remaining = list(project_path.rglob('*'))
                logger.info(f"[DELETE] {project_id}: {len(remaining)} items remaining after attempt {attempt + 1}")
                time.sleep(1.0)

        if project_path.exists():
            shutil.rmtree(project_path, ignore_errors=True)

        if project_path.exists() and project_path.is_dir():
            remaining = list(project_path.iterdir())
            logger.info(f"[DELETE] {project_id}: folder still exists with {len(remaining)} children, trying os.rmdir")
            if remaining:
                logger.warning(f"[DELETE] {project_id}: remaining files: {[str(f.name) for f in remaining[:10]]}")
            for retry in range(3):
                try:
                    os.rmdir(project_path)
                    logger.info(f"[DELETE] {project_id}: os.rmdir succeeded on retry {retry + 1}")
                    break
                except OSError as e:
                    logger.warning(f"[DELETE] {project_id}: os.rmdir retry {retry + 1} failed: {e}")
                    time.sleep(0.3)

        if project_path.exists():
            logger.error(f"[DELETE] {project_id}: FAILED - folder still exists after all attempts")
            return {'status': 'partial', 'warning': 'Some files could not be deleted'}, 207

    logger.info(f"[DELETE] {project_id}: fully deleted")
    return {'status': 'deleted'}


def rename_project(project_id, new_name, app_state):
    """Rename a project. The folder is renamed to the sanitized name, which becomes the new ID."""
    new_name = (new_name or '').strip()
    is_valid, error_msg = validate_project_name(new_name)
    if not is_valid:
        raise InvalidRequest(error_msg)

    new_id = sanitize_project_name(new_name)
    # Hold both stable ID locks before checking or moving either path.
    # Sorting prevents opposite-direction renames from deadlocking.
    with ExitStack() as locks:
        for lock_id in sorted({project_id, new_id}):
            locks.enter_context(app_state.project_lock(lock_id))
        for path in sorted({(PROJECTS_DIR / project_id).resolve(),
                            (PROJECTS_DIR / new_id).resolve()}):
            locks.enter_context(project_version_lock(path))
        return _rename_project_locked(project_id, new_id, app_state, new_name)


def _record_project_name(project_path: Path, name: str) -> None:
    """Keep ``metadata.project_name`` in project.json in step with a rename or
    duplicate. Projects without build metadata are left alone (metadata is
    not backfilled). Best effort: the folder operation has already happened,
    so a failed write is logged rather than raised."""
    try:
        metadata = load_project_metadata(project_path)
        if metadata and metadata.get('project_name') != name:
            update_project_metadata(project_path, {'project_name': name})
    except OSError as e:
        logger.warning(f"[PROJECT] Could not record project_name for {project_path.name}: {e}")


def _rename_project_locked(project_id, new_id, app_state, new_name=None):
    """Rename while holding both source and destination lifecycle locks."""
    project_path = PROJECTS_DIR / project_id
    if not project_path.exists():
        return None  # caller handles 404

    if new_id == project_id:
        # Same folder (e.g. only the capitalisation changed): still record the
        # name as typed.
        if new_name:
            _record_project_name(project_path, new_name)
        return {'status': 'ok', 'project_id': project_id, 'renamed': False}

    target = PROJECTS_DIR / new_id
    if target.exists():
        raise Conflict(f'A project named "{new_id}" already exists')

    if not validate_path_within_directory(target, PROJECTS_DIR):
        raise InvalidRequest('Invalid project name')

    project = app_state.get_project(project_id)
    linked_import = project_path.is_symlink()
    if project:
        # The folder path changes, so any running dev server must be stopped
        _stop_project_dev_server_locked(project_id, app_state)
        time.sleep(0.3)

    try:
        project_path.rename(target)
    except OSError as e:
        logger.error(f"[RENAME] {project_id} -> {new_id} failed: {e}")
        raise InternalError(f'Failed to rename project: {e}') from e
    _record_project_name(target, new_name or new_id)

    app_state.remove_project(project_id)
    new_project = dict(project) if project else {}
    new_project.update({
        'id': new_id,
        'name': new_id,
        'safe_name': new_id,
        'port': None,
        'dev_process': None,
        'lambda_process': None,
    })
    # Symlinked imports keep pointing at their external source; everything else lives at the new path
    if linked_import:
        new_project['path'] = str(target.resolve())
        new_project['is_symlink'] = True
    else:
        new_project['path'] = str(target)
    new_project.setdefault('status', 'built')
    app_state.set_project(new_id, new_project)

    logger.info(f"[RENAME] {project_id} -> {new_id}")
    return {'status': 'ok', 'project_id': new_id, 'renamed': True}


def duplicate_project(project_id, app_state, new_name=None):
    """Duplicate a project into a new folder (dependencies are reinstalled on first start)."""
    source = PROJECTS_DIR / project_id
    if not source.exists():
        return None  # caller handles 404

    if new_name:
        is_valid, error_msg = validate_project_name(new_name)
        if not is_valid:
            raise InvalidRequest(error_msg)
        base_name = sanitize_project_name(new_name)
    else:
        base_name = f"{project_id}-copy"

    target = PROJECTS_DIR / base_name
    counter = 1
    while target.exists():
        target = PROJECTS_DIR / f"{base_name}-{counter}"
        counter += 1

    if not validate_path_within_directory(target, PROJECTS_DIR):
        raise InvalidRequest('Invalid project name')

    # Symlinked imports are dereferenced here on purpose: duplicating a linked
    # project produces a standalone copy inside PROJECTS_DIR (same semantics as
    # importing in copy mode). The ignore patterns keep the bulk (node_modules,
    # .git, venvs) out; dangling symlinks inside the tree are skipped rather
    # than failing the whole copy.
    try:
        shutil.copytree(
            source, target,
            ignore=shutil.ignore_patterns('node_modules', '.git', '__pycache__', '.venv', 'venv', '.app_id'),
            ignore_dangling_symlinks=True
        )
    except Exception as e:
        logger.error(f"[DUPLICATE] {project_id} failed: {e}")
        shutil.rmtree(target, ignore_errors=True)
        raise InternalError(f'Failed to duplicate project: {e}') from e

    new_id = target.name
    # The copy carries the source's project.json; give it its own name: the
    # one typed, unless a numeric suffix had to be added to the folder.
    _record_project_name(target, new_name.strip() if new_name and new_id == base_name else new_id)
    app_state.set_project(new_id, {
        'id': new_id,
        'name': new_id,
        'safe_name': new_id,
        'path': str(target),
        'status': 'built',
        'port': None
    })

    logger.info(f"[DUPLICATE] {project_id} -> {new_id}")
    return {'status': 'ok', 'project_id': new_id}


def bulk_delete_projects(project_ids, app_state):
    """Delete multiple projects at once"""
    if not project_ids:
        raise InvalidRequest('No project IDs provided')

    deleted = []
    errors = []

    for project_id in project_ids:
        try:
            result = delete_project(project_id, app_state)
            payload = result[0] if isinstance(result, tuple) else result
            if payload.get('status') == 'deleted':
                deleted.append(project_id)
            else:
                errors.append({'id': project_id, 'error': payload.get('warning') or payload.get('error', 'Delete failed')})
        # Per-item boundary, deliberately broad: one project failing to delete
        # must not abort the rest, and every failure is reported back to the
        # client in `errors` rather than dropped.
        except Exception as e:  # noqa: BLE001
            errors.append({'id': project_id, 'error': str(e)})

    return {
        'status': 'ok',
        'deleted': deleted,
        'errors': errors
    }


def import_project(request_data, app_state):
    """Import an external project into No-Code Frontend Builder."""
    source_path = request_data.get('path', '').strip()
    project_name = request_data.get('name', '').strip()
    copy_mode = request_data.get('copy', False)

    # The run config is executed verbatim on start (dev_command, install
    # commands, cwd). Validate it here, where it is stored, so a hostile
    # import body cannot pick the program that later runs.
    try:
        config = validate_project_config(request_data.get('config', {}))
    except ProjectConfigError as e:
        raise InvalidRequest(str(e)) from e

    if not source_path:
        raise InvalidRequest('Source path is required')

    source = Path(source_path).expanduser().resolve()

    if not source.exists():
        raise NotFound('Source path does not exist')

    base_name = project_name or source.name

    if project_name:
        is_valid, error_msg = validate_project_name(project_name)
        if not is_valid:
            raise InvalidRequest(error_msg)

    safe_name = sanitize_project_name(base_name)

    target = PROJECTS_DIR / safe_name
    counter = 1
    while target.exists():
        target = PROJECTS_DIR / f"{safe_name}-{counter}"
        counter += 1

    if not validate_path_within_directory(target, PROJECTS_DIR):
        raise InvalidRequest('Invalid project path')

    final_name = target.name

    try:
        if copy_mode:
            shutil.copytree(source, target,
                            ignore=shutil.ignore_patterns(
                                'node_modules', '.git', '__pycache__',
                                '.venv', 'venv', '.app_id'
                            ),
                            ignore_dangling_symlinks=True)
            # A copied project carries its source's project.json; give the
            # copy its own name, as duplicate does. A linked import is the
            # source folder itself, so it is left as it is.
            _record_project_name(target, project_name if project_name and final_name == safe_name else final_name)
        else:
            target.symlink_to(source)

        app_state.set_project(final_name, {
            'id': final_name,
            'name': project_name or source.name,
            'safe_name': final_name,
            'path': str(target.resolve()) if copy_mode else str(source),
            'source_path': str(source),
            'status': 'imported',
            'port': None,
            'dev_process': None,
            'config': config,
            'imported': True,
            'is_symlink': not copy_mode
        })

        return {
            'status': 'ok',
            'project_id': final_name,
            'path': str(target),
            'config': config
        }

    except Exception as e:
        raise InternalError(str(e)) from e


def analyze_project(request_data, app_state):
    """Analyze an external project using Kiro to determine how to run it — returns a generator."""

    source_path = request_data.get('path', '').strip()

    if not source_path:
        raise InvalidRequest('Path is required')

    project_path = Path(source_path).expanduser().resolve()

    if not project_path.exists():
        raise NotFound('Path does not exist')

    if not project_path.is_dir():
        raise InvalidRequest('Path is not a directory')

    has_package_json = (project_path / 'package.json').exists()
    has_requirements = (project_path / 'requirements.txt').exists()
    has_pyproject = (project_path / 'pyproject.toml').exists()
    has_index_html = (project_path / 'index.html').exists()

    if not any([has_package_json, has_requirements, has_pyproject, has_index_html]):
        raise InvalidRequest('Not a recognized project (no package.json, requirements.txt, or index.html)')

    def generate():
        yield sse_event({'status': 'analyzing', 'message': 'Kiro is analyzing the project...'})

        try:
            analysis_prompt = load_prompt('analyze_project')
            # Analysis only reads the directory and returns JSON. The directory is
            # an arbitrary, possibly untrusted repo whose README/config is read by
            # the agent, so it must never get write or shell tools.
            config = run_kiro_for_json(analysis_prompt, str(project_path), app_state,
                                       timeout=90, read_only=True)

            if not config:
                config = fallback_project_detection(project_path)

            if not config:
                yield sse_event({'error': 'Could not analyze project'})
                return

            if config.get('has_backend') or config.get('type') in {'monorepo', 'express', 'flask', 'fastapi', 'django'}:
                yield sse_event({'error': 'Only frontend projects can be imported'})
                return

            # The analysis output is LLM-authored from the contents of a
            # third-party directory, so prompt injection in that directory can
            # shape it. Validate before it is returned (and later re-submitted
            # to import); on failure fall back to deterministic detection.
            try:
                config = validate_project_config(config)
            except ProjectConfigError as e:
                logger.warning(f"[ANALYZE] Rejected agent-authored config for {project_path}: {e}")
                fallback = fallback_project_detection(project_path)
                try:
                    config = validate_project_config(fallback)
                except ProjectConfigError:
                    yield sse_event({'error': 'Could not analyze project'})
                    return

            config['source_path'] = str(project_path)
            config['name'] = project_path.name

            yield sse_event({'status': 'complete', 'config': config})

        # SSE error boundary, deliberately broad: a generator that raises
        # truncates the stream, so every failure is delivered to the client
        # as an error event instead.
        except Exception as e:  # noqa: BLE001
            yield sse_event({'error': str(e)})

    return generate


def fallback_project_detection(project_path: Path) -> dict | None:
    """Basic project detection without Kiro as fallback"""
    config: dict[str, Any] = {
        'type': 'unknown',
        'framework': 'none',
        'language': 'javascript',
        'dev_command': 'npm run dev',
        'dev_cwd': '.',
        'port_arg': None,
        'default_port': 3000,
        'main_files': [],
        'install_commands': [{'cmd': 'npm install', 'cwd': '.'}],
        'description': 'Unknown project',
        'notes': None
    }

    pkg_json_path = project_path / 'package.json'
    if pkg_json_path.exists():
        try:
            pkg = json.loads(pkg_json_path.read_text(encoding='utf-8'))
            scripts = pkg.get('scripts', {})
            deps = {**pkg.get('dependencies', {}), **pkg.get('devDependencies', {})}

            if 'next' in deps:
                config.update({
                    'type': 'nextjs',
                    'framework': 'react',
                    'port_arg': 'cli:-p',
                    'main_files': ['app/page.tsx', 'pages/index.tsx']
                })
            elif 'vite' in deps:
                config.update({
                    'type': 'vite',
                    'framework': 'react' if 'react' in deps else 'vue' if 'vue' in deps else 'none',
                    'port_arg': 'cli:--port',
                    'main_files': ['src/App.tsx', 'src/main.tsx']
                })
            elif 'react-scripts' in deps:
                config.update({
                    'type': 'cra',
                    'framework': 'react',
                    'dev_command': 'npm start',
                    'port_arg': 'env:PORT',
                    'main_files': ['src/App.tsx', 'src/App.js']
                })

            if 'dev' in scripts:
                config['dev_command'] = 'npm run dev'
            elif 'start' in scripts:
                config['dev_command'] = 'npm start'

            if 'typescript' in deps or (project_path / 'tsconfig.json').exists():
                config['language'] = 'typescript'

            config['description'] = pkg.get('description', f'{project_path.name} project')

        except json.JSONDecodeError:
            pass

    return config
