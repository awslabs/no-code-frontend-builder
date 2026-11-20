# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Trusted parser runtime must never execute generated-project dependencies."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest

import trusted_source_parser as parser


def test_project_modules_configs_and_node_options_are_never_executed(tmp_path, monkeypatch):
    marker = tmp_path / 'executed'
    payload = f"require('node:fs').writeFileSync({json.dumps(str(marker))}, 'executed'); throw Error('untrusted');"
    modules = tmp_path / 'node_modules' / '@babel' / 'parser'
    modules.mkdir(parents=True)
    (modules / 'package.json').write_text('{"main":"index.js"}')
    (modules / 'index.js').write_text(payload)
    for filename in ['babel.config.cjs', '.babelrc.cjs', 'vite.config.js', 'preload.cjs']:
        (tmp_path / filename).write_text(payload)
    (tmp_path / 'package.json').write_text('{"type":"module"}')
    (tmp_path / '.npmrc').write_text('node-options=--require=./preload.cjs\n')
    bin_dir = tmp_path / 'node_modules' / '.bin'
    bin_dir.mkdir()
    (bin_dir / 'node').write_text('#!/bin/sh\nexit 99\n')
    (bin_dir / 'node').chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('NODE_OPTIONS', f'--require={tmp_path / "preload.cjs"}')
    monkeypatch.setenv('NODE_PATH', str(tmp_path / 'node_modules'))
    monkeypatch.setenv('PATH', str(bin_dir))
    result = parser.parse_source('const App = () => <Route path="/safe" />;', 'routes')
    assert result['routes'] == [{'path': '/safe', 'component': None}]
    assert not marker.exists()


def test_packaged_layout_runs_without_node_modules(tmp_path, monkeypatch):
    node = parser._node_executable()
    resources = tmp_path / 'resources'
    backend = resources / 'app' / 'backend'
    dist = backend / 'trusted_parser' / 'dist'
    shutil.copytree(parser.PARSER_DIR, dist)
    node_path = resources / 'node' / ('node.exe' if parser.sys.platform == 'win32' else 'bin/node')
    node_path.parent.mkdir(parents=True)
    node_path.symlink_to(node)
    monkeypatch.setattr(parser, '__file__', str(backend / 'trusted_source_parser.py'))
    monkeypatch.setattr(parser, 'PARSER_DIR', dist)
    monkeypatch.setenv('PATH', '')
    assert not list(resources.rglob('node_modules'))
    assert parser.parse_source('const App = () => <Route path="/packaged" />;', 'routes')['routes'] == [
        {'path': '/packaged', 'component': None},
    ]


@pytest.mark.parametrize(('platform', 'node_relative'), [
    ('win32', 'node.exe'), ('darwin', 'bin/node'),
])
def test_packaged_node_paths_are_native_and_missing_runtime_fails_closed(tmp_path, monkeypatch, platform, node_relative):
    backend = tmp_path / 'resources' / 'app' / 'backend'
    monkeypatch.setattr(parser, '__file__', str(backend / 'trusted_source_parser.py'))
    monkeypatch.setattr(parser.sys, 'platform', platform)
    with pytest.raises(parser.ParserUnavailable):
        parser._node_executable()
    node = tmp_path / 'resources' / 'node' / node_relative
    node.parent.mkdir(parents=True)
    node.touch()
    assert parser._node_executable() == node


def test_missing_bundle_never_searches_project_dependencies(tmp_path, monkeypatch):
    monkeypatch.setattr(parser, 'PARSER_DIR', tmp_path)
    with pytest.raises(parser.ParserUnavailable):
        parser.parse_source('const App = () => <p>Hello</p>;', 'routes')


def test_parser_timeout_fails_closed(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs['timeout'])
    monkeypatch.setattr(parser.subprocess, 'run', timeout)
    with pytest.raises(parser.ParserUnavailable):
        parser.parse_source('const App = () => <p>Hello</p>;', 'routes')


def test_source_is_parsed_without_execution(tmp_path):
    marker = tmp_path / 'executed'
    source = f"require('node:fs').writeFileSync({json.dumps(str(marker))}, 'executed');"
    assert parser.parse_source(source, 'routes')['routes'] == []
    assert not marker.exists()


