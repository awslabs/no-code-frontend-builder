# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Imported-project run config: validation at the trust boundary and
containment at the spawn site.

Regression: POST /api/projects/import stored
``config`` verbatim and POST /api/projects/<id>/start turned
``config.dev_command`` / ``install_commands[].cmd`` into Popen argv with no
allowlist, so ``{"dev_command": "/bin/bash /tmp/payload.sh"}`` was code
execution as the desktop user, in a directory of the caller's choosing.
"""

import subprocess

import pytest

import process_manager
import project_service
from errors import InternalError, InvalidRequest
from state import AppState
from validation import ProjectConfigError, validate_project_config


# --- validator -------------------------------------------------------------

def _good():
    return {
        'type': 'vite',
        'framework': 'react',
        'language': 'typescript',
        'dev_command': 'npm run dev',
        'dev_cwd': '.',
        'port_arg': 'cli:--port',
        'default_port': 5173,
        'main_files': ['src/App.tsx'],
        'install_commands': [{'cmd': 'npm install', 'cwd': '.'}],
        'description': 'A vite app',
        'notes': None,
    }


def test_accepts_analysis_prompt_shape():
    clean = validate_project_config(_good())
    assert clean['dev_command'] == 'npm run dev'
    assert clean['install_commands'] == [{'cmd': 'npm install', 'cwd': '.'}]
    assert clean['port_arg'] == 'cli:--port'
    assert clean['notes'] is None


def test_fallback_detection_output_validates(tmp_path):
    (tmp_path / 'package.json').write_text('{"dependencies": {"vite": "5"}, "scripts": {"dev": "vite"}}')
    cfg = project_service.fallback_project_detection(tmp_path)
    clean = validate_project_config(cfg)
    assert clean['type'] == 'vite'
    assert clean['dev_command'] == 'npm run dev'


def test_empty_and_none_config_are_allowed():
    assert validate_project_config(None) == {}
    clean = validate_project_config({})
    assert clean['type'] == 'unknown'
    assert clean['install_commands'] == []
    assert 'dev_command' not in clean  # start_with_config applies its default


@pytest.mark.parametrize('dev_command', [
    '/bin/bash /tmp/payload.sh',          # the report's payload
    'bash -c id',
    './node_modules/.bin/evil',
    'python3 -c print(1)',
    'sh',
    '../npm run dev',
    'npm run dev; rm -rf /',
    'npm run dev && curl evil',
    'npm run dev `id`',
    'npm run dev $(id)',
    'npm run dev --prefix /tmp/other',    # re-targets npm at another tree
    'npm exec -- /bin/sh',
    'npx evil-package',
    'pnpm dlx evil',
    'yarn create evil',
    'npm --cwd /etc run dev',
    'npm -C /etc run dev',
    '',
    '   ',
    'npm ' + 'a' * 300,
])
def test_rejects_commands_that_choose_the_program(dev_command):
    cfg = _good()
    cfg['dev_command'] = dev_command
    with pytest.raises(ProjectConfigError):
        validate_project_config(cfg)


@pytest.mark.parametrize('cmd', [
    'npm install', 'npm ci', 'npm install --legacy-peer-deps',
    'pnpm install --frozen-lockfile', 'yarn install --ignore-scripts',
    'npm run dev', 'npm start', 'yarn dev', 'pnpm run dev', 'bun run dev',
    'npm run dev -- --strictPort',
    'npm --legacy-peer-deps true run dev', 'npm --legacy-peer-deps false run dev',
])
def test_accepts_ordinary_launcher_commands(cmd):
    cfg = _good()
    cfg['dev_command'] = cmd
    cfg['install_commands'] = [{'cmd': cmd, 'cwd': '.'}]
    validate_project_config(cfg)


@pytest.mark.parametrize('dev_cwd', [
    '/', '/tmp', '/etc', 'C:\\Windows', '..', '../sibling', 'a/../../b',  # nosec B108 - invalid dev_cwd values under test, not a temp path
    'a/..\\..\\b', 'ok\0', 'x' * 300,
])
def test_rejects_cwd_that_escapes_the_project(dev_cwd):
    cfg = _good()
    cfg['dev_cwd'] = dev_cwd
    with pytest.raises(ProjectConfigError):
        validate_project_config(cfg)
    cfg = _good()
    cfg['install_commands'] = [{'cmd': 'npm install', 'cwd': dev_cwd}]
    with pytest.raises(ProjectConfigError):
        validate_project_config(cfg)


def test_normalises_relative_cwd():
    cfg = _good()
    cfg['dev_cwd'] = './packages/./web/'
    assert validate_project_config(cfg)['dev_cwd'] == 'packages/web'


@pytest.mark.parametrize('port_arg', [
    'env:PATH', 'env:LD_PRELOAD', 'env:NODE_OPTIONS', 'env:lower', 'env:',
    'env:A B', 'cli:', 'cli:--port;id', 'cli:port', 'cli:---x', 'file:x', 42,
])
def test_rejects_port_arg_that_sets_arbitrary_env_or_args(port_arg):
    """The report noted `port_arg = 'env:<NAME>'` set an arbitrary environment
    variable in the child. Names are now [A-Z][A-Z0-9_]* so PATH / LD_PRELOAD /
    NODE_OPTIONS-class names cannot be targeted."""
    cfg = _good()
    cfg['port_arg'] = port_arg
    with pytest.raises(ProjectConfigError):
        validate_project_config(cfg)


def test_env_port_arg_with_uppercase_name_is_allowed():
    """``env:PORT`` is the CRA convention; ordinary names pass, and the
    spawn site only ever assigns the port number to that variable. (An
    'unknown' type keeps its validated value; known types are corrected
    below.)"""
    cfg = _good()
    cfg.update({'type': 'unknown', 'port_arg': 'env:DEV_PORT'})
    assert validate_project_config(cfg)['port_arg'] == 'env:DEV_PORT'


@pytest.mark.parametrize('type_, given, stored', [
    ('vite', None, 'cli:--port'),
    ('vite', 'env:PORT', 'env:PORT'),  # a vite.config or custom server may read PORT
    ('vite', 'cli:-p', 'cli:--port'),
    ('vite', 'cli:--port', 'cli:--port'),
    ('nextjs', None, 'cli:-p'),
    ('nextjs', 'env:VITE_PORT', 'cli:-p'),
    ('nextjs', 'cli:--port', 'cli:--port'),
    ('nextjs', 'env:PORT', 'env:PORT'),
    ('cra', None, 'env:PORT'),
    ('cra', 'cli:--port', 'env:PORT'),
    ('unknown', None, None),
    ('astro', 'cli:--port', 'cli:--port'),
])
def test_known_types_get_a_port_form_their_server_honours(type_, given, stored):
    """4.0.7: a Vite import whose analysis returned port_arg null started on
    Vite's default port while the app waited on the one it assigned, and the
    preview timed out. The analysis no longer decides how a known dev server
    takes the port."""
    cfg = _good()
    cfg.update({'type': type_, 'port_arg': given})
    assert validate_project_config(cfg)['port_arg'] == stored


def test_a_hostile_port_arg_is_refused_before_it_is_corrected():
    cfg = _good()
    cfg['port_arg'] = 'env:NODE_OPTIONS'
    with pytest.raises(ProjectConfigError):
        validate_project_config(cfg)


@pytest.mark.parametrize('bad', [
    'not a dict', ['list'], 42,
    {'type': 'express'}, {'type': 'flask'}, {'type': '../x'},
    {'install_commands': 'npm install'},
    {'install_commands': ['npm install']},
    {'install_commands': [{'cmd': 'npm install'}] * 9},
])
def test_rejects_malformed_shapes(bad):
    with pytest.raises(ProjectConfigError):
        validate_project_config(bad)


def test_unknown_keys_are_dropped_not_stored():
    cfg = _good()
    cfg['env'] = {'LD_PRELOAD': '/tmp/x.so'}  # nosec B108 - attack payload for the unknown-key-dropping test
    cfg['shell'] = True
    cfg['__proto__'] = {}
    clean = validate_project_config(cfg)
    assert 'env' not in clean and 'shell' not in clean and '__proto__' not in clean


# --- import route / service ------------------------------------------------

def test_import_rejects_hostile_config_before_touching_disk(tmp_path, monkeypatch):
    src = tmp_path / 'src-app'
    src.mkdir()
    (src / 'package.json').write_text('{}')
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    state = AppState()

    with pytest.raises(InvalidRequest):
        project_service.import_project({
            'path': str(src), 'copy': True,
            'config': {'dev_command': '/bin/bash /tmp/payload.sh'},
        }, state)

    assert list(projects.iterdir()) == []
    assert state.projects == {}


def test_import_stores_the_sanitized_config(tmp_path, monkeypatch):
    src = tmp_path / 'src-app'
    src.mkdir()
    (src / 'package.json').write_text('{}')
    projects = tmp_path / 'projects'
    projects.mkdir()
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    state = AppState()
    cfg = _good()
    cfg['surprise'] = 'dropped'

    result = project_service.import_project({'path': str(src), 'copy': True, 'config': cfg}, state)

    project = state.get_project(result['project_id'])
    assert project is not None
    stored = project['config']
    assert 'surprise' not in stored
    assert stored['dev_command'] == 'npm run dev'


# --- spawn site -------------------------------------------------------------

class _Spy:
    def __init__(self):
        self.popen_calls = []
        self.run_calls = []

    def popen(self, argv, **kwargs):
        self.popen_calls.append((argv, kwargs))

        class P:
            pid = 4242

            def poll(self):
                return None
        return P()

    def run(self, argv, **kwargs):
        self.run_calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)


@pytest.fixture
def spy(monkeypatch):
    s = _Spy()
    monkeypatch.setattr(process_manager.subprocess, 'Popen', s.popen)
    monkeypatch.setattr(process_manager.subprocess, 'run', s.run)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/fake/bin/npm')
    monkeypatch.setattr(process_manager.shutil, 'which', lambda name: f'/fake/bin/{name}')
    monkeypatch.setattr(process_manager.time, 'sleep', lambda _s: None)
    # These tests pin argv/cwd/env; readiness has its own tests.
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')
    return s


def test_start_with_config_resolves_launcher_and_contains_cwd(tmp_path, spy):
    (tmp_path / 'web').mkdir()
    project = {'id': 'p', 'dev_process': None}
    cfg = _good()
    cfg.update({'dev_cwd': 'web', 'install_commands': [{'cmd': 'pnpm install', 'cwd': 'web'}]})

    process_manager.start_with_config('p', tmp_path, cfg, project, AppState())

    (install_argv, install_kw), = spy.run_calls
    assert install_argv[0] == '/fake/bin/pnpm'
    assert install_kw['cwd'] == str(tmp_path / 'web')
    (dev_argv, dev_kw), = spy.popen_calls
    assert dev_argv[0] == '/fake/bin/npm'           # argv[0] is never the stored string
    assert dev_argv[1:4] == ['run', 'dev', '--']
    assert dev_kw['cwd'] == str(tmp_path / 'web')
    assert '--host' in dev_argv and dev_argv[dev_argv.index('--host') + 1] == '127.0.0.1'


def test_start_with_config_refuses_stale_hostile_registry_entry(tmp_path, spy):
    """A registry entry written before validation existed must not execute."""
    project = {'id': 'p', 'dev_process': None}
    with pytest.raises(InternalError):
        process_manager.start_with_config(
            'p', tmp_path, {'dev_command': '/bin/bash /tmp/payload.sh'}, project, AppState())
    assert spy.popen_calls == [] and spy.run_calls == []


def test_start_with_config_refuses_symlinked_cwd_outside_project(tmp_path, spy):
    """The validator is lexical; the spawn site resolves. A symlink inside the
    project that points outside must still be refused."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    project_root = tmp_path / 'proj'
    project_root.mkdir()
    (project_root / 'web').symlink_to(outside)
    cfg = _good()
    cfg['dev_cwd'] = 'web'
    cfg['install_commands'] = []

    with pytest.raises(InternalError):
        process_manager.start_with_config('p', project_root, cfg, {'id': 'p', 'dev_process': None}, AppState())
    assert spy.popen_calls == []


