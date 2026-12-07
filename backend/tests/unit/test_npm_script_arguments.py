# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""An imported project's script receives the port and host it is started with.

npm reads options such as ``-p`` and ``-H`` as its own: ``npm start -p N``
passed only ``N`` to the script, and ``npm start -p N -H 127.0.0.1``
printed npm's usage and never ran it. Only arguments after one ``--`` reach
the script, and a second ``--`` reaches it as an argument. Fallback
detection picks ``npm start`` for a Next.js project with a ``start`` script
and no ``dev`` script, so such an import never previewed.

These tests run real npm (the bundled copy when present, else the one on
PATH) offline, against a disposable package whose scripts only record the
arguments they receive. The recorded arguments are asserted, not the argv
handed to Popen. Readiness is replaced by waiting for the script to exit:
nothing listens, and every process started here has exited (or its own
group is killed) before a test returns.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import process_manager
import project_files
import project_service
import settings_service
from state import AppState

_BUNDLED_NPM = Path(__file__).resolve().parents[3] / 'desktop' / 'node-standalone' / 'bin' / 'npm'
NPM = str(_BUNDLED_NPM) if _BUNDLED_NPM.is_file() else (shutil.which('npm') or '')

pytestmark = pytest.mark.skipif(sys.platform == 'win32' or not NPM, reason='POSIX npm')

# Each run of a script appends what it received to received.jsonl.
RECORD_JS = (
    "require('fs').appendFileSync(require('path').join(__dirname, 'received.jsonl'),"
    " JSON.stringify({script: process.env.npm_lifecycle_event,"
    " args: process.argv.slice(2), PORT: process.env.PORT || null}) + '\\n');\n"
)


def _package(root: Path, scripts: list[str], deps: dict) -> Path:
    root.mkdir(parents=True)
    (root / 'node_modules').mkdir()  # nothing to install
    (root / 'record.js').write_text(RECORD_JS, encoding='utf-8')
    (root / 'package.json').write_text(json.dumps({
        'name': 'fixture', 'private': True, 'dependencies': deps,
        'scripts': {name: 'node record.js' for name in scripts},
    }), encoding='utf-8')
    return root


def _received(root: Path) -> list[dict]:
    log = root / 'received.jsonl'
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]


def _loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@pytest.fixture
def npm(tmp_path, monkeypatch):
    """Real npm, offline and isolated from the user's npm config and cache.
    Returns the port the next start is given."""
    monkeypatch.setenv('PATH', os.path.dirname(NPM) + os.pathsep + os.environ.get('PATH', ''))
    monkeypatch.setenv('npm_config_cache', str(tmp_path / 'npm-cache'))
    monkeypatch.setenv('npm_config_userconfig', str(tmp_path / 'npmrc'))
    monkeypatch.setenv('npm_config_globalconfig', str(tmp_path / 'global-npmrc'))
    monkeypatch.setenv('npm_config_offline', 'true')
    monkeypatch.setenv('npm_config_update_notifier', 'false')
    monkeypatch.setenv('npm_config_fund', 'false')
    monkeypatch.setenv('npm_config_audit', 'false')
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: NPM)
    port = _loopback_port()
    monkeypatch.setattr(process_manager, '_find_free_port', lambda: port)

    def run_to_exit(process, port, timeout, **_kwargs):
        try:
            process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)  # the group this launch created
            process.wait(timeout=10)
            raise
        return None

    monkeypatch.setattr(process_manager, '_wait_for_preview', run_to_exit)
    return port


@pytest.fixture
def spawned(monkeypatch):
    """The argv of each dev-server launch, recorded on its way to Popen."""
    argvs: list[list[str]] = []
    spawn = process_manager._spawn_dev_server

    def record(argv, **kwargs):
        argvs.append(list(argv))
        return spawn(argv, **kwargs)

    monkeypatch.setattr(process_manager, '_spawn_dev_server', record)
    return argvs


NEXT = {'next': '15.0.0', 'react': '19.0.0'}


def _start(root: Path, **config):
    config = {'install_commands': [], **config}
    process_manager.start_with_config('p', root, config, {'id': 'p', 'dev_process': None}, AppState())


