# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reference images: the path-level save helper used by both the upload route
and the build stream (naming-screen images arrive in the build request)."""


import reference_image_service as ris

# 1x1 transparent PNG
PNG_DATA_URL = (
    'data:image/png;base64,'
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
)


def test_save_to_path_persists_image_and_manifest(tmp_path):
    entry, err = ris.save_reference_image_to_path(tmp_path, PNG_DATA_URL, 'dashboard mockup')
    assert err is None
    assert entry['description'] == 'dashboard mockup'
    assert (ris._refs_dir(tmp_path) / entry['filename']).exists()
    assert ris._load_manifest(tmp_path)[0]['filename'] == entry['filename']
    # and the prompt context picks it up
    ctx = ris.get_reference_image_context(tmp_path)
    assert ctx and 'dashboard mockup' in ctx


def test_save_to_path_rejects_bad_input(tmp_path):
    assert ris.save_reference_image_to_path(tmp_path, '', 'desc')[1]
    assert ris.save_reference_image_to_path(tmp_path, PNG_DATA_URL, '')[1]
    assert ris.save_reference_image_to_path(tmp_path, 'data:image/png;base64,AAAA', 'desc')[1]
    assert ris._load_manifest(tmp_path) == []


def test_save_to_path_enforces_cap(tmp_path):
    for i in range(ris.MAX_REFERENCES):
        entry, err = ris.save_reference_image_to_path(tmp_path, PNG_DATA_URL, f'ref {i}')
        assert err is None
    _, err = ris.save_reference_image_to_path(tmp_path, PNG_DATA_URL, 'one too many')
    assert err and 'Maximum' in err


def test_upload_logs_description_length_not_content(tmp_path, monkeypatch, caplog):
    """The description is user text; the log records its length only."""
    project = tmp_path / 'proj'
    project.mkdir()
    monkeypatch.setattr(ris, 'authorized_project_root', lambda *_a, **_k: project)

    class _State:
        def get_project(self, _pid):
            return None

    desc_text = 'Dr. Jane Example, 12 Sample Street'
    with caplog.at_level('INFO', logger=ris.logger.name):
        result = ris.upload_reference_image('proj', {'image': PNG_DATA_URL, 'description': desc_text}, _State())
    assert result and result['count'] == 1
    assert desc_text not in caplog.text and 'Jane' not in caplog.text
    assert f'description: {len(desc_text)} chars' in caplog.text


def test_list_returns_image_data_url(tmp_path, monkeypatch):
    """list_reference_images inlines each image as a data URL so the renderer
    can show persisted thumbnails, not only freshly-added ones."""
    project = tmp_path / 'proj'
    project.mkdir()
    monkeypatch.setattr(ris, 'authorized_project_root', lambda *_a, **_k: project)

    class _State:
        def get_project(self, _pid):
            return None

    ris.upload_reference_image('proj', {'image': PNG_DATA_URL, 'description': 'a mockup'}, _State())
    listed = ris.list_reference_images('proj', _State())
    assert isinstance(listed, dict)
    assert listed['count'] == 1
    entry = listed['references'][0]
    assert entry['description'] == 'a mockup'
    assert entry['image'].startswith('data:image/png;base64,')
    assert len(entry['image']) > len('data:image/png;base64,')


def test_list_prunes_missing_files(tmp_path, monkeypatch):
    """An entry whose file was removed is dropped from the list and manifest."""
    project = tmp_path / 'proj'
    project.mkdir()
    monkeypatch.setattr(ris, 'authorized_project_root', lambda *_a, **_k: project)

    class _State:
        def get_project(self, _pid):
            return None

    entry, _ = ris.save_reference_image_to_path(project, PNG_DATA_URL, 'gone soon')
    (ris._refs_dir(project) / entry['filename']).unlink()
    listed = ris.list_reference_images('proj', _State())
    assert isinstance(listed, dict)
    assert listed['count'] == 0 and listed['references'] == []


def test_build_context_frames_notes_as_instructions(tmp_path):
    ris.save_reference_image_to_path(tmp_path, PNG_DATA_URL, 'give it a landing page like this')
    ctx = ris.get_reference_image_context(tmp_path, for_build=True)
    assert 'Note: "give it a landing page like this"' in ctx
    assert "instruction for its image: follow it" in ctx
    assert 'Image mode' in ctx and 'Do not work from the notes alone' in ctx
    assert 'list each conflict' in ctx


def test_edit_context_does_not_reissue_notes_as_instructions(tmp_path):
    """Chat edits get the section on every message, so a note like "give it a
    landing page" must not be carried out again on each later edit."""
    ris.save_reference_image_to_path(tmp_path, PNG_DATA_URL, 'give it a landing page like this')
    ctx = ris.get_reference_image_context(tmp_path)
    assert 'Note: "give it a landing page like this"' in ctx
    assert 'Do not act on a note on its own' in ctx
    assert 'follow it' not in ctx and 'list each conflict' not in ctx
