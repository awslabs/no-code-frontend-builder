# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Launch commands keep a fixed program and pass data as separate arguments.

Covers the kiro-cli recipe (direct argv, and the WSL recipe used on Windows)
and the Kiro IDE launchers (macOS ``kiro`` and ``open -a``, the Windows
``kiro.cmd`` batch launcher and ``Kiro.exe``). Every path below is an
ordinary folder name; none of them is meant to do anything but be a name.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import kiro_cli
import kiro_ide
import platform_utils

ORDINARY_NAMES = [
    'My Projects',
    "Ana's Designs",
    'R&D (2026)',
    'Price $5 plan',
    'Café 50% off',
]


@pytest.fixture(autouse=True)
def _reset_ide_cache():
    kiro_ide._cache = None
    yield
    kiro_ide._cache = None


# ---------------------------------------------------------------------------
# kiro-cli: direct argv (macOS, Linux)
# ---------------------------------------------------------------------------

def test_direct_command_is_the_executable_and_its_arguments(monkeypatch):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', False)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/Users/ana/Kiro Tools/kiro-cli')

    command, shell = kiro_cli.build_kiro_command(['chat', '--agent', 'ncfb-shop'], cwd='/Users/ana/My Projects/shop')

    assert command == ['/Users/ana/Kiro Tools/kiro-cli', 'chat', '--agent', 'ncfb-shop']
    assert shell is False


# ---------------------------------------------------------------------------
# kiro-cli: the WSL recipe (Windows)
# ---------------------------------------------------------------------------

@pytest.fixture
def wsl(monkeypatch):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/home/ana/.local/bin/kiro-cli')


@pytest.mark.parametrize('name', ORDINARY_NAMES)
def test_wsl_command_keeps_the_script_fixed_and_the_folder_separate(wsl, name):
    windows_dir = f'C:\\Users\\Ana\\{name}\\shop'
    command, shell = kiro_cli.build_kiro_command(['chat', '--no-interactive'], cwd=windows_dir)

    assert shell is False
    # wsl.exe starts bash itself (no default-shell pass over the command line).
    assert command[:4] == ['wsl.exe', '--exec', 'bash', '-lc']
    assert command[4] == kiro_cli._WSL_KIRO_SCRIPT_IN_DIR
    assert command[5:] == [
        kiro_cli._WSL_SCRIPT_NAME,
        f'/mnt/c/Users/Ana/{name}/shop',
        '/home/ana/.local/bin/kiro-cli',
        'chat', '--no-interactive',
    ]
    assert name not in command[4]


def test_wsl_command_without_a_folder(wsl):
    command, _ = kiro_cli.build_kiro_command(['whoami'])

    assert command == ['wsl.exe', '--exec', 'bash', '-lc', kiro_cli._WSL_KIRO_SCRIPT,
                       kiro_cli._WSL_SCRIPT_NAME, '/home/ana/.local/bin/kiro-cli', 'whoami']


def test_wsl_command_keeps_the_bare_token_and_an_override_path(monkeypatch):
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    monkeypatch.setattr(platform_utils, 'USE_WSL', True)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', platform_utils.get_kiro_bin)

    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', '')
    assert kiro_cli.build_kiro_command(['--version'])[0][-2:] == ['kiro-cli', '--version']

    monkeypatch.setenv('NO_CODE_FRONTEND_BUILDER_KIRO_BIN', '/home/ana/kiro tools/kiro-cli')
    assert kiro_cli.build_kiro_command(['--version'])[0][-2:] == ['/home/ana/kiro tools/kiro-cli', '--version']


def test_wsl_scripts_are_constants_without_data():
    for script in (kiro_cli._WSL_KIRO_SCRIPT, kiro_cli._WSL_KIRO_SCRIPT_IN_DIR):
        assert script.startswith(kiro_cli._KIRO_PATH_EXPORT)
        assert script.endswith('exec "$@"')


def _fake_kiro(tmp_path: Path) -> Path:
    """A stand-in kiro-cli that prints its working directory and arguments."""
    fake = tmp_path / 'tool dir' / 'kiro-cli'
    fake.parent.mkdir()
    fake.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'print(json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:]}))\n',
        encoding='utf-8',
    )
    fake.chmod(0o755)
    return fake


@pytest.mark.skipif(shutil.which('bash') is None, reason='needs bash')
@pytest.mark.parametrize('name', ORDINARY_NAMES)
def test_wsl_script_passes_folder_and_arguments_through_bash_unchanged(tmp_path, monkeypatch, name):
    """Run the recipe's script under a local bash (no WSL, no login profile)
    with a stand-in kiro-cli: the folder and every argument arrive exactly as
    given, however they are spelled."""
    fake = _fake_kiro(tmp_path)
    folder = tmp_path / name
    folder.mkdir()
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: str(fake))
    monkeypatch.setattr(kiro_cli, 'windows_to_wsl_path', lambda value: value)
    kiro_args = ['chat', '--no-interactive', '--agent', 'ncfb-shop', name]

    command, _ = kiro_cli.build_kiro_command(kiro_args, cwd=str(folder))
    assert command[:4] == ['wsl.exe', '--exec', 'bash', '-lc']
    env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(tmp_path)}
    result = subprocess.run(['bash', '-c', *command[4:]], capture_output=True, text=True,
                            encoding='utf-8', env=env, timeout=30, check=False)

    assert result.returncode == 0, result.stderr
    reported = json.loads(result.stdout.strip().splitlines()[-1])
    assert Path(reported['cwd']).resolve() == folder.resolve()
    assert reported['argv'] == kiro_args


