# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the read-only code view service."""

from pathlib import Path

import pytest

import code_view_service as cvs
import project_files
from errors import InvalidRequest, NotFound
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src' / 'pages').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default function App() { return <div/> }\n')
    (root / 'src' / 'pages' / 'Home.tsx').write_text('export default function Home() { return <h1>Hi</h1> }\n')
    (root / 'src' / 'index.css').write_text('body { margin: 0 }\n')
    (root / 'data').mkdir()
    (root / 'data' / 'example.json').write_text('[{"id": 1}]')
    (root / 'public').mkdir()
    (root / 'public' / 'logo.png').write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(range(256)) * 4)
    (root / 'package.json').write_text('{"name": "x"}')
    (root / 'package-lock.json').write_text('{"lockfileVersion": 3}')
    (root / 'DOCUMENTATION.md').write_text('# Docs\n')
    (root / 'index.html').write_text('<!doctype html>\n')
    (root / 'vite.config.ts').write_text('export default {}\n')
    # The ncfb-* preview plugins are our tooling riding along in the user's
    # project; they must not appear in the code view even though they sit in
    # the root next to legitimate project files.
    (root / 'ncfb-inspector.mjs').write_text('// plugin\n')
    (root / 'ncfb-inspector.d.mts').write_text('export {}\n')
    (root / 'ncfb-a11y.client.js').write_text('// client\n')
    (root / 'node_modules' / 'react').mkdir(parents=True)
    (root / 'node_modules' / 'react' / 'index.js').write_text('nope')
    (root / '.history' / 'x').mkdir(parents=True)
    (root / '.history' / 'x' / 'metadata.json').write_text('{}')
    (root / 'ncfb').mkdir()
    (root / 'ncfb' / 'project.json').write_text('{}')
    (root / 'screenshots').mkdir()
    (root / 'screenshots' / 'shot.png').write_bytes(b'\x89PNG')
    (root / 'big.txt').write_text('x' * (cvs.MAX_FILE_BYTES + 1))
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(root: Path) -> AppState:
    s = AppState()
    s.set_project('proj', {'id': 'proj', 'path': str(root)})
    return s


def _flatten(tree):
    for n in tree:
        yield n['path']
        if n['type'] == 'dir':
            yield from _flatten(n['children'])


def test_tree_shows_src_data_and_root_files(project):
    res = cvs.list_project_files('proj', _state(project))
    paths = set(_flatten(res['tree']))
    assert {'src', 'src/App.tsx', 'src/pages', 'src/pages/Home.tsx', 'src/index.css', 'data/example.json'} <= paths
    # Root files a prototype author may legitimately want to read are listed.
    assert {'package.json', 'DOCUMENTATION.md', 'index.html', 'vite.config.ts'} <= paths
    # Excluded directories still never appear.
    assert not any(p.startswith(('node_modules', '.history', 'ncfb', 'screenshots')) for p in paths)
    assert res['dirs'] == ['src', 'data']


def test_tree_hides_ncfb_plugin_files_in_root(project):
    """The ncfb-* preview plugins are app-internal tooling, not the user's code."""
    res = cvs.list_project_files('proj', _state(project))
    paths = set(_flatten(res['tree']))
    assert not any(p.startswith('ncfb-') for p in paths), f'ncfb-* leaked into the tree: {sorted(paths)}'
    # Specifically each plugin extension we ship.
    assert 'ncfb-inspector.mjs' not in paths
    assert 'ncfb-inspector.d.mts' not in paths
    assert 'ncfb-a11y.client.js' not in paths


def test_tree_hides_lock_files_but_keeps_other_root_files(project):
    """Lock files are generated noise; package.json next to them is not."""
    res = cvs.list_project_files('proj', _state(project))
    paths = set(_flatten(res['tree']))
    assert 'package-lock.json' not in paths
    assert 'package.json' in paths


def test_tree_still_excludes_non_source_directories(project):
    """Only src/ and data/ are walked as directories; public/ is not source."""
    res = cvs.list_project_files('proj', _state(project))
    paths = set(_flatten(res['tree']))
    assert 'public' not in paths
    assert 'public/logo.png' not in paths


def test_tree_ordering(project):
    res = cvs.list_project_files('proj', _state(project))
    top = [n['name'] for n in res['tree']]
    # Directories sort before files, each alphabetically.
    assert top[:2] == ['data', 'src']
    assert all(n['type'] == 'file' for n in res['tree'][2:])
    assert [n['name'] for n in res['tree'][2:]] == sorted((n['name'] for n in res['tree'][2:]), key=str.lower)
    home = next(n for n in res['tree'] if n['name'] == 'src')['children'][0]
    assert home['type'] == 'dir' and home['name'] == 'pages'
    files = [n['name'] for n in next(n for n in res['tree'] if n['name'] == 'src')['children'] if n['type'] == 'file']
    assert files == sorted(files, key=str.lower)


def test_get_file_content_and_language(project):
    res = cvs.get_project_file('proj', 'src/pages/Home.tsx', _state(project))
    assert res['language'] == 'tsx' and 'Hello' not in res['content'] and '<h1>Hi</h1>' in res['content']
    assert res['truncated'] is False
    assert cvs.get_project_file('proj', 'data/example.json', _state(project))['language'] == 'json'
    assert cvs.get_project_file('proj', 'src/index.css', _state(project))['language'] == 'css'


def test_get_file_binary_and_size_placeholders(project):
    b = cvs.get_project_file('proj', 'public/logo.png', _state(project))
    assert b['content'] is None and b['truncated'] and b['language'] == 'binary'
    big = cvs.get_project_file('proj', 'big.txt', _state(project))
    assert big['content'] is None and big['truncated'] and 'larger' in big['reason']


@pytest.mark.parametrize('bad', ['../etc/passwd', 'src/../../x', 'node_modules/react/index.js', '.history/x/metadata.json', 'ncfb/project.json', 'screenshots/shot.png', ''])
def test_get_file_rejects_excluded_and_traversal(project, bad):
    with pytest.raises(InvalidRequest) as excinfo:
        cvs.get_project_file('proj', bad, _state(project))
    assert excinfo.value.to_response() == ({'error': 'Invalid file path'}, 400)


def test_get_file_missing_is_404(project):
    with pytest.raises(NotFound) as excinfo:
        cvs.get_project_file('proj', 'src/Nope.tsx', _state(project))
    assert excinfo.value.to_response() == ({'error': 'File not found'}, 404)


def test_missing_project(tmp_path, monkeypatch):
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    assert cvs.list_project_files('nope', AppState()) is None
    assert cvs.get_project_file('nope', 'x', AppState()) is None


def test_language_for():
    assert cvs.language_for('ncfb-errors.d.mts') == 'ts'
    assert cvs.language_for('vite.config.ts') == 'ts'
    assert cvs.language_for('.gitignore') == 'text'
    assert cvs.language_for('Makefile') == 'text'
    assert cvs.language_for('photo.jpg') == 'binary'