@pytest.mark.parametrize('dev_command, scripts, port_arg, received', [
    ('npm start', ['start'], 'cli:-p', ['-p', '{port}', '-H', '127.0.0.1']),
    ('npm run dev', ['dev', 'start'], 'cli:-p', ['-p', '{port}', '-H', '127.0.0.1']),
    ('npm run-script dev', ['dev'], 'cli:-p', ['-p', '{port}', '-H', '127.0.0.1']),
    ('npm run dev -- --turbo', ['dev'], 'cli:-p', ['--turbo', '-p', '{port}', '-H', '127.0.0.1']),
    ('npm start', ['start'], 'env:PORT', ['-H', '127.0.0.1']),
    # No port_arg: corrected to -p, so the server listens where the app waits.
    ('npm run dev', ['dev'], None, ['-p', '{port}', '-H', '127.0.0.1']),
], ids=['start-only', 'run-dev', 'run-script', 'stored-separator', 'env-port', 'no-port'])
def test_a_nextjs_script_receives_the_port_and_loopback_host(tmp_path, npm, spawned, dev_command,
                                                             scripts, port_arg, received):
    """Exactly one '--' goes before the forwarded arguments of an npm script,
    none is added when the stored command has one, and the Next.js host pin
    is given whichever way the port is passed."""
    root = _package(tmp_path / 'next-app', scripts, NEXT)

    _start(root, type='nextjs', dev_command=dev_command, port_arg=port_arg)

    script = dev_command.split()[2] if dev_command.split()[1] != 'start' else 'start'
    expected = [arg.format(port=npm) for arg in received]
    port_env = str(npm) if port_arg == 'env:PORT' else None
    assert _received(root) == [{'script': script, 'args': expected, 'PORT': port_env}]
    assert [argv.count('--') for argv in spawned] == [1], spawned


@pytest.mark.parametrize('type_, dev_command, port_arg, script, received', [
    ('nextjs', 'npm --legacy-peer-deps true run dev', 'cli:-p', 'dev', ['-p', '{port}', '-H', '127.0.0.1']),
    ('nextjs', 'npm --legacy-peer-deps false run dev', 'cli:-p', 'dev', ['-p', '{port}', '-H', '127.0.0.1']),
    ('nextjs', 'npm --legacy-peer-deps run dev', 'cli:-p', 'dev', ['-p', '{port}', '-H', '127.0.0.1']),
    ('nextjs', 'npm --no-fund true --legacy-peer-deps false start', 'cli:-p', 'start',
     ['-p', '{port}', '-H', '127.0.0.1']),
    ('nextjs', 'npm --legacy-peer-deps true run dev -- --turbo', 'cli:-p', 'dev',
     ['--turbo', '-p', '{port}', '-H', '127.0.0.1']),
    ('nextjs', 'npm --legacy-peer-deps true start', 'env:PORT', 'start', ['-H', '127.0.0.1']),
    ('vite', 'npm --legacy-peer-deps true run dev', 'cli:--port', 'dev',
     ['--port', '{port}', '--strictPort', '--host', '127.0.0.1']),
], ids=['value-true', 'value-false', 'bare-option', 'two-values-start', 'value-stored-separator',
        'value-env-port', 'value-vite'])
def test_a_boolean_option_value_is_not_taken_for_the_npm_subcommand(tmp_path, npm, spawned, type_,
                                                                    dev_command, port_arg, script,
                                                                    received):
    """npm reads a `true` or `false` directly after a Boolean option as that
    option's value, so `npm --legacy-peer-deps true run dev` runs the dev
    script. Taking `true` for the subcommand left out the '--': npm then
    read -p and -H as its own options and the script never ran."""
    root = _package(tmp_path / 'app', ['dev', 'start'], NEXT if type_ == 'nextjs' else {'vite': '7.0.0'})

    _start(root, type=type_, dev_command=dev_command, port_arg=port_arg)

    expected = [arg.format(port=npm) for arg in received]
    port_env = str(npm) if port_arg == 'env:PORT' else None
    assert _received(root) == [{'script': script, 'args': expected, 'PORT': port_env}]
    assert [argv.count('--') for argv in spawned] == [1], spawned


