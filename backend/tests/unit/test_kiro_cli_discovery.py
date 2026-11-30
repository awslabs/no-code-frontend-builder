# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kiro CLI discovery at the point of use, and the bundled Node staying first.

These run real stub executables under a throwaway HOME and a launchd-like
PATH. The system install folders (/opt/homebrew/bin, /usr/local/bin) are
redirected to temporary folders so the host's own tools cannot leak in.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

import kiro_cli
import platform_utils

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='POSIX discovery; Windows uses WSL')


def _write_exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!/bin/sh\n' + body, encoding='utf-8')
    path.chmod(0o755)
    return path


@pytest.fixture
def desktop_env(tmp_path, monkeypatch):
    """What the packaged app hands the backend: bundled Node first on a
    minimal PATH, an empty kiro-cli override, a fresh HOME."""
    home = tmp_path / 'home'
    home.mkdir()
    bundled = tmp_path / 'app' / 'node' / 'bin'
    bundled.mkdir(parents=True)
    system_dirs = (tmp_path / 'opt-homebrew-bin', tmp_path / 'usr-local-bin')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('KIRO_HOME', str(home / '.kiro'))
    monkeypatch.setenv('PATH', os.pathsep.join([str(bundled), '/usr/bin', '/bin']))
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', '')
    monkeypatch.setattr(platform_utils, 'USE_WSL', False)
    monkeypatch.setattr(platform_utils, 'IS_WINDOWS', False)
    monkeypatch.setattr(platform_utils, '_SYSTEM_KIRO_DIRS', tuple(str(d) for d in system_dirs))
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    kiro_cli._kiro_auth_cache.update(result=None, at=0.0)
    platform_utils.setup_path()  # what importing the module does at launch
    yield {'home': home, 'bundled': bundled, 'system_dirs': system_dirs}
    kiro_cli._kiro_auth_cache.update(result=None, at=0.0)


def _auth_status(flask_app):
    with flask_app.test_client() as client:
        response = client.get('/api/kiro/auth-status')
    assert response.status_code == 200
    return response.get_json()


# ---------------------------------------------------------------------------
# M1: installed after launch, then signed in, without a restart
# ---------------------------------------------------------------------------

def test_cli_installed_after_launch_is_found_then_signed_in_without_restart(desktop_env, flask_app):
    missing = _auth_status(flask_app)
    assert (missing['installed'], missing['logged_in']) == (False, False)

    # The public installer writes ~/.local/bin/kiro-cli, a folder that did
    # not exist when the app started. This stub is installed but signed out.
    cli = _write_exe(desktop_env['home'] / '.local' / 'bin' / 'kiro-cli',
                     'echo "Not logged in. Run kiro-cli login." >&2\nexit 1\n')
    signed_out = _auth_status(flask_app)
    assert (signed_out['installed'], signed_out['logged_in']) == (True, False)

    _write_exe(cli, 'echo "Logged in as test-user"\nexit 0\n')
    signed_in = _auth_status(flask_app)
    assert (signed_in['installed'], signed_in['logged_in']) == (True, True)
    assert 'test-user' in signed_in['detail']


def test_a_signed_out_message_mentioning_not_found_is_still_installed(desktop_env):
    _write_exe(desktop_env['home'] / '.kiro' / 'bin' / 'kiro-cli',
               'echo "error: credentials not found, run kiro-cli login" >&2\nexit 1\n')
    status = kiro_cli.check_kiro_auth()
    assert (status['installed'], status['logged_in']) == (True, False)


@pytest.mark.parametrize('location', ['user_local', 'user_kiro', 'homebrew', 'usr_local'])
def test_known_locations_are_checked_at_each_use_even_off_path(desktop_env, monkeypatch, location):
    home = desktop_env['home']
    folder = {
        'user_local': home / '.local' / 'bin',
        'user_kiro': home / '.kiro' / 'bin',
        'homebrew': desktop_env['system_dirs'][0],
        'usr_local': desktop_env['system_dirs'][1],
    }[location]
    monkeypatch.setenv('PATH', os.pathsep.join([str(desktop_env['bundled']), '/usr/bin', '/bin']))
    assert platform_utils.get_kiro_bin() == 'kiro-cli'
    cli = _write_exe(folder / 'kiro-cli', 'exit 0\n')
    assert platform_utils.get_kiro_bin() == str(cli)


def test_a_valid_override_wins_and_a_stale_one_falls_back(desktop_env, tmp_path, monkeypatch):
    found = _write_exe(desktop_env['home'] / '.local' / 'bin' / 'kiro-cli', 'exit 0\n')
    chosen = _write_exe(tmp_path / 'custom' / 'kiro-cli', 'exit 0\n')
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', str(chosen))
    assert platform_utils.get_kiro_bin() == str(chosen)

    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', str(tmp_path / 'removed' / 'kiro-cli'))
    assert platform_utils.get_kiro_bin() == str(found)


@pytest.mark.parametrize('override', ['custom/kiro-cli', './custom/kiro-cli', 'custom/../custom/kiro-cli'])
def test_a_relative_override_is_made_absolute_against_the_current_directory(
        desktop_env, tmp_path, monkeypatch, override):
    _write_exe(tmp_path / 'launch' / 'custom' / 'kiro-cli', 'exit 0\n')
    monkeypatch.chdir(tmp_path / 'launch')
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', override)
    assert platform_utils.get_kiro_bin() == os.path.join(os.getcwd(), 'custom', 'kiro-cli')