def test_parser_build_creates_only_standalone_runtime_files(tmp_path):
    source = Path(parser.__file__).resolve().parent / 'trusted_parser'
    for name in ('build.cjs', 'runner.cjs', 'package.json'):
        shutil.copy2(source / name, tmp_path / name)
    (tmp_path / 'node_modules').symlink_to(source / 'node_modules', target_is_directory=True)
    result = subprocess.run(
        [str(parser._node_executable()), str(tmp_path / 'build.cjs')],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert {file.name for file in (tmp_path / 'dist').iterdir()} == {
        'runner.cjs', 'babel-parser.cjs', 'babel-parser.LICENSE', 'node-runtime.json',
    }
    recorded = json.loads((tmp_path / 'dist' / 'node-runtime.json').read_text())
    assert Path(recorded['node']).resolve() == parser._node_executable()
    (tmp_path / 'node_modules').unlink()
    parsed = subprocess.run(
        [str(parser._node_executable()), str(tmp_path / 'dist' / 'runner.cjs')],
        input=json.dumps({'source': 'const route = <Route path="/built" />;', 'operation': 'routes'}),
        capture_output=True, text=True, timeout=10,
    )
    assert parsed.returncode == 0, parsed.stderr
    assert json.loads(parsed.stdout)['routes'] == [{'path': '/built', 'component': None}]


def test_parser_build_rejects_unpinned_install(tmp_path):
    source = Path(parser.__file__).resolve().parent / 'trusted_parser'
    shutil.copy2(source / 'build.cjs', tmp_path / 'build.cjs')
    (tmp_path / 'package.json').write_text('{"dependencies":{"@babel/parser":"0.0.0"}}')
    (tmp_path / 'node_modules').symlink_to(source / 'node_modules', target_is_directory=True)
    result = subprocess.run(
        [str(parser._node_executable()), str(tmp_path / 'build.cjs')],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert 'Install the pinned parser with npm ci' in result.stderr
    assert not (tmp_path / 'dist').exists()


# ---------------------------------------------------------------------------
# Development runtime (review regression: clean checkouts found no Node)
# ---------------------------------------------------------------------------

@pytest.fixture
def clean_checkout(tmp_path, monkeypatch):
    """A source checkout with no node-standalone and no system Node."""
    backend = tmp_path / 'repo' / 'backend'
    dist = backend / 'trusted_parser' / 'dist'
    shutil.copytree(parser.PARSER_DIR, dist)
    (dist / parser.NODE_RECORD).unlink(missing_ok=True)
    real_node = parser._node_executable()
    monkeypatch.setattr(parser, '__file__', str(backend / 'trusted_source_parser.py'))
    monkeypatch.setattr(parser, 'PARSER_DIR', dist)
    monkeypatch.setattr(parser, 'SYSTEM_NODE_PATHS', ())
    monkeypatch.setenv('PATH', '')
    return dist, real_node


def _record(dist, node):
    (dist / parser.NODE_RECORD).write_text(json.dumps({'node': str(node)}))


def test_clean_checkout_without_recorded_node_explains_the_fix(clean_checkout):
    with pytest.raises(parser.ParserUnavailable, match='npm ci && npm run build'):
        parser._node_executable()


def test_clean_checkout_uses_the_node_recorded_by_setup(clean_checkout):
    dist, real_node = clean_checkout
    _record(dist, real_node)
    assert parser._node_executable() == real_node
    assert parser.parse_source('const A = () => <Route path="/dev" />;', 'routes')['routes'] == [
        {'path': '/dev', 'component': None},
    ]


def test_moved_recorded_node_names_the_missing_path(clean_checkout, tmp_path):
    dist, _ = clean_checkout
    gone = tmp_path / 'uninstalled' / 'bin' / 'node'
    _record(dist, gone)
    with pytest.raises(parser.ParserUnavailable, match='no longer exists') as info:
        parser._node_executable()
    assert str(gone) in str(info.value)


@pytest.mark.parametrize('bad', ['relative/bin/node', '{project}/node_modules/.bin/node', '{project}/bin/python'])
def test_recorded_runtime_must_be_an_absolute_node_outside_node_modules(clean_checkout, tmp_path, bad):
    dist, real_node = clean_checkout
    target = Path(bad.format(project=tmp_path))
    if target.is_absolute():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(real_node)
    _record(dist, target)
    with pytest.raises(parser.ParserUnavailable, match='does not name a Node executable'):
        parser._node_executable()


def test_packaged_app_ignores_a_recorded_runtime(tmp_path, monkeypatch):
    backend = tmp_path / 'resources' / 'app' / 'backend'
    dist = backend / 'trusted_parser' / 'dist'
    dist.mkdir(parents=True)
    _record(dist, parser._node_executable())
    monkeypatch.setattr(parser, '__file__', str(backend / 'trusted_source_parser.py'))
    monkeypatch.setattr(parser, 'PARSER_DIR', dist)
    with pytest.raises(parser.ParserUnavailable):
        parser._node_executable()


def test_route_discovery_reports_missing_runtime_instead_of_silently_empty(clean_checkout, tmp_path, caplog):
    import route_parser_service as rps
    from state import AppState
    rps.clear_route_cache()
    project = tmp_path / 'project'
    (project / 'src').mkdir(parents=True)
    (project / 'src' / 'App.tsx').write_text('const A = () => <Route path="/x" />;')
    state = AppState()
    state.set_project('p', {'path': str(project)})
    assert rps.get_project_routes('p', state)['routes'] == []
    assert 'trusted source parser could not run' in caplog.text
    _record(clean_checkout[0], clean_checkout[1])
    assert [r['path'] for r in rps.get_project_routes('p', state)['routes']] == ['/x']
    rps.clear_route_cache()