@pytest.mark.skipif(shutil.which('bash') is None, reason='needs bash')
def test_wsl_script_stops_when_the_folder_is_missing(tmp_path, monkeypatch):
    fake = _fake_kiro(tmp_path)
    monkeypatch.setattr(kiro_cli, 'USE_WSL', True)
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: str(fake))
    monkeypatch.setattr(kiro_cli, 'windows_to_wsl_path', lambda value: value)

    command, _ = kiro_cli.build_kiro_command(['chat'], cwd=str(tmp_path / 'gone'))
    env = {'PATH': os.environ.get('PATH', ''), 'HOME': str(tmp_path)}
    result = subprocess.run(['bash', '-c', *command[4:]], capture_output=True, text=True,
                            encoding='utf-8', env=env, timeout=30, check=False)

    assert result.returncode != 0
    assert 'argv' not in result.stdout


def test_windows_folder_conversion_is_unchanged():
    assert platform_utils.windows_to_wsl_path('D:\\Work\\R&D (2026)\\shop') == '/mnt/d/Work/R&D (2026)/shop'
    assert platform_utils.windows_to_wsl_path('C:\\Users\\Ana\\My Projects') == '/mnt/c/Users/Ana/My Projects'


# ---------------------------------------------------------------------------
# Kiro IDE launchers
# ---------------------------------------------------------------------------

def _installed(command):
    kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': list(command)}


@pytest.mark.parametrize('launcher', [['/usr/local/bin/kiro'], ['open', '-a', '/Applications/Kiro.app']])
@pytest.mark.parametrize('name', ORDINARY_NAMES)
def test_mac_launchers_take_the_path_as_one_argument(launcher, name):
    _installed(launcher)
    path = f'/Users/ana/{name}/shop'

    assert kiro_ide.launch_command(path) == [*launcher, path]


BATCH = 'C:\\Users\\Ana\\AppData\\Local\\Programs\\Kiro\\bin\\kiro.cmd'
SIBLING_EXE = 'C:\\Users\\Ana\\AppData\\Local\\Programs\\Kiro\\Kiro.exe'


@pytest.mark.parametrize('path', [
    'C:\\Users\\Ana\\My Projects\\shop',
    "C:\\Users\\Ana\\Ana's Designs",
    'D:\\work\\shop-2026_v2',
])
def test_batch_launcher_keeps_ordinary_paths(path):
    _installed([BATCH])

    assert kiro_ide.launch_command(path, exists=lambda p: pytest.fail('no fallback needed')) == [BATCH, path]


@pytest.mark.parametrize('path', [
    'C:\\Users\\Ana\\R&D (2026)\\shop',
    'C:\\Users\\Ana\\Café 50% off',
    'C:\\Users\\Ana\\New folder (2)',
    'C:\\Users\\Ana\\Hello!',
])
def test_batch_launcher_hands_cmd_sensitive_paths_to_kiro_exe(path):
    _installed([BATCH])

    assert kiro_ide.launch_command(path, exists=lambda p: p == SIBLING_EXE) == [SIBLING_EXE, path]


def test_batch_launcher_falls_back_to_the_default_install(monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', 'C:\\Users\\Ana\\AppData\\Local')
    default_exe = str(kiro_ide._windows_exe())
    _installed(['C:\\Tools\\kiro.bat'])

    path = 'C:\\Users\\Ana\\R&D'
    assert kiro_ide.launch_command(path, exists=lambda p: p == default_exe) == [default_exe, path]


def test_batch_launcher_refuses_a_cmd_sensitive_path_without_kiro_exe(monkeypatch):
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    _installed([BATCH.upper()])

    with pytest.raises(kiro_ide.UnsupportedLaunchPath, match='Open Folder'):
        kiro_ide.launch_command('C:\\Users\\Ana\\R&D', exists=lambda p: False)


def test_exe_launcher_is_not_restricted():
    _installed([SIBLING_EXE])

    assert kiro_ide.launch_command('C:\\Users\\Ana\\R&D (2026)', exists=lambda p: False) == [
        SIBLING_EXE, 'C:\\Users\\Ana\\R&D (2026)']


def test_not_installed_is_still_none():
    kiro_ide._cache = {'installed': False, 'launcher': None, 'command': []}
    assert kiro_ide.launch_command('/Users/ana/shop') is None
