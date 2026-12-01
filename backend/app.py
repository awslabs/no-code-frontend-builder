# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Thin routing layer — Flask app creation, CORS, route definitions.

Each route parses the request, delegates to a service module function,
and formats the response. No business logic lives here.
"""

import hmac
import logging
from flask import Flask, request, jsonify, Response, send_file
from flask_cors import CORS
from pathlib import Path

from validation import validate_project_id
from errors import ApiError
from config import (
    API_ALLOWED_ORIGINS,
    API_DEV_ALLOWED_HOSTS,
    API_DEV_ALLOWED_ORIGINS,
    API_PORT,
    API_TOKEN,
    API_AUTH_HEADER_NAME,
    API_ALLOW_UNAUTHENTICATED,
    LOG_FILE,
    logger,
)
from state import app_state
import process_manager
import kiro_cli
import kiro_integration
import project_service
import snapshot_service
import version_preview_service
import diff_service
import route_parser_service
import component_service
import transcript_service
import mock_data_service
import source_edit_service
import code_view_service
import starter_service
import kiro_ide
import screenshot_service
import export_service
import architecture_service
import settings_service
import design_system_service
import handoff_service
import design_critique_service
import reference_image_service
from sse import sse_event

app = Flask(__name__)
CORS(
    app,
    resources={
        r'/api/*': {
            'origins': API_ALLOWED_ORIGINS,
            'allow_headers': ['Content-Type', API_AUTH_HEADER_NAME],
        }
    },
)


@app.before_request
def require_local_api_token():
    """Require Electron's per-launch token on every ``/api/*`` request.

    This check fails closed. When no token is configured the request is
    rejected with 401 unless the operator has explicitly opted into the
    credential-free source-development mode by setting
    ``NO_CODE_FRONTEND_BUILDER_ALLOW_UNAUTHENTICATED=1``. The previous
    behaviour (allow everything when the token env var was unset) meant that
    any packaging or launch regression that failed to inject the token
    silently exposed project import/start, bulk-delete and the agent SSE
    routes to any local process or opaque-origin page. Even with the opt-in,
    only the local development renderer is admitted (see
    ``_reject_foreign_dev_request``).
    """
    if not API_TOKEN:
        if API_ALLOW_UNAUTHENTICATED:
            return _reject_foreign_dev_request()
        return jsonify({
            'error': 'Local API token is not configured and unauthenticated '
                     'access has not been enabled',
        }), 401

    supplied_token = request.headers.get(API_AUTH_HEADER_NAME, '')
    # Compare bytes: hmac.compare_digest raises TypeError for a non-ASCII str,
    # and WSGI decodes header bytes as latin-1, so any byte >= 0x80 turned the
    # credential check into an unhandled 500 (plus a traceback in the log).
    if supplied_token and hmac.compare_digest(
            supplied_token.encode('utf-8', 'surrogatepass'), API_TOKEN.encode('utf-8')):
        return None

    return jsonify({'error': 'Unauthorized local API request'}), 401


def _reject_foreign_dev_request():
    """Admit only the local Vite renderer in credential-free development.

    Runs before every route, CORS preflights included: the Host must be the
    backend's own loopback address and port (so a rebinding DNS name cannot
    reach it) and an Origin, when sent, must be one of the two :5173 dev
    origins (so neither a website nor an opaque ``Origin: null`` page can).
    A request without an Origin, such as an image the renderer loads, passes.
    """
    host = request.headers.get('Host', '').lower()
    if host not in API_DEV_ALLOWED_HOSTS:
        logger.warning('Rejected a development API request for an unexpected Host')
        return jsonify({'error': 'Unexpected Host for the local development API'}), 403
    origin = request.headers.get('Origin')
    if origin is not None and origin not in API_DEV_ALLOWED_ORIGINS:
        logger.warning('Rejected a development API request from a disallowed Origin')
        return jsonify({'error': 'Origin not allowed for the local development API'}), 403
    return None


@app.before_request
def reject_unsafe_project_ids():
    """Reject path-traversal in the project id before any handler runs.

    Every service derives filesystem paths from ``PROJECTS_DIR / project_id``
    when the project is not registered, so ids like ``..`` must never reach a
    handler.
    """
    project_id = (request.view_args or {}).get('project_id')
    if project_id is not None and not validate_project_id(project_id):
        return jsonify({'error': 'Invalid project id'}), 400

# =============================================================================
# Helper: turn service-module return values into Flask responses
# =============================================================================

@app.errorhandler(ApiError)
def handle_api_error(error: ApiError):
    """Render a raised ``ApiError`` exactly like the ``({'error': ...}, status)``
    tuple it replaces, so a service can raise instead of returning the tuple
    without changing the response the client sees.
    """
    body, status = error.to_response()
    return jsonify(body), status


def _handle_result(result):
    """Convert a service function return value into a Flask response.

    Conventions used by all service modules:
      - None              → 404 Project not found
      - (dict, int)       → jsonify(dict), status_code
      - callable          → SSE streaming response
      - (BytesIO, str)    → send_file download
      - dict              → jsonify(dict)
      - str               → jsonify({'content': str})  (architecture text)
    """
    if result is None:
        return jsonify({'error': 'Project not found'}), 404
    if isinstance(result, tuple):
        body, status = result
        if hasattr(body, 'read'):
            # BytesIO + filename
            return send_file(body, mimetype='application/zip',
                             as_attachment=True, download_name=status)
        return jsonify(body), status
    if callable(result):
        return Response(result(), mimetype='text/event-stream')
    if isinstance(result, Path):
        return send_file(result)
    if isinstance(result, str):
        return jsonify({'content': result})
    return jsonify(result)


# =============================================================================
# Health
# =============================================================================

@app.route('/api/kiro/auth-status', methods=['GET'])
def kiro_auth_status():
    return jsonify(kiro_cli.check_kiro_auth())


@app.route('/api/kiro/models', methods=['GET'])
def kiro_models():
    return jsonify(kiro_cli.list_kiro_models())


@app.route('/api/kiro/engine-capabilities', methods=['GET'])
def kiro_engine_capabilities():
    return jsonify(kiro_cli.generation_engine_capabilities())


@app.route('/api/kiro/ide-status', methods=['GET'])
def kiro_ide_status():
    return jsonify(kiro_ide.kiro_ide_status())


@app.route('/api/kiro/agents', methods=['GET'])
def kiro_agents():
    return jsonify(kiro_cli.list_kiro_agents())


@app.route('/api/health', methods=['GET'])
def health():
    return jsonify({'status': 'ok'})


@app.route('/api/logs/download', methods=['GET'])
def download_logs():
    """The backend's own log file, for the debug-mode "Download debug logs" button.

    Behind the per-launch token like every /api/* route; the file never leaves
    the machine except by the user saving it. Handlers are flushed first so the
    download includes the lines written moments ago.
    """
    for handler in logging.getLogger().handlers:
        handler.flush()
    if not LOG_FILE.is_file():
        return jsonify({'error': 'No log file has been written yet'}), 404
    return send_file(LOG_FILE, mimetype='text/plain', as_attachment=True,
                     download_name=LOG_FILE.name, max_age=0)


# =============================================================================
# Settings (app-level defaults inherited by new projects)
# =============================================================================

@app.route('/api/settings', methods=['GET'])
def get_settings():
    return jsonify({
        'settings': settings_service.get_app_settings(),
        'options': settings_service.settings_options(),
    })


@app.route('/api/settings', methods=['PUT'])
def update_settings():
    try:
        settings = settings_service.update_app_settings(request.json or {})
    except settings_service.SettingsValidationError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'settings': settings})


# =============================================================================
# Projects CRUD
# =============================================================================

@app.route('/api/projects', methods=['GET'])
def list_projects():
    return jsonify(project_service.list_projects(app_state))


@app.route('/api/projects/<project_id>', methods=['GET'])
def get_project(project_id):
    result = project_service.get_project(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>', methods=['DELETE'])
def delete_project(project_id):
    result = project_service.delete_project(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/settings', methods=['GET'])
def get_project_settings(project_id):
    return _handle_result(settings_service.get_project_settings(project_id, app_state))


@app.route('/api/projects/<project_id>/settings', methods=['PUT'])
def update_project_settings(project_id):
    return _handle_result(settings_service.update_project_settings(project_id, request.json or {}, app_state))


# =============================================================================
# Design systems (reusable, named design direction)
# =============================================================================

@app.route('/api/design-systems', methods=['GET'])
def list_design_systems():
    # The app lists design systems when it loads, so seeding the starter
    # defaults here means every user sees them from the first launch.
    starter_service.ensure_starter_design_systems()
    return jsonify({
        'design_systems': design_system_service.list_design_systems(),
        'options': design_system_service.design_system_options(),
    })


@app.route('/api/starters', methods=['GET'])
def list_starters():
    return jsonify(starter_service.list_starters())


@app.route('/api/starters/<starter_id>', methods=['GET'])
def get_starter(starter_id):
    return _handle_result(starter_service.get_starter(starter_id))


@app.route('/api/design-systems', methods=['POST'])
def create_design_system():
    try:
        system = design_system_service.create_design_system(request.json or {})
    except design_system_service.DesignSystemExists as e:
        return jsonify({'error': f'A design system with id "{e}" already exists'}), 409
    except settings_service.SettingsValidationError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'design_system': system}), 201


@app.route('/api/design-systems/<system_id>', methods=['GET'])
def get_design_system(system_id):
    system = design_system_service.get_design_system(system_id)
    if system is None:
        return jsonify({'error': 'Design system not found'}), 404
    return jsonify({'design_system': system})


@app.route('/api/design-systems/<system_id>', methods=['PUT'])
def update_design_system(system_id):
    try:
        system = design_system_service.update_design_system(system_id, request.json or {})
    except design_system_service.DesignSystemNotFound:
        return jsonify({'error': 'Design system not found'}), 404
    except settings_service.SettingsValidationError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'design_system': system})


@app.route('/api/design-systems/<system_id>', methods=['DELETE'])
def delete_design_system(system_id):
    try:
        design_system_service.delete_design_system(system_id)
    except design_system_service.DesignSystemNotFound:
        return jsonify({'error': 'Design system not found'}), 404
    except settings_service.SettingsValidationError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'deleted': system_id})


@app.route('/api/projects/<project_id>/design-systems/save-as', methods=['POST'])
def save_project_as_design_system(project_id):
    try:
        system = design_system_service.design_system_from_project(project_id, request.json or {}, app_state)
    except design_system_service.DesignSystemNotFound:
        return jsonify({'error': 'Project not found'}), 404
    except design_system_service.DesignSystemExists as e:
        return jsonify({'error': f'A design system with id "{e}" already exists'}), 409
    except settings_service.SettingsValidationError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'design_system': system}), 201


@app.route('/api/projects/<project_id>/rename', methods=['POST'])
def rename_project(project_id):
    data = request.json or {}
    result = project_service.rename_project(project_id, data.get('name', ''), app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/duplicate', methods=['POST'])
def duplicate_project(project_id):
    data = request.json or {}
    result = project_service.duplicate_project(project_id, app_state, new_name=data.get('name'))
    return _handle_result(result)


BULK_DELETE_MAX_IDS = 200


@app.route('/api/projects/bulk-delete', methods=['POST'])
def bulk_delete_projects():
    data = request.json or {}
    project_ids = data.get('project_ids', [])
    if not project_ids:
        return jsonify({'error': 'No project IDs provided'}), 400
    # Ids arrive in the body, not the URL, so the before_request id guard
    # (which inspects request.view_args only) never sees them. Apply the same
    # check here before any id reaches PROJECTS_DIR / project_id.
    if not isinstance(project_ids, list) or len(project_ids) > BULK_DELETE_MAX_IDS:
        return jsonify({'error': 'project_ids must be a list of at most '
                                 f'{BULK_DELETE_MAX_IDS} ids'}), 400
    if not all(isinstance(pid, str) and validate_project_id(pid) for pid in project_ids):
        return jsonify({'error': 'Invalid project id'}), 400
    result = project_service.bulk_delete_projects(project_ids, app_state)
    return jsonify(result)


@app.route('/api/projects/analyze', methods=['POST'])
def analyze_project():
    result = project_service.analyze_project(request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/import', methods=['POST'])
def import_project():
    result = project_service.import_project(request.json or {}, app_state)
    return _handle_result(result)


# =============================================================================
# Project Dev Server
# =============================================================================

@app.route('/api/projects/stop-all', methods=['POST'])
def stop_all_projects():
    result = process_manager.stop_all_project_dev_servers(app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/start', methods=['POST'])
def start_project(project_id):
    result = process_manager.start_project_dev_server_v2(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/start-legacy', methods=['POST'])
def start_project_legacy(project_id):
    result = process_manager.start_project_dev_server_v2(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/stop', methods=['POST'])
def stop_project(project_id):
    result = process_manager.stop_project_dev_server(project_id, app_state)
    return _handle_result(result)


# =============================================================================
# Code Export & Viewing
# =============================================================================

@app.route('/api/projects/<project_id>/open-in-kiro', methods=['POST'])
def open_in_kiro(project_id):
    result = export_service.open_in_kiro(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/screenshots/<filename>', methods=['GET'])
def get_screenshot_file(project_id, filename):
    result = screenshot_service.get_screenshot_file(project_id, filename, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/screenshots/bulk', methods=['POST'])
def save_screenshots_bulk(project_id):
    result = screenshot_service.save_screenshots_bulk(project_id, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/exports', methods=['POST'])
def save_export(project_id):
    result = export_service.save_export(project_id, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/export-zip', methods=['GET'])
def export_project_zip(project_id):
    result = export_service.export_project_zip(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/generate-handoff', methods=['POST'])
def generate_handoff(project_id):
    gate = _kiro_auth_gate()
    if gate:
        return Response(gate(), mimetype='text/event-stream')
    return Response(
        handoff_service.generate_handoff_stream(project_id, app_state),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )


@app.route('/api/projects/<project_id>/design-critique', methods=['GET'])
def get_design_critique(project_id):
    """The last saved review; 404 when there is none (or no such project)."""
    result = design_critique_service.get_last_critique(project_id, app_state)
    if result is None:
        return jsonify({'error': 'No review yet'}), 404
    return jsonify(result)


@app.route('/api/projects/<project_id>/design-critique', methods=['POST'])
def design_critique(project_id):
    gate = _kiro_auth_gate()
    if gate:
        return Response(gate(), mimetype='text/event-stream')
    return Response(
        design_critique_service.generate_critique_stream(project_id, app_state),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
    )


# =============================================================================
# Snapshots / History
# =============================================================================

@app.route('/api/projects/<project_id>/history', methods=['GET'])
def get_project_history(project_id):
    result = snapshot_service.get_project_history(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/history/<timestamp>/restore', methods=['POST'])
def restore_project_snapshot(project_id, timestamp):
    result = snapshot_service.restore_project_snapshot(project_id, timestamp, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/history/<timestamp>/preview', methods=['POST'])
def start_version_preview(project_id, timestamp):
    result = version_preview_service.start_version_preview(project_id, timestamp, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/history/<timestamp>/preview', methods=['DELETE'])
def stop_version_preview(project_id, timestamp):
    result = version_preview_service.stop_version_preview(project_id, app_state, timestamp=timestamp)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/history/<timestamp>/diff', methods=['GET'])
def get_snapshot_diff(project_id, timestamp):
    expand = request.args.get('expand') in ('1', 'true')
    result = diff_service.get_snapshot_diff(project_id, timestamp, app_state, expand_collapsed=expand)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/transcript', methods=['GET'])
def get_project_transcript(project_id):
    result = transcript_service.get_project_transcript(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/history/<timestamp>', methods=['DELETE'])
def delete_project_snapshot(project_id, timestamp):
    result = snapshot_service.delete_project_snapshot(project_id, timestamp, app_state)
    return _handle_result(result)


# =============================================================================
# Screenshots
# =============================================================================

@app.route('/api/projects/<project_id>/screenshot', methods=['POST'])
def save_screenshot(project_id):
    result = screenshot_service.save_screenshot(project_id, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/screenshots', methods=['GET'])
def list_screenshots(project_id):
    result = screenshot_service.list_screenshots(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/screenshots', methods=['DELETE'])
def delete_screenshots(project_id):
    result = screenshot_service.delete_screenshots(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/screenshots-zip', methods=['GET'])
def export_screenshots_zip(project_id):
    result = screenshot_service.export_screenshots_zip(project_id, app_state)
    return _handle_result(result)


# =============================================================================
# Reference Images
# =============================================================================

@app.route('/api/projects/<project_id>/reference-images', methods=['POST'])
def upload_reference_image(project_id):
    result = reference_image_service.upload_reference_image(project_id, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/reference-images', methods=['GET'])
def list_reference_images(project_id):
    result = reference_image_service.list_reference_images(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/reference-images/<filename>', methods=['DELETE'])
def delete_reference_image(project_id, filename):
    result = reference_image_service.delete_reference_image(project_id, filename, app_state)
    return _handle_result(result)


# =============================================================================
# Kiro Integration — Chat, Spec, Build, Working Backwards
# =============================================================================

def _kiro_auth_gate():
    """Fail fast when kiro-cli isn't signed in, instead of letting the stream
    stall emitting endless login prompts.

    Returns None when signed in; otherwise an SSE generator yielding a single
    error event, matching the stream format the frontend readers already parse.
    """
    status = kiro_cli.check_kiro_auth()
    if status['logged_in']:
        return None

    if status['installed']:
        error = 'Kiro CLI is not signed in'
        hint = 'Run "kiro-cli login" in a terminal, then try again.'
    else:
        error = 'Kiro CLI was not found'
        hint = 'Install kiro-cli, run "kiro-cli login", then try again.'
    logger.warning(f"[KIRO] Blocked request: {error}")

    def generate():
        yield sse_event({'error': error, 'type': 'kiro_auth', 'hint': hint})
    return generate


@app.route('/api/projects/<project_id>/chat', methods=['POST'])
def chat_with_project(project_id):
    gate = _kiro_auth_gate()
    if gate:
        return _handle_result(gate)
    result = kiro_integration.chat_with_project(project_id, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/ask', methods=['POST'])
def ask_project(project_id):
    gate = _kiro_auth_gate()
    if gate:
        return _handle_result(gate)
    result = kiro_integration.ask_project(project_id, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/generate-spec', methods=['POST'])
def generate_spec(project_id):
    gate = _kiro_auth_gate()
    if gate:
        return _handle_result(gate)
    result = kiro_integration.generate_spec(project_id, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/backwards/stream', methods=['POST'])
def working_backwards_stream():
    gate = _kiro_auth_gate()
    if gate:
        return _handle_result(gate)
    result = kiro_integration.working_backwards_stream(request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/build/stream', methods=['POST'])
def build_project_stream():
    gate = _kiro_auth_gate()
    if gate:
        return _handle_result(gate)
    result = kiro_integration.build_project_stream(request.json or {}, app_state)
    return _handle_result(result)


# =============================================================================
# Architecture
# =============================================================================

@app.route('/api/projects/<project_id>/architecture', methods=['GET'])
def get_architecture(project_id):
    result = architecture_service.get_architecture(project_id, app_state)
    if isinstance(result, str):
        return jsonify({'content': result})
    # None means either project not found or no architecture doc — original
    # returned {'content': None} for both, so we preserve that.
    return jsonify({'content': None})


@app.route('/api/projects/<project_id>/architecture/generate', methods=['POST'])
def generate_architecture(project_id):
    result = architecture_service.generate_architecture(project_id, request.json or {}, app_state)
    return _handle_result(result)


# =============================================================================
# Navigation Map
# =============================================================================

@app.route('/api/projects/<project_id>/routes', methods=['GET'])
def get_project_routes(project_id):
    result = route_parser_service.get_project_routes(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/navigation-map', methods=['GET'])
def get_navigation_map(project_id):
    result = route_parser_service.get_navigation_map(project_id, app_state)
    return _handle_result(result)


# =============================================================================
# Component Isolation
# =============================================================================

@app.route('/api/projects/<project_id>/components', methods=['GET'])
def get_project_components(project_id):
    result = component_service.get_project_components(project_id, app_state)
    return _handle_result(result)


# =============================================================================
# Mock Data (data/*.json — the user's demo data, editable without Kiro)
# =============================================================================

@app.route('/api/projects/<project_id>/mock-data', methods=['GET'])
def list_mock_data(project_id):
    result = mock_data_service.list_mock_data(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/mock-data/find', methods=['GET'])
def find_mock_data_text(project_id):
    result = mock_data_service.find_mock_data_text(project_id, request.args.get('text', ''), app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/mock-data/<path:data_file>', methods=['GET'])
def get_mock_data_file(project_id, data_file):
    result = mock_data_service.get_mock_data_file(project_id, data_file, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/mock-data/<path:data_file>', methods=['PUT'])
def put_mock_data_file(project_id, data_file):
    result = mock_data_service.put_mock_data_file(project_id, data_file, request.json or {}, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/files', methods=['GET'])
def list_project_files(project_id):
    result = code_view_service.list_project_files(project_id, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/files/<path:file_path>', methods=['GET'])
def get_project_file(project_id, file_path):
    result = code_view_service.get_project_file(project_id, file_path, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/source/context', methods=['GET'])
def get_source_context(project_id):
    file = request.args.get('file', '')
    try:
        line = int(request.args.get('line', '0'))
    except ValueError:
        return jsonify({'error': 'Invalid line'}), 400
    result = source_edit_service.get_source_context(project_id, file, line, app_state)
    return _handle_result(result)


@app.route('/api/projects/<project_id>/source/text', methods=['POST'])
def edit_source_text(project_id):
    result = source_edit_service.edit_source_text(project_id, request.json or {}, app_state)
    return _handle_result(result)


# =============================================================================
# Main
# =============================================================================

if __name__ == '__main__':
    import local_server
    # Debug mode stays off: no reloader, no interactive debugger. Port 5050
    # avoids macOS AirPlay on 5000.
    local_server.serve(app, host='127.0.0.1', port=API_PORT)