@pytest.mark.parametrize('port_arg', [None, 'env:PORT', 'cli:-p'])
def test_start_with_config_gives_vite_the_assigned_port_whatever_the_stored_port_arg(tmp_path, spy, port_arg):
    """A config stored by 4.0.7 with a port_arg Vite ignores is corrected at
    the spawn site, so the preview listens where the app waits."""
    cfg = _good()
    cfg.update({'port_arg': port_arg, 'install_commands': []})

    result = process_manager.start_with_config('p', tmp_path, cfg, {'id': 'p', 'dev_process': None}, AppState())

    (argv, kw), = spy.popen_calls
    assert argv[-5:] == ['--port', str(result['port']), '--strictPort', '--host', '127.0.0.1'], argv
    assert argv.count('--port') == 1 and '-p' not in argv
    if port_arg == 'env:PORT':
        # 4.0.7 started a custom server or a vite.config that reads PORT this
        # way; it still gets the port there too.
        assert kw['env']['PORT'] == str(result['port'])
    else:
        assert 'PORT' not in kw['env'] or kw['env']['PORT'] != str(result['port'])


def test_start_with_config_env_port_sets_only_the_port(tmp_path, spy):
    cfg = _good()
    cfg.update({'type': 'cra', 'dev_command': 'npm start', 'port_arg': 'env:PORT', 'install_commands': []})

    process_manager.start_with_config('p', tmp_path, cfg, {'id': 'p', 'dev_process': None}, AppState())

    (_argv, kw), = spy.popen_calls
    assert kw['env']['PORT'].isdigit()
    # react-scripts listens on every interface unless HOST names one.
    assert kw['env']['HOST'] == '127.0.0.1'


