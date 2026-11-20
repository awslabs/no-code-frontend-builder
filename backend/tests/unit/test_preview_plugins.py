# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""App-owned preview plugins are refreshed into existing projects on start."""

from pathlib import Path

from preview_plugins import sync_preview_plugins, plugin_files
from project_files import project_fingerprint


def _template(tmp_path: Path) -> Path:
    t = tmp_path / 'template'
    t.mkdir()
    (t / 'ncfb-inspector.mjs').write_text('export default () => "v2";\n')
    (t / 'ncfb-inspector.d.mts').write_text('declare const p: () => unknown; export default p;\n')
    (t / 'ncfb-inspector.client.js').write_text('(function () { "client v2"; })();\n')
    (t / 'ncfb-a11y.mjs').write_text('export default () => "a11y v2";\n')
    (t / 'vite.config.ts').write_text('// not a plugin\n')
    return t


def test_plugin_files_are_only_ncfb_plugin_shapes(tmp_path):
    names = [p.name for p in plugin_files(_template(tmp_path))]
    assert names == [
        'ncfb-a11y.mjs',
        'ncfb-inspector.client.js',
        'ncfb-inspector.d.mts',
        'ncfb-inspector.mjs',
    ]


def test_sync_overwrites_stale_copies_only(tmp_path):
    t = _template(tmp_path)
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'ncfb-inspector.mjs').write_text('export default () => "v1";\n')
    (project / 'ncfb-inspector.d.mts').write_text('declare const p: () => unknown; export default p;\n')
    (project / 'ncfb-inspector.client.js').write_text('(function () { "client v2"; })();\n')
    # ncfb-a11y.mjs deliberately absent: this project never registered it

    updated = sync_preview_plugins(project, t)

    assert updated == ['ncfb-inspector.mjs']
    assert (project / 'ncfb-inspector.mjs').read_text() == 'export default () => "v2";\n'
    assert not (project / 'ncfb-a11y.mjs').exists()
    assert not (project / 'vite.config.ts').exists()


def test_sync_adds_missing_client_file_for_present_plugin(tmp_path):
    # A project created before the client scripts were split out of the
    # plugins has the .mjs but not the .client.js. The refreshed .mjs reads
    # its sibling at load time, so the sibling must be created with it.
    t = _template(tmp_path)
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'ncfb-inspector.mjs').write_text('export default () => "v1";\n')

    updated = sync_preview_plugins(project, t)

    assert updated == ['ncfb-inspector.client.js', 'ncfb-inspector.mjs']
    assert (project / 'ncfb-inspector.client.js').read_text() == '(function () { "client v2"; })();\n'


def test_sync_does_not_add_client_file_without_its_plugin(tmp_path):
    # No ncfb-inspector.mjs in the project: nothing reads the client file,
    # so it must not be added.
    t = _template(tmp_path)
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'ncfb-a11y.mjs').write_text('export default () => "a11y v2";\n')

    assert sync_preview_plugins(project, t) == []
    assert not (project / 'ncfb-inspector.client.js').exists()


def test_sync_is_idempotent(tmp_path):
    t = _template(tmp_path)
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'ncfb-a11y.mjs').write_text('old')
    assert sync_preview_plugins(project, t) == ['ncfb-a11y.mjs']
    assert sync_preview_plugins(project, t) == []


def test_plugin_refresh_does_not_change_the_fingerprint(tmp_path):
    project = tmp_path / 'project'
    (project / 'src').mkdir(parents=True)
    (project / 'src' / 'App.tsx').write_text('export default 1')
    (project / 'ncfb-inspector.mjs').write_text('v1')
    (project / 'ncfb-inspector.client.js').write_text('client v1')
    before = project_fingerprint(project)

    (project / 'ncfb-inspector.mjs').write_text('v2 — refreshed by the app')
    assert project_fingerprint(project) == before

    (project / 'ncfb-inspector.client.js').write_text('client v2 — refreshed by the app')
    assert project_fingerprint(project) == before

    # A user edit. The fingerprint is size + mtime, not content, and two
    # writes a few milliseconds apart can share an mtime on Linux, so the
    # edit changes the length to be visible however fast the test runs.
    (project / 'src' / 'App.tsx').write_text('export default 2 // edited')
    assert project_fingerprint(project) != before


def test_nested_ncfb_files_still_count_as_user_changes(tmp_path):
    project = tmp_path / 'project'
    (project / 'src').mkdir(parents=True)
    (project / 'src' / 'ncfb-thing.mjs').write_text('v1')
    before = project_fingerprint(project)
    # Longer than 'v1', for the reason given in the test above.
    (project / 'src' / 'ncfb-thing.mjs').write_text('v2, edited')
    assert project_fingerprint(project) != before

