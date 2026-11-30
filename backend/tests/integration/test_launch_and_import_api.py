# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""API regressions for the routes that start a program or adopt a folder.

Open in Kiro IDE, Ask (kiro-cli through the WSL recipe as well as directly),
the Kiro sign-in check, and project import/analysis, driven through the Flask
test client with a temporary home, projects folder and catalog. No program
is started: ``Popen``/``run`` are replaced by recorders, and kiro-cli by a
fake that prints a fixed answer. Folder names are ordinary names with
spaces and punctuation.
"""

import io
import json
from pathlib import Path

import pytest

import export_service
import kiro_cli
import kiro_ide
import project_catalog
import project_service


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A temporary home, so nothing reads the real ~/.kiro."""
    home = tmp_path / 'home'
    (home / '.kiro').mkdir(parents=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('KIRO_HOME', str(home / '.kiro'))
    return home


@pytest.fixture
def roots(tmp_path, monkeypatch, home):
    """Temporary projects and data folders for the import and IDE routes."""
    data = tmp_path / 'App Data'
    projects = data / 'projects'
    projects.mkdir(parents=True)
    monkeypatch.setattr(project_service, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(project_service, 'DATA_DIR', data)
    monkeypatch.setattr(export_service, 'PROJECTS_DIR', projects)
    return {'data': data, 'projects': projects}


@pytest.fixture(autouse=True)
def _reset_ide_cache():
    kiro_ide._cache = None
    yield
    kiro_ide._cache = None


class Recorder:
    """Stands in for ``subprocess.Popen`` and records each launch."""

    def __init__(self):
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append({'args': list(args), **kwargs})
        return self


def _frontend_folder(parent: Path, name: str) -> Path:
    folder = parent / name
    folder.mkdir(parents=True)
    (folder / 'package.json').write_text(json.dumps({'name': 'shop', 'scripts': {'dev': 'vite'}}),
                                         encoding='utf-8')
    return folder


def _register(state, project_id: str, path: Path, **extra) -> None:
    state.set_project(project_id, {'id': project_id, 'name': project_id, 'path': str(path),
                                   'status': 'built', **extra})


# ---------------------------------------------------------------------------
# Open in Kiro IDE
# ---------------------------------------------------------------------------

class TestOpenInKiro:
    @pytest.mark.parametrize('launcher', [['/usr/local/bin/kiro'], ['open', '-a', '/Applications/Kiro.app']])
    def test_opens_the_registered_folder_as_one_argument(self, client, fresh_app_state, roots,
                                                         tmp_path, monkeypatch, launcher):
        folder = tmp_path / 'My Projects' / "Ana's Shop (v2)"
        folder.mkdir(parents=True)
        _register(fresh_app_state, 'anas-shop', folder)
        kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': launcher}
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        r = client.post('/api/projects/anas-shop/open-in-kiro')

        assert r.status_code == 200
        assert r.get_json() == {'status': 'ok', 'path': str(folder.resolve())}
        assert len(popen.calls) == 1
        assert popen.calls[0]['args'] == [*launcher, str(folder.resolve())]
        assert popen.calls[0]['shell'] is False

    def test_opens_a_linked_import_at_its_source_folder(self, client, fresh_app_state, roots,
                                                        tmp_path, monkeypatch):
        source = _frontend_folder(tmp_path / 'Work Folder', 'R&D Shop')
        r = client.post('/api/projects/import', json={'path': str(source), 'name': 'RnD Shop', 'copy': False})
        assert r.status_code == 200, r.get_json()
        project_id = r.get_json()['project_id']
        kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': ['/usr/local/bin/kiro']}
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        r = client.post(f'/api/projects/{project_id}/open-in-kiro')

        assert r.status_code == 200
        assert popen.calls[0]['args'] == ['/usr/local/bin/kiro', str(source.resolve())]

    @pytest.mark.parametrize('project_id', ['.hidden', 'other:drive'])
    def test_invalid_id_is_refused_before_any_launch(self, client, roots, monkeypatch, project_id):
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        r = client.post(f'/api/projects/{project_id}/open-in-kiro')

        assert r.status_code == 400
        assert r.get_json() == {'error': 'Invalid project id'}
        assert popen.calls == []

    def test_unknown_project_is_404_before_any_launch(self, client, roots, monkeypatch):
        kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': ['/usr/local/bin/kiro']}
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        r = client.post('/api/projects/no-such-project/open-in-kiro')

        assert r.status_code == 404
        assert popen.calls == []

    def test_windows_batch_launcher_keeps_an_ordinary_folder(self, client, fresh_app_state, roots,
                                                             tmp_path, monkeypatch):
        folder = tmp_path / 'My Projects' / 'shop'
        folder.mkdir(parents=True)
        _register(fresh_app_state, 'shop', folder)
        launcher = 'C:\\Users\\Ana\\AppData\\Local\\Programs\\Kiro\\bin\\kiro.cmd'
        kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': [launcher]}
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        assert client.post('/api/projects/shop/open-in-kiro').status_code == 200
        assert popen.calls[0]['args'] == [launcher, str(folder.resolve())]

    def test_windows_batch_launcher_hands_a_cmd_sensitive_folder_to_kiro_exe(
            self, client, fresh_app_state, roots, tmp_path, monkeypatch):
        folder = tmp_path / 'R&D (2026)'
        folder.mkdir()
        _register(fresh_app_state, 'rnd', folder)
        local = tmp_path / 'LocalAppData'
        exe = local / 'Programs' / 'Kiro' / 'Kiro.exe'
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b'')
        monkeypatch.setenv('LOCALAPPDATA', str(local))
        kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': ['C:\\Tools\\kiro.cmd']}
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        assert client.post('/api/projects/rnd/open-in-kiro').status_code == 200
        assert popen.calls[0]['args'] == [str(exe), str(folder.resolve())]

    def test_windows_batch_launcher_without_kiro_exe_is_an_actionable_409(
            self, client, fresh_app_state, roots, tmp_path, monkeypatch):
        folder = tmp_path / 'R&D (2026)'
        folder.mkdir()
        _register(fresh_app_state, 'rnd', folder)
        monkeypatch.delenv('LOCALAPPDATA', raising=False)
        kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': ['C:\\Tools\\kiro.cmd']}
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        r = client.post('/api/projects/rnd/open-in-kiro')

        assert r.status_code == 409
        body = r.get_json()
        # Installed: the renderer keeps the button and shows the message.
        assert body['installed'] is True
        assert 'Open Folder' in body['error']
        assert popen.calls == []

    def test_not_installed_is_409_before_any_launch(self, client, fresh_app_state, roots, tmp_path, monkeypatch):
        folder = tmp_path / 'shop'
        folder.mkdir()
        _register(fresh_app_state, 'shop', folder)
        kiro_ide._cache = {'installed': False, 'launcher': None, 'command': []}
        popen = Recorder()
        monkeypatch.setattr(export_service.subprocess, 'Popen', popen)

        r = client.post('/api/projects/shop/open-in-kiro')

        assert r.status_code == 409
        assert r.get_json()['installed'] is False
        assert popen.calls == []


# ---------------------------------------------------------------------------
# Ask through a fake kiro-cli
# ---------------------------------------------------------------------------

class FakeKiroProcess:
    """A finished kiro-cli run: records argv, cwd and the prompt on stdin."""

    runs: list = []

    def __init__(self, args, **kwargs):
        stdin = kwargs.get('stdin')
        FakeKiroProcess.runs.append({
            'args': list(args), 'cwd': kwargs.get('cwd'), 'shell': kwargs.get('shell'),
            'stdin': stdin.read() if stdin is not None else None,
        })
        self.stdout = io.StringIO('The header text lives in src/App.tsx.\n')
        self.returncode = 0

    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0


@pytest.fixture
def fake_kiro(monkeypatch, home):
    FakeKiroProcess.runs = []
    monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/opt/kiro tools/kiro-cli')
    monkeypatch.setattr(kiro_cli.subprocess, 'Popen', FakeKiroProcess)
    return FakeKiroProcess.runs


QUESTION = "Where is the 'Sale 50% off' banner?"


def _events(response) -> list[dict]:
    return [json.loads(line[len('data: '):]) for line in response.get_data(as_text=True).splitlines()
            if line.startswith('data: ')]


class TestAskThroughKiroCli:
    @pytest.fixture
    def project(self, fresh_app_state, tmp_path):
        folder = tmp_path / 'My Projects' / "Ana's Shop (v2)"
        (folder / 'src').mkdir(parents=True)
        (folder / 'src' / 'App.tsx').write_text('export default function App() { return null }\n',
                                                encoding='utf-8')
        _register(fresh_app_state, 'anas-shop', folder, has_conversation=False)
        return folder

    def test_direct_run_keeps_the_prompt_on_stdin(self, client, project, fake_kiro, monkeypatch):
        monkeypatch.setattr(kiro_cli, 'USE_WSL', False)

        r = client.post('/api/projects/anas-shop/ask', json={'message': QUESTION})

        assert r.status_code == 200
        events = _events(r)
        assert events[-1] == {'status': 'complete', 'answer': 'The header text lives in src/App.tsx.'}
        assert len(fake_kiro) == 1
        run = fake_kiro[0]
        assert run['shell'] is False
        assert run['cwd'] == str(project)
        assert run['args'][:2] == ['/opt/kiro tools/kiro-cli', 'chat']
        assert '--no-interactive' in run['args']
        assert QUESTION in run['stdin']
        assert not any(QUESTION in arg for arg in run['args'])

    def test_wsl_run_passes_the_folder_as_its_own_argument(self, client, project, fake_kiro, monkeypatch):
        monkeypatch.setattr(kiro_cli, 'USE_WSL', True)

        r = client.post('/api/projects/anas-shop/ask', json={'message': QUESTION})

        assert r.status_code == 200
        assert _events(r)[-1]['status'] == 'complete'
        run = fake_kiro[0]
        args = run['args']
        assert args[:6] == ['wsl.exe', '--exec', 'bash', '-lc', kiro_cli._WSL_KIRO_SCRIPT_IN_DIR,
                            kiro_cli._WSL_SCRIPT_NAME]
        assert args[6] == kiro_cli.windows_to_wsl_path(str(project))
        assert args[7:9] == ['/opt/kiro tools/kiro-cli', 'chat']
        assert run['shell'] is False
        assert QUESTION in run['stdin']
        assert not any(QUESTION in arg for arg in args)

    def test_signed_out_is_reported_before_any_run(self, client, project, fake_kiro, monkeypatch):
        monkeypatch.setattr(kiro_cli, 'check_kiro_auth',
                            lambda: {'installed': True, 'logged_in': False, 'detail': ''})

        r = client.post('/api/projects/anas-shop/ask', json={'message': QUESTION})

        assert r.status_code == 200
        assert _events(r) == [{'error': 'Kiro CLI is not signed in', 'type': 'kiro_auth',
                               'hint': 'Run "kiro-cli login" in a terminal, then try again.'}]
        assert fake_kiro == []

    def test_unknown_project_and_empty_question_are_refused_before_any_run(self, client, project, fake_kiro):
        assert client.post('/api/projects/no-such-project/ask', json={'message': QUESTION}).status_code == 404
        r = client.post('/api/projects/anas-shop/ask', json={'message': '   '})
        assert r.status_code == 400
        assert r.get_json() == {'error': 'Message is required'}
        assert fake_kiro == []


# The real check, captured before the integration conftest signs every route in.
CHECK_KIRO_AUTH = kiro_cli.check_kiro_auth


class TestSignInCheck:
    @pytest.fixture(autouse=True)
    def _real_check(self, monkeypatch, home):
        monkeypatch.setattr(kiro_cli, 'check_kiro_auth', CHECK_KIRO_AUTH)
        kiro_cli._kiro_auth_cache.update(result=None, at=0.0)
        yield
        kiro_cli._kiro_auth_cache.update(result=None, at=0.0)

    @pytest.mark.parametrize('use_wsl', [False, True])
    def test_signed_out_cli_is_installed_but_not_signed_in(self, client, monkeypatch, use_wsl):
        seen = []

        def fake_run(cmd, **kwargs):
            seen.append({'cmd': list(cmd), **kwargs})
            return kiro_cli.subprocess.CompletedProcess(cmd, 1, stdout='', stderr='Not logged in\n')

        monkeypatch.setattr(kiro_cli, 'USE_WSL', use_wsl)
        monkeypatch.setattr(kiro_cli, 'get_kiro_bin', lambda: '/home/ana/.local/bin/kiro-cli')
        monkeypatch.setattr(kiro_cli.subprocess, 'run', fake_run)

        r = client.get('/api/kiro/auth-status')

        assert r.status_code == 200
        assert r.get_json()['installed'] is True
        assert r.get_json()['logged_in'] is False
        assert seen[0]['shell'] is False
        expected = (['wsl.exe', '--exec', 'bash', '-lc', kiro_cli._WSL_KIRO_SCRIPT, kiro_cli._WSL_SCRIPT_NAME]
                    if use_wsl else [])
        assert seen[0]['cmd'] == [*expected, '/home/ana/.local/bin/kiro-cli', 'whoami']


# ---------------------------------------------------------------------------
# Import and analysis
# ---------------------------------------------------------------------------

def _nothing_written(roots, before: set[str] | None = None) -> bool:
    """No project folder or link and no catalog record appeared."""
    entries = {p.name for p in roots['projects'].iterdir()}
    catalog = project_catalog.CATALOG_DIR
    return (entries == (before or set())
            and not (catalog.exists() and any(catalog.iterdir())))


class TestImportBoundaries:
    @pytest.mark.parametrize('copy_mode', [False, True])
    def test_imports_an_ordinary_folder(self, client, roots, tmp_path, copy_mode):
        source = _frontend_folder(tmp_path / 'My Projects', "Ana's Shop (v2)")

        r = client.post('/api/projects/import', json={'path': str(source), 'copy': copy_mode})

        assert r.status_code == 200, r.get_json()
        project_id = r.get_json()['project_id']
        record = project_catalog.get(project_id)
        assert record is not None
        adopted = roots['projects'] / project_id if copy_mode else source
        assert project_catalog.same_directory(record['dir_identity'], adopted)
        listed = client.get(f'/api/projects/{project_id}').get_json()
        assert listed['path'] == str((roots['projects'] / project_id).resolve() if copy_mode else source.resolve())

    @pytest.mark.parametrize('body, message', [
        (['/Users/ana/shop'], 'Request body must be a JSON object'),
        ({'path': ['/Users/ana/shop']}, 'Source path must be a string'),
        ({'path': '/Users/ana/shop', 'name': 7}, 'Project name must be a string'),
        ({'path': '/Users/ana/shop', 'copy': 'yes'}, 'copy must be true or false'),
        ({'path': ''}, 'Source path is required'),
    ])
    def test_invalid_parameters_are_refused_before_any_write(self, client, roots, body, message):
        r = client.post('/api/projects/import', json=body)

        assert r.status_code == 400
        assert r.get_json() == {'error': message}
        assert _nothing_written(roots)

    def test_missing_folder_is_404(self, client, roots, tmp_path):
        r = client.post('/api/projects/import', json={'path': str(tmp_path / 'Not Here')})

        assert r.status_code == 404
        assert _nothing_written(roots)

    @pytest.mark.parametrize('which', ['data', 'projects', 'parent'])
    @pytest.mark.parametrize('copy_mode', [False, True])
    def test_app_folders_cannot_be_imported(self, client, roots, which, copy_mode):
        folder = roots['data'].parent if which == 'parent' else roots[which]
        (folder / 'package.json').write_text('{"scripts": {"dev": "vite"}}', encoding='utf-8')
        before = {p.name for p in roots['projects'].iterdir()}

        r = client.post('/api/projects/import', json={'path': str(folder), 'copy': copy_mode})

        assert r.status_code == 400
        assert r.get_json() == {'error': project_service.APP_FOLDER_MESSAGE}
        assert _nothing_written(roots, before)

    def test_folder_inside_the_projects_folder_is_still_accepted(self, client, roots):
        inside = _frontend_folder(roots['projects'], 'shop')

        r = client.post('/api/projects/import', json={'path': str(inside), 'copy': True, 'name': 'Shop Copy'})

        assert r.status_code == 200, r.get_json()
        assert r.get_json()['project_id'] == 'shop-copy'

    def test_analysis_refuses_an_app_folder_before_running_kiro(self, client, roots, monkeypatch):
        monkeypatch.setattr(project_service, 'run_kiro_for_json',
                            lambda *a, **k: pytest.fail('Kiro must not run for an app folder'))
        (roots['data'] / 'package.json').write_text('{}', encoding='utf-8')

        r = client.post('/api/projects/analyze', json={'path': str(roots['data'])})

        assert r.status_code == 400
        assert r.get_json() == {'error': project_service.APP_FOLDER_MESSAGE}

    @pytest.mark.parametrize('body, message', [
        ({'path': 42}, 'Path must be a string'),
        (['/Users/ana/shop'], 'Request body must be a JSON object'),
    ])
    def test_analysis_refuses_invalid_parameters(self, client, roots, monkeypatch, body, message):
        monkeypatch.setattr(project_service, 'run_kiro_for_json',
                            lambda *a, **k: pytest.fail('Kiro must not run for an invalid request'))

        r = client.post('/api/projects/analyze', json=body)

        assert r.status_code == 400
        assert r.get_json() == {'error': message}