@pytest.mark.parametrize('type_, dev_command, port_arg, deps, received, port_env', [
    ('vite', 'npm run dev', 'cli:--port', {'vite': '7.0.0'},
     ['--port', '{port}', '--strictPort', '--host', '127.0.0.1'], False),
    ('cra', 'npm start', 'env:PORT', {'react-scripts': '5.0.1'}, [], True),
    ('unknown', 'npm run dev', 'cli:--port', {}, ['--port', '{port}'], False),
], ids=['vite', 'cra', 'unknown'])
def test_other_import_types_get_their_arguments_and_no_next_host_flag(tmp_path, npm, type_, dev_command,
                                                                     port_arg, deps, received, port_env):
    """Control: Vite still gets --strictPort --host 127.0.0.1 after one '--';
    Create React App and unknown projects get no -H."""
    root = _package(tmp_path / 'app', ['dev', 'start'], deps)

    _start(root, type=type_, dev_command=dev_command, port_arg=port_arg)

    script = 'start' if dev_command == 'npm start' else 'dev'
    expected = [arg.format(port=npm) for arg in received]
    assert _received(root) == [{'script': script, 'args': expected, 'PORT': str(npm) if port_env else None}]


@pytest.fixture
def projects(tmp_path, monkeypatch):
    root = tmp_path / 'projects'
    root.mkdir()
    for module in (project_service, project_files, process_manager):
        monkeypatch.setattr(module, 'PROJECTS_DIR', root)
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda p: None)
    monkeypatch.setattr('snapshot_service.ensure_baseline_version', lambda p: None)
    return root


@pytest.mark.parametrize('copy_mode', [True, False], ids=['copied', 'linked'])
def test_a_start_only_nextjs_import_previews_again_after_a_cold_reopen(tmp_path, npm, spawned, projects,
                                                                      copy_mode):
    """The stored run config (detected as `npm start` with `cli:-p`) is
    restored after a relaunch, and both launches hand the script its port
    and the loopback host."""
    source = _package(tmp_path / 'external' / 'next-app', ['start'], NEXT)
    config = project_service.fallback_project_detection(source)
    assert config is not None
    assert (config['type'], config['dev_command'], config['port_arg']) == ('nextjs', 'npm start', 'cli:-p')
    state = AppState()
    project_id = project_service.import_project(
        {'path': str(source), 'copy': copy_mode, 'config': config}, state)['project_id']
    root = (projects / project_id).resolve()
    (root / 'node_modules').mkdir(exist_ok=True)  # a copy skips node_modules

    process_manager.start_project_dev_server_v2(project_id, state)
    fresh = AppState()  # relaunch
    assert project_id in {p['id'] for p in project_service.list_projects(fresh)}
    process_manager.start_project_dev_server_v2(project_id, fresh)

    launch = {'script': 'start', 'args': ['-p', str(npm), '-H', '127.0.0.1'], 'PORT': None}
    assert _received(root) == [launch, launch]
    assert [argv.count('--') for argv in spawned] == [1, 1], spawned


@pytest.mark.parametrize('copy_mode', [True, False], ids=['copied', 'linked'])
def test_a_stored_boolean_option_value_previews_again_after_a_cold_reopen(tmp_path, npm, spawned, projects,
                                                                          copy_mode):
    """`npm --legacy-peer-deps true run dev` is a valid stored command: it is
    kept on import, restored after a relaunch, and both launches run the dev
    script with its port and the loopback host."""
    source = _package(tmp_path / 'external' / 'next-app', ['dev'], NEXT)
    config = {'type': 'nextjs', 'dev_command': 'npm --legacy-peer-deps true run dev',
              'port_arg': 'cli:-p', 'install_commands': []}
    state = AppState()
    project_id = project_service.import_project(
        {'path': str(source), 'copy': copy_mode, 'config': config}, state)['project_id']
    root = (projects / project_id).resolve()
    (root / 'node_modules').mkdir(exist_ok=True)  # a copy skips node_modules

    process_manager.start_project_dev_server_v2(project_id, state)
    fresh = AppState()  # relaunch
    assert project_id in {p['id'] for p in project_service.list_projects(fresh)}
    process_manager.start_project_dev_server_v2(project_id, fresh)

    launch = {'script': 'dev', 'args': ['-p', str(npm), '-H', '127.0.0.1'], 'PORT': None}
    assert _received(root) == [launch, launch]
    assert [argv.count('--') for argv in spawned] == [1, 1], spawned
    assert all(argv[1:5] == ['--legacy-peer-deps', 'true', 'run', 'dev'] for argv in spawned), spawned
