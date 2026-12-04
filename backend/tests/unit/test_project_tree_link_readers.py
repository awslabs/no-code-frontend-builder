# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Project-tree readers must not follow a planted link.

should_exclude sees only a link's own name, so `config.json -> .env` or a
link to ~/.aws/credentials would otherwise be read, exported or shown.
"""
import io
import os
import zipfile
from pathlib import Path

import pytest

import code_view_service
import component_service
import export_service
import kiro_integration
import project_catalog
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


def _exported(project_id: str, state: AppState) -> dict[str, bytes]:
    buffer, _name = export_service.export_project_zip(project_id, state)
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _treat_as_junction(monkeypatch, slot: Path):
    """Make ``slot``, a real directory, report itself as a directory junction
    and not a symlink, as Windows does. ``os.walk`` descends into it either
    way, which is what Windows does for a junction."""
    real_is_symlink = Path.is_symlink
    real_is_junction = getattr(Path, 'is_junction', None)

    def is_symlink(path):
        return False if os.path.abspath(path) == os.path.abspath(slot) else real_is_symlink(path)

    def is_junction(path):
        if os.path.abspath(path) == os.path.abspath(slot):
            return True
        return real_is_junction(path) if real_is_junction else False

    monkeypatch.setattr(Path, 'is_symlink', is_symlink)
    monkeypatch.setattr(Path, 'is_junction', is_junction, raising=False)


def test_export_zip_skips_a_linked_file_in_a_subfolder(project, secret):
    (project / 'src' / 'credentials.ts').symlink_to(secret / 'secret.txt')
    files = _exported('proj', _state(project))
    assert 'src/App.tsx' in files and 'src/credentials.ts' not in files
    assert all(b'TOP SECRET' not in data for data in files.values())


def test_export_zip_skips_a_linked_directory(project, secret):
    (project / 'src' / 'vendor').symlink_to(secret, target_is_directory=True)
    files = _exported('proj', _state(project))
    assert 'src/App.tsx' in files
    assert not any(name.startswith('src/vendor') for name in files)
    assert all(b'TOP SECRET' not in data for data in files.values())


def test_export_zip_skips_files_under_a_directory_junction(project, monkeypatch):
    """os.walk descends into a Windows junction (it skips only symlinked
    directories), and the files under it are not links themselves."""
    junction = project / 'src' / 'vendor'
    (junction / 'nested').mkdir(parents=True)
    (junction / 'credentials').write_text('[default]\naws_secret_access_key = TOP SECRET\n')
    (junction / 'nested' / 'config').write_text('TOP SECRET')
    _treat_as_junction(monkeypatch, junction)
    assert project_files._is_link(junction)

    files = _exported('proj', _state(project))
    assert 'src/App.tsx' in files and 'package.json' in files
    assert not any(name.startswith('src/vendor') for name in files)
    assert all(b'TOP SECRET' not in data for data in files.values())


def test_export_zip_of_a_linked_import_exports_the_linked_folder(project, tmp_path):
    """A linked import's root is itself a link; its files are still exported."""
    slot = tmp_path / 'linked'
    slot.symlink_to(project, target_is_directory=True)
    # The catalog evidence a linked import writes.
    project_catalog.create('linked', tool_trust='files_and_shell')
    project_catalog.update('linked', link=project_files.adopt_linked_import(
        slot, project.resolve(), project_catalog.directory_identity(project)))
    state = AppState()
    state.set_project('linked', {'id': 'linked', 'path': str(slot)})

    files = _exported('linked', state)
    assert set(files) == {'package.json', 'src/App.tsx'}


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