@pytest.mark.parametrize('entry, location', [('.', 'kiro-cli'), ('tools', 'tools/kiro-cli'),
                                             ('./tools', 'tools/kiro-cli')])
def test_kiro_cli_found_through_a_relative_path_entry_is_absolute(
        desktop_env, tmp_path, monkeypatch, entry, location):
    _write_exe(tmp_path / 'launch' / location, 'exit 0\n')
    monkeypatch.chdir(tmp_path / 'launch')
    inherited = os.pathsep.join([str(desktop_env['bundled']), entry, '/usr/bin', '/bin'])
    monkeypatch.setenv('PATH', inherited)
    assert platform_utils.get_kiro_bin() == os.path.join(os.getcwd(), location)
    assert os.environ['PATH'] == inherited, "the user's PATH is left as it was"


def test_a_relative_override_still_runs_from_a_project_folder(desktop_env, tmp_path, monkeypatch):
    _write_exe(tmp_path / 'launch' / 'custom' / 'kiro-cli', 'echo "kiro-cli ran"\n')
    project = tmp_path / 'project'
    project.mkdir()
    monkeypatch.chdir(tmp_path / 'launch')
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', 'custom/kiro-cli')
    cmd, shell = kiro_cli.build_kiro_command(['whoami'], cwd=str(project))
    assert (cmd, shell) == ([os.path.join(os.getcwd(), 'custom', 'kiro-cli'), 'whoami'], False)
    run = subprocess.run(cmd, cwd=project, capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert run.stdout.strip() == 'kiro-cli ran'


def test_wsl_keeps_the_override_and_the_bare_token(monkeypatch):
    """Windows: kiro-cli lives in WSL, so no host-side lookup is made."""
    monkeypatch.setattr(platform_utils, 'USE_WSL', True)
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', '/home/u/.local/bin/kiro-cli')
    assert platform_utils.get_kiro_bin() == '/home/u/.local/bin/kiro-cli'
    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', '')
    monkeypatch.setattr(platform_utils.shutil, 'which', lambda *a, **k: pytest.fail('no host lookup under WSL'))
    assert platform_utils.get_kiro_bin() == 'kiro-cli'


# ---------------------------------------------------------------------------
# M2: the bundled npm and node stay first, even with competing host copies
# ---------------------------------------------------------------------------

def test_bundled_npm_and_its_shebang_node_win_over_host_binaries(desktop_env):
    bundled = desktop_env['bundled']
    home = desktop_env['home']
    _write_exe(bundled / 'node', 'echo "node=bundled $1"\n')
    bundled_npm = bundled / 'npm'
    bundled_npm.write_text('#!/usr/bin/env node\n', encoding='utf-8')
    bundled_npm.chmod(0o755)
    for folder in (home / '.local' / 'bin', home / '.kiro' / 'bin', *desktop_env['system_dirs']):
        _write_exe(folder / 'node', 'echo "node=host"\n')
        _write_exe(folder / 'npm', 'echo "npm=host"\n')
    cli = _write_exe(home / '.local' / 'bin' / 'kiro-cli', 'exit 0\n')

    platform_utils.setup_path()  # a second call must not reorder either

    entries = os.environ['PATH'].split(os.pathsep)
    assert entries[0] == str(bundled)
    assert entries[1:3] == ['/usr/bin', '/bin'], "Electron's PATH stays ahead of the added folders"
    assert entries[3:] == [str(home / '.local' / 'bin'), str(home / '.kiro' / 'bin'),
                           *[str(d) for d in desktop_env['system_dirs']]]

    npm = platform_utils.find_npm_executable()
    assert npm == str(bundled_npm)
    assert shutil.which('node') == str(bundled / 'node')
    run = subprocess.run([npm], capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert run.stdout.strip() == f'node=bundled {bundled_npm}', \
        "npm's #!/usr/bin/env node must find the bundled node"
    assert platform_utils.get_kiro_bin() == str(cli), 'Kiro discovery still works'


def test_setup_path_compares_whole_normalized_entries(monkeypatch, tmp_path):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(platform_utils, 'IS_WINDOWS', False)
    monkeypatch.setattr(platform_utils, '_SYSTEM_KIRO_DIRS', ('/opt/homebrew/bin', '/usr/local/bin'))
    monkeypatch.setenv('PATH', os.pathsep.join(['/bundled/node/bin', '/usr/local/bin2', '/opt/homebrew/bin/',
                                                f'{tmp_path}/.local/bin']))

    platform_utils.setup_path()
    platform_utils.setup_path()

    assert os.environ['PATH'].split(os.pathsep) == [
        '/bundled/node/bin', '/usr/local/bin2', '/opt/homebrew/bin/', f'{tmp_path}/.local/bin',
        f'{tmp_path}/.kiro/bin', '/usr/local/bin',
    ]


def test_setup_path_adds_no_posix_folders_on_windows(monkeypatch):
    monkeypatch.setattr(platform_utils, 'IS_WINDOWS', True)
    monkeypatch.setenv('PATH', os.pathsep.join(['/bundled/node', '/system']))
    platform_utils.setup_path()
    assert os.environ['PATH'] == os.pathsep.join(['/bundled/node', '/system'])
