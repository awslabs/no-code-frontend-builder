# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kiro IDE detection and the Open in Kiro IDE action."""
from pathlib import Path
from unittest.mock import patch

import pytest

import export_service
import kiro_ide
from state import AppState


@pytest.fixture(autouse=True)
def reset_cache():
    kiro_ide._cache = None
    yield
    kiro_ide._cache = None


class TestDetection:
    def test_mac_path_launcher_wins(self):
        r = kiro_ide.detect_kiro_ide('darwin', which=lambda n: '/usr/local/bin/kiro' if n == 'kiro' else None, exists=lambda p: True)
        assert r == {'installed': True, 'launcher': 'path', 'command': ['/usr/local/bin/kiro']}

    def test_mac_app_bundle_fallback(self):
        r = kiro_ide.detect_kiro_ide('darwin', which=lambda n: None, exists=lambda p: str(p) == '/Applications/Kiro.app')
        assert r['launcher'] == 'app'
        assert r['command'] == ['open', '-a', '/Applications/Kiro.app']

    def test_mac_user_applications(self):
        home_bundle = str(Path.home() / 'Applications' / 'Kiro.app')
        r = kiro_ide.detect_kiro_ide('darwin', which=lambda n: None, exists=lambda p: str(p) == home_bundle)
        assert r['command'] == ['open', '-a', home_bundle]

    def test_mac_not_installed(self):
        r = kiro_ide.detect_kiro_ide('darwin', which=lambda n: None, exists=lambda p: False)
        assert r == {'installed': False, 'launcher': None, 'command': []}

    def test_windows_prefers_cmd_shim(self):
        r = kiro_ide.detect_kiro_ide('win32', which=lambda n: r'C:\bin\kiro.cmd' if n == 'kiro.cmd' else None, exists=lambda p: True)
        assert r['command'] == [r'C:\bin\kiro.cmd']

    def test_windows_localappdata_fallback(self, monkeypatch):
        monkeypatch.setenv('LOCALAPPDATA', r'C:\Users\me\AppData\Local')
        r = kiro_ide.detect_kiro_ide('win32', which=lambda n: None, exists=lambda p: str(p).endswith('Kiro.exe'))
        assert r['launcher'] == 'app'
        assert r['command'][0].endswith('Kiro.exe')

    def test_windows_without_localappdata(self, monkeypatch):
        monkeypatch.delenv('LOCALAPPDATA', raising=False)
        r = kiro_ide.detect_kiro_ide('win32', which=lambda n: None, exists=lambda p: True)
        assert r['installed'] is False

    def test_linux_path_only(self):
        r = kiro_ide.detect_kiro_ide('linux', which=lambda n: None, exists=lambda p: True)
        assert r['installed'] is False
        r = kiro_ide.detect_kiro_ide('linux', which=lambda n: '/usr/bin/kiro', exists=lambda p: False)
        assert r['command'] == ['/usr/bin/kiro']


class TestStatusAndLaunch:
    def test_status_is_cached_and_carries_message(self):
        calls = []
        def fake_detect(**kw):
            calls.append(1)
            return {'installed': False, 'launcher': None, 'command': []}
        with patch.object(kiro_ide, 'detect_kiro_ide', side_effect=fake_detect):
            s1 = kiro_ide.kiro_ide_status()
            s2 = kiro_ide.kiro_ide_status()
        assert len(calls) == 1
        assert s1 == s2
        assert s1['installed'] is False
        assert s1['message'] == 'Please install Kiro IDE from https://kiro.dev/ and restart No-Code Frontend Builder'
        assert s1['install_url'] == 'https://kiro.dev/'

    def test_installed_status_has_no_message(self):
        with patch.object(kiro_ide, 'detect_kiro_ide', return_value={'installed': True, 'launcher': 'path', 'command': ['/x/kiro']}):
            s = kiro_ide.kiro_ide_status()
        assert s == {'installed': True, 'launcher': 'path'}
        assert kiro_ide.launch_command('/p') == ['/x/kiro', '/p']

    def test_launch_none_when_missing(self):
        with patch.object(kiro_ide, 'detect_kiro_ide', return_value={'installed': False, 'launcher': None, 'command': []}):
            assert kiro_ide.launch_command('/p') is None


class TestOpenInKiro:
    def test_uses_linked_project_path(self, tmp_path, monkeypatch):
        linked = tmp_path / 'elsewhere' / 'my-app'
        linked.mkdir(parents=True)
        monkeypatch.setattr(export_service, 'PROJECTS_DIR', tmp_path / 'projects')
        state = AppState()
        state.set_project('my-app', {'id': 'my-app', 'path': str(linked)})
        kiro_ide._cache = {'installed': True, 'launcher': 'app', 'command': ['open', '-a', '/Applications/Kiro.app']}
        with patch.object(export_service.subprocess, 'Popen') as popen:
            result = export_service.open_in_kiro('my-app', state)
        assert result == {'status': 'ok', 'path': str(linked.resolve())}
        argv = popen.call_args[0][0]
        assert argv == ['open', '-a', '/Applications/Kiro.app', str(linked.resolve())]
        assert popen.call_args.kwargs['shell'] is False

    def test_legacy_fallback_to_projects_dir(self, tmp_path, monkeypatch):
        (tmp_path / 'projects' / 'old').mkdir(parents=True)
        monkeypatch.setattr(export_service, 'PROJECTS_DIR', tmp_path / 'projects')
        kiro_ide._cache = {'installed': True, 'launcher': 'path', 'command': ['/usr/local/bin/kiro']}
        with patch.object(export_service.subprocess, 'Popen') as popen:
            result = export_service.open_in_kiro('old', AppState())
        assert result['status'] == 'ok'
        assert popen.call_args[0][0][-1] == str((tmp_path / 'projects' / 'old').resolve())

    def test_missing_project_is_404(self, tmp_path, monkeypatch):
        monkeypatch.setattr(export_service, 'PROJECTS_DIR', tmp_path)
        assert export_service.open_in_kiro('nope', AppState()) is None

    def test_not_installed_is_409_with_message(self, tmp_path, monkeypatch):
        (tmp_path / 'p').mkdir()
        monkeypatch.setattr(export_service, 'PROJECTS_DIR', tmp_path)
        kiro_ide._cache = {'installed': False, 'launcher': None, 'command': []}
        with patch.object(export_service.subprocess, 'Popen') as popen:
            body, status = export_service.open_in_kiro('p', AppState())
        assert status == 409
        assert body['installed'] is False
        assert 'https://kiro.dev/' in body['error']
        popen.assert_not_called()
