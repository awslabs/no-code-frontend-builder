# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Project-tree readers must not follow a planted link.

should_exclude sees only a link's own name, so `config.json -> .env` or a
link to ~/.aws/credentials would otherwise be read, exported or shown.
"""
import io
import zipfile
from pathlib import Path

import pytest

import code_view_service
import component_service
import export_service
import kiro_integration
import project_files
from state import AppState


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text('export default function App() { return null }')
    (root / 'package.json').write_text('{}')
    for module in (project_files, export_service, kiro_integration):
        monkeypatch.setattr(module, 'PROJECTS_DIR', tmp_path)
    return root


@pytest.fixture
def secret(tmp_path):
    out = tmp_path / 'outside'
    out.mkdir()
    (out / 'secret.txt').write_text('export function Leak() { return "TOP SECRET" }')
    return out


def _state(project_path: Path) -> AppState:
    state = AppState()
    state.set_project('proj', {'id': 'proj', 'path': str(project_path), 'status': 'built'})
    return state


def test_iteration_skips_linked_files(project, secret):
    (project / 'config.json').symlink_to(secret / 'secret.txt')
    rels = {rel.as_posix() for _, rel in project_files.iter_project_files(project)}
    assert 'config.json' not in rels and 'src/App.tsx' in rels


def test_export_zip_does_not_contain_a_linked_file(project, secret):
    (project / 'leak.txt').symlink_to(secret / 'secret.txt')
    result = export_service.export_project_zip('proj', _state(project))
    buffer = result[0] if isinstance(result, tuple) else result
    data = buffer.getvalue() if hasattr(buffer, 'getvalue') else Path(buffer).read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        assert not any(n.endswith('leak.txt') for n in names)
        assert all(b'TOP SECRET' not in zf.read(n) for n in names)


def test_code_view_refuses_a_link_that_stays_inside_the_project(project):
    (project / '.env').write_text('API_KEY=real')
    (project / 'src' / 'Env.tsx').symlink_to(project / '.env')
    assert code_view_service.resolve_readable_file(project, 'src/Env.tsx') is None
    assert code_view_service.resolve_readable_file(project, 'src/App.tsx') is not None


def test_component_scan_skips_linked_sources(project, secret):
    (project / 'src' / 'Leak.tsx').symlink_to(secret / 'secret.txt')
    result = component_service.get_project_components('proj', _state(project))
    assert result is not None
    assert 'Leak' not in {c['name'] for c in result['components']}


def test_spec_source_gather_skips_linked_sources(project, secret, monkeypatch):
    (project / 'src' / 'Leak.tsx').symlink_to(secret / 'secret.txt')
    prompts: list[str] = []

    def fake_stream(prompt, *a, **k):
        prompts.append(prompt)
        return iter(())

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_stream)
    gen = kiro_integration.generate_spec('proj', {}, _state(project))
    list(gen() if callable(gen) else gen)
    assert prompts and 'TOP SECRET' not in prompts[0] and 'App.tsx' in prompts[0]