@pytest.mark.parametrize('dev_command, before_port', [
    ('npm run dev', ['run', 'dev', '--', '-p']),
    ('npm --legacy-peer-deps true run dev', ['--legacy-peer-deps', 'true', 'run', 'dev', '--', '-p']),
    ('pnpm dev', ['dev', '-p']),
    ('pnpm --legacy-peer-deps true run dev', ['--legacy-peer-deps', 'true', 'run', 'dev', '-p']),
    ('yarn dev', ['dev', '-p']),
    ('bun run dev', ['run', 'dev', '-p']),
], ids=['npm', 'npm-option-value', 'pnpm', 'pnpm-option-value', 'yarn', 'bun'])
def test_start_with_config_binds_a_nextjs_import_to_loopback(tmp_path, spy, dev_command, before_port):
    """next dev without -H listens like Node's listen(port): one dual-stack
    socket on '::', on every interface. lsof shows it as one IPv6 wildcard,
    which proves ::1 only, so its 127.0.0.1 answer was never the preview's
    and the import never previewed. A Next.js import is bound to 127.0.0.1,
    as a Vite one is with --host."""
    cfg = _good()
    cfg.update({'type': 'nextjs', 'dev_command': dev_command, 'port_arg': 'cli:-p', 'install_commands': []})

    process_manager.start_with_config('p', tmp_path, cfg, {'id': 'p', 'dev_process': None}, AppState())

    (argv, _kw), = spy.popen_calls
    assert argv[1:1 + len(before_port)] == before_port, argv
    assert argv[1 + len(before_port)].isdigit(), argv
    assert argv[2 + len(before_port):] == ['-H', '127.0.0.1'], argv


@pytest.mark.parametrize('overrides', [
    {},  # Vite: --strictPort --host 127.0.0.1, as before
    {'type': 'cra', 'dev_command': 'npm start', 'port_arg': 'env:PORT'},
    {'type': 'unknown', 'port_arg': 'cli:--port'},
], ids=['vite', 'cra', 'unknown'])
def test_start_with_config_gives_the_host_flag_to_nextjs_only(tmp_path, spy, overrides):
    """Control: other import types get no -H, which their CLIs may not take."""
    cfg = _good()
    cfg.update({'install_commands': [], **overrides})

    process_manager.start_with_config('p', tmp_path, cfg, {'id': 'p', 'dev_process': None}, AppState())

    (argv, _kw), = spy.popen_calls
    assert '-H' not in argv, argv
    if not overrides:
        assert argv[-3:] == ['--strictPort', '--host', '127.0.0.1'], argv
