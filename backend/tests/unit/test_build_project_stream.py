# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Characterization tests for kiro_integration.build_project_stream.

Refactor item 10 will decompose the ~290-line build generator into named
phases. These tests pin the OBSERVABLE contract — the ordered SSE event
sequence, request-owned state registration, on-disk scaffolding side
effects, settings plumbing, per-phase failure behavior, and cancellation
cleanup — so the split can be proven behavior-preserving.

The Kiro run, npm, and the dev server are always mocked: nothing here
invokes real kiro-cli or npm, touches the network, or writes outside
pytest's tmp_path. Cancellation/cleanup edge cases (races, replacement
entries, close-at-every-event) live in test_build_cancel_cleanup.py; this
module is the sequence- and side-effect-level characterization.
"""

import json
import subprocess
from types import SimpleNamespace

import pytest

import code_validator
import config
import kiro_integration
import process_manager
import project_files
import settings_service
from sse import sse_event
from state import AppState


class FakeProc:
    def __init__(self):
        self.killed = False
        self.pid = 4242

    def poll(self):
        return None if not self.killed else 0


@pytest.fixture
def build_env(tmp_path, monkeypatch):
    template = tmp_path / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'src' / 'App.tsx').write_text('export default () => null')
    (template / 'package.json').write_text('{"name": "t"}')
    # A pre-existing class on <html> pins that scaffolding REPLACES the
    # template's class attribute rather than appending to it.
    (template / 'index.html').write_text(
        '<!doctype html>\n<html lang="en" class="preset">\n<body></body>\n</html>\n')
    projects = tmp_path / 'projects'
    projects.mkdir()

    monkeypatch.setattr(config, 'FRONTEND_TEMPLATE_DIR', template)
    monkeypatch.setattr(kiro_integration, 'PROJECTS_DIR', projects)
    # Path resolution reads PROJECTS_DIR from project_files (the resolver's
    # home); patching only the consumer modules would let unregistered-id
    # lookups fall back to the real projects directory.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', projects)
    monkeypatch.setattr(kiro_integration.time, 'sleep', lambda s: None)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/test/npm')
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')

    monkeypatch.setattr(subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout='', stderr=''))
    fake_dev = FakeProc()
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', lambda *a, **k: fake_dev)

    killed: list = []

    def record_kill(proc):
        killed.append(proc)
        proc.killed = True

    monkeypatch.setattr(process_manager, 'kill_process_tree', record_kill)

    kiro_calls: list[dict] = []

    def fake_kiro(prompt, cwd, app_state=None, **kw):
        kiro_calls.append({'prompt': prompt, 'cwd': cwd, **kw})
        yield '[tool] Creating src/pages/Home.tsx'  # tracked as a file write
        yield 'Reading file: src/App.tsx'           # CLI noise: must produce NO event
        yield 'Building the app now.'               # assistant prose

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', fake_kiro)

    reflection_calls: list[dict] = []

    def fake_reflection(**kwargs):
        reflection_calls.append(kwargs)
        yield sse_event({'status': 'reflection'})

    monkeypatch.setattr(code_validator, 'run_reflection_loop', fake_reflection)

    replacement_dev = FakeProc()

    def fake_restart(project, project_path, log_tag):
        # The real restart swaps in a fresh dev process; mirror that so the
        # ownership test can pin which process the finished entry carries.
        project['dev_process'] = replacement_dev
        yield sse_event({'status': 'restarting', 'message': 'Refreshing dev server...'})

    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', fake_restart)

    return SimpleNamespace(projects=projects, killed=killed, fake_dev=fake_dev,
                           replacement_dev=replacement_dev, kiro_calls=kiro_calls,
                           reflection_calls=reflection_calls)


def _events(chunks) -> list[dict]:
    """Decode SSE chunks into payload dicts, asserting the wire format."""
    out = []
    for chunk in chunks:
        assert chunk.startswith('data: ') and chunk.endswith('\n\n'), \
            f'malformed SSE chunk: {chunk!r}'
        for line in chunk.strip().split('\n'):
            out.append(json.loads(line[len('data: '):]))
    return out


def _kind(event: dict) -> str:
    """Collapse an event to its discriminating field for sequence checks."""
    if 'error' in event:
        return 'error'
    return event.get('status') or event.get('type') or '?'


def _run(request_data: dict, state: AppState) -> list[dict]:
    result = kiro_integration.build_project_stream(request_data, state)
    assert callable(result), result  # validation failures return (dict, 400) instead
    return _events(result())


def _until(gen, marker: str):
    for chunk in gen:
        yield chunk
        if marker in chunk:
            return


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

def test_happy_path_event_sequence(build_env):
    """THE contract for the phase split: the exact ordered event sequence a
    successful build emits, ending with the success event."""
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert [_kind(e) for e in events] == [
        'setup',          # step: Setting up project...
        'setup',          # step: Installing dependencies...
        'starting',       # step: Starting implementation...
        'preview_ready',  # dev server is up, renderer can show the iframe
        'building',       # Kiro run begins
        'file_write',     # parsed "[tool] Creating src/pages/Home.tsx"
        'output',         # Kiro prose (the noise line yields NO event)
        'reflection',     # reflection loop runs because files were modified
        'version',        # v0 cut after reflection, before the restart
        'restarting',     # dev-server restart picks up new deps
        'complete',       # terminal success event
    ], events

    steps = [e for e in events if e.get('type') == 'step']
    assert [s['message'] for s in steps] == [
        'Setting up project...', 'Installing dependencies...', 'Starting implementation...']

    preview = events[3]
    entry = state.get_project('my-app')
    assert entry is not None
    assert preview['project_id'] == 'my-app'
    assert preview['url'] == f"http://localhost:{entry['port']}"

    assert events[-1] == {'status': 'complete', 'project_id': 'my-app'}


def test_directory_reservation_and_ownership(build_env, monkeypatch):
    """State is registered request-owned as 'building' BEFORE npm install and
    the same entry (never a replacement) is updated to 'built' on success."""
    state = AppState()
    during_install: list = []

    def install(cmd, *a, **k):
        entry = state.get_project('my-app')
        during_install.append((entry, dict(entry) if entry else None))
        return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', install)
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)
    assert events[-1]['status'] == 'complete'

    assert during_install, 'npm install never ran'
    installed_entry, snapshot = during_install[0]
    assert snapshot is not None
    assert snapshot['status'] == 'building'
    assert snapshot['port'] is None and snapshot['dev_process'] is None
    assert snapshot['name'] == 'My App' and snapshot['safe_name'] == 'my-app'

    finished = state.get_project('my-app')
    assert finished is not None
    assert finished is installed_entry, 'the reserved entry must be updated, not replaced'
    assert finished['status'] == 'built'
    assert finished['has_conversation'] is True
    assert isinstance(finished['port'], int)
    assert finished['dev_process'] is build_env.replacement_dev
    assert (build_env.projects / 'my-app' / 'src' / 'App.tsx').is_file()


def test_scaffolding_creates_data_dir_and_dark_scheme(build_env):
    """The packaged template loses dotfiles, so data/ is created explicitly;
    the default (dark) theme replaces the template's <html> class."""
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)
    assert events[-1]['status'] == 'complete'

    project = build_env.projects / 'my-app'
    assert (project / 'data').is_dir(), 'data/ must be created even though the template has none'
    html = (project / 'index.html').read_text()
    assert '<html lang="en" class="dark">' in html
    assert 'preset' not in html, "the template's own class attribute must be replaced"


def test_scaffolding_light_theme_strips_html_class(build_env):
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app',
                   'settings': {'theme_mode': 'light'}}, state)
    assert events[-1]['status'] == 'complete'

    html = (build_env.projects / 'my-app' / 'index.html').read_text()
    assert '<html lang="en">' in html
    assert 'class=' not in html.split('<body')[0], 'light mode must carry no scheme class'


def test_initial_build_cuts_version_zero(build_env):
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    versions = [e for e in events if e.get('status') == 'version']
    assert len(versions) == 1
    v = versions[0]['version']
    assert v['version'] == 0
    assert v['kind'] == 'build'
    assert v['message'] == 'Initial build'
    assert v['files_modified'] == ['src/pages/Home.tsx']

    # The version is a real on-disk snapshot of the whole project.
    snapshot = build_env.projects / 'my-app' / '.history' / v['timestamp'] / 'project'
    assert (snapshot / 'src' / 'App.tsx').is_file()
    assert (snapshot / 'index.html').is_file()


def test_settings_reach_kiro_the_project_entry_and_disk(build_env):
    """Request overrides must reach the Kiro invocation, and the finished
    entry must satisfy the effective_project_settings(project_entry)
    contract — that function takes the PROJECT ENTRY dict, never
    (project_id, app_state); passing the wrong arguments has repeatedly
    broken Kiro-backed services at request time."""
    state = AppState()
    request = {
        'name': 'My App', 'requirements': 'an app',
        'settings': {'component_lib': 'shadcn', 'effort': 'high', 'theme_mode': 'dark'},
        # Legacy top-level fields the renderer still sends win over the
        # settings object.
        'theme_mode': 'light',
    }
    events = _run(request, state)
    assert events[-1]['status'] == 'complete'

    assert build_env.kiro_calls, 'Kiro was never invoked'
    sent = build_env.kiro_calls[0]['settings']
    assert sent is not None
    assert sent['component_lib'] == 'shadcn'
    assert sent['effort'] == 'high'
    assert sent['theme_mode'] == 'light', 'legacy top-level theme_mode must win'

    # The build prompt is rendered from the same resolved settings.
    assert 'shadcn' in build_env.kiro_calls[0]['prompt']

    entry = state.get_project('my-app')
    assert entry is not None
    assert settings_service.effective_project_settings(entry) == sent

    stored = json.loads(
        (build_env.projects / 'my-app' / 'ncfb' / 'project.json').read_text())
    assert stored['component_lib'] == 'shadcn'
    assert stored['theme_mode'] == 'light'

    # The reflection loop runs with the same resolved settings.
    assert build_env.reflection_calls and build_env.reflection_calls[0]['settings'] == sent


def test_build_writes_project_metadata(build_env):
    """A completed build records the metadata block in ncfb/project.json:
    the original name, the app version, submit/finish timestamps, and the
    initial version number. model_used is None here (the fixture's fake kiro
    records no exit_info), proving the None fallback is written cleanly."""
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)
    assert events[-1]['status'] == 'complete'

    stored = json.loads(
        (build_env.projects / 'my-app' / 'ncfb' / 'project.json').read_text())
    md = stored['metadata']
    assert md['project_name'] == 'My App'
    assert md['ncfb_version'] == config.APP_VERSION
    assert md['project_version'] == 0
    assert md['model_used'] is None
    # No effort was picked and no model was reported, so there is nothing to
    # resolve a per-model default from.
    assert md['effort_used'] is None
    # Both timestamps are set, and completion is at or after submission.
    assert md['created_started'] and md['creation_complete']
    assert md['creation_complete'] >= md['created_started']
    # The settings block is still present alongside metadata.
    assert stored['schema_version'] == settings_service.SETTINGS_VERSION
    assert 'component_lib' in stored


def test_build_metadata_records_model_used(build_env, monkeypatch):
    """The real model id kiro-cli reports (via exit_info) is persisted as
    metadata.model_used."""
    def kiro_with_model(prompt, cwd, app_state=None, settings=None,
                        exit_info=None, **kw):
        if exit_info is not None:
            exit_info['code'] = 0
            exit_info['model_used'] = 'claude-test-9.9'
        yield 'Finished writing the app.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro_with_model)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)
    assert events[-1]['status'] == 'complete'

    stored = json.loads(
        (build_env.projects / 'my-app' / 'ncfb' / 'project.json').read_text())
    assert stored['metadata']['model_used'] == 'claude-test-9.9'


def _kiro_reporting_model(model_id):
    """A fake run_kiro_stream that reports ``model_id`` via exit_info."""
    def fake(prompt, cwd, app_state=None, settings=None, exit_info=None, **kw):
        if exit_info is not None:
            exit_info['code'] = 0
            exit_info['model_used'] = model_id
        yield 'Finished writing the app.'
    return fake


def test_build_metadata_effort_used_falls_back_to_model_default(build_env, monkeypatch):
    """With no effort picked, metadata.effort_used is kiro-cli's configured
    default for the model that actually ran (chat.modelDefaults), while the
    top-level effort setting stays '' to keep the "use default" choice."""
    import kiro_cli
    looked_up = []

    def default_effort(model_id):
        looked_up.append(model_id)
        return 'high' if model_id == 'claude-test-9.9' else ''

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream',
                        _kiro_reporting_model('claude-test-9.9'))
    monkeypatch.setattr(kiro_cli, '_kiro_default_effort_for_model', default_effort)
    events = _run({'name': 'My App', 'requirements': 'an app'}, AppState())
    assert events[-1]['status'] == 'complete'

    stored = json.loads(
        (build_env.projects / 'my-app' / 'ncfb' / 'project.json').read_text())
    assert looked_up == ['claude-test-9.9']
    assert stored['metadata']['effort_used'] == 'high'
    assert stored['effort'] == ''


def test_build_metadata_effort_used_unknown_when_model_has_no_default(build_env, monkeypatch):
    """A model with no chat.modelDefaults entry records effort_used as None
    (the CLI's built-in default, which kiro-cli does not expose)."""
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream',
                        _kiro_reporting_model('claude-test-9.9'))
    events = _run({'name': 'My App', 'requirements': 'an app'}, AppState())
    assert events[-1]['status'] == 'complete'

    stored = json.loads(
        (build_env.projects / 'my-app' / 'ncfb' / 'project.json').read_text())
    assert stored['metadata']['effort_used'] is None


def test_build_metadata_effort_used_prefers_selected_effort(build_env, monkeypatch):
    """An effort picked on the build screen is what the build ran at, so it
    wins over the model default and the CLI is not consulted."""
    import kiro_cli

    def must_not_be_called(model_id):
        raise AssertionError('model default looked up despite an explicit effort')

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream',
                        _kiro_reporting_model('claude-test-9.9'))
    monkeypatch.setattr(kiro_cli, '_kiro_default_effort_for_model', must_not_be_called)
    events = _run({'name': 'My App', 'requirements': 'an app',
                   'settings': {'effort': 'max'}}, AppState())
    assert events[-1]['status'] == 'complete'

    stored = json.loads(
        (build_env.projects / 'my-app' / 'ncfb' / 'project.json').read_text())
    assert stored['metadata']['effort_used'] == 'max'
    assert stored['effort'] == 'max'


# ---------------------------------------------------------------------------
# Rejection
# ---------------------------------------------------------------------------

def test_existing_project_is_rejected_and_untouched(build_env):
    """A name collision emits exactly one error event and must not touch the
    existing project's directory, state entry, or dev server."""
    existing_dir = build_env.projects / 'my-app'
    existing_dir.mkdir()
    (existing_dir / 'keep.txt').write_text('existing content')
    existing_dev = FakeProc()
    existing_entry = {'status': 'built', 'dev_process': existing_dev}
    state = AppState()
    state.set_project('my-app', existing_entry)

    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert events == [{'error': 'Project already exists'}]
    assert state.get_project('my-app') is existing_entry
    assert existing_entry['status'] == 'built'
    assert (existing_dir / 'keep.txt').read_text() == 'existing content'
    assert not existing_dev.killed
    assert build_env.killed == []


# ---------------------------------------------------------------------------
# Per-phase failures
# ---------------------------------------------------------------------------

def test_template_copy_failure_errors_and_cleans_up(build_env, monkeypatch):
    def fail_copy(source, target, **kwargs):
        (target / 'partial.txt').write_text('partial copy')
        raise OSError('template copy failed')

    monkeypatch.setattr(kiro_integration.shutil, 'copytree', fail_copy)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert [_kind(e) for e in events] == ['setup', 'error']
    assert 'template copy failed' in events[-1]['error']
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()


def test_missing_npm_errors_and_cleans_up(build_env, monkeypatch):
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: None)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert _kind(events[-1]) == 'error'
    assert 'npm not found' in events[-1]['error']
    assert not any(e.get('status') == 'complete' for e in events)
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()


def test_failed_npm_install_does_not_abort_the_build(build_env, monkeypatch):
    """Characterization: a non-zero npm install is logged but deliberately
    non-fatal. Kiro may add dependencies during implementation and the
    post-build dev-server restart re-runs npm install, so a transient
    install failure must not kill the build."""
    monkeypatch.setattr(subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout='', stderr='EAI_AGAIN'))
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert not any('error' in e for e in events), events
    assert events[-1] == {'status': 'complete', 'project_id': 'my-app'}
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'


def test_dev_server_start_failure_errors_and_cleans_up(build_env, monkeypatch):
    def fail_popen(*a, **k):
        raise OSError('vite spawn failed')

    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', fail_popen)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert _kind(events[-1]) == 'error'
    assert 'vite spawn failed' in events[-1]['error']
    assert not any(e.get('status') == 'complete' for e in events)
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()
    assert build_env.killed == []


def test_kiro_exception_errors_and_cleans_up(build_env, monkeypatch):
    def exploding_kiro(prompt, cwd, app_state=None, **kw):
        raise RuntimeError('kiro fell over')
        yield  # pragma: no cover

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', exploding_kiro)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert _kind(events[-1]) == 'error'
    assert 'kiro fell over' in events[-1]['error']
    assert not any(e.get('status') == 'complete' for e in events)
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()
    assert build_env.fake_dev in build_env.killed


def test_kiro_nonzero_exit_fails_the_build(build_env, monkeypatch):
    """A kiro-cli run that exits non-zero (crash, signed out) must fail the
    build, not report success. chat_with_project had the identical discarded
    exit code and was fixed; the build path was missed until this test."""
    def failing_kiro(prompt, cwd, app_state=None, settings=None,
                     exit_info=None, **kw):
        # Mirror the real run_kiro_stream contract: the exit code is recorded
        # in exit_info when — and only when — the caller passes one.
        if exit_info is not None:
            exit_info['code'] = 1
        yield 'I could not complete the build.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', failing_kiro)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    errors = [e for e in events if 'error' in e]
    assert errors and 'exited with code 1' in errors[-1]['error'], events
    assert not any(e.get('status') == 'complete' for e in events)
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()
    assert build_env.fake_dev in build_env.killed


def test_kiro_zero_exit_still_completes(build_env, monkeypatch):
    """A recorded exit code of 0 (and, per the happy-path tests, an absent
    one) must keep the build succeeding."""
    def clean_kiro(prompt, cwd, app_state=None, settings=None,
                   exit_info=None, **kw):
        if exit_info is not None:
            exit_info['code'] = 0
        yield 'Finished writing the app.'

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', clean_kiro)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert not any('error' in e for e in events), events
    assert events[-1] == {'status': 'complete', 'project_id': 'my-app'}


# ---------------------------------------------------------------------------
# Cancellation (GeneratorExit via gen.close())
# ---------------------------------------------------------------------------

def _assert_cancelled_clean_and_name_reusable(build_env, state):
    assert state.get_project('my-app') is None, 'state entry must be removed'
    assert not (build_env.projects / 'my-app').exists(), 'partial project must be removed'

    retry = kiro_integration.build_project_stream(
        {'name': 'My App', 'requirements': 'an app'}, state)()
    chunks = list(_until(retry, 'preview_ready'))
    assert any('preview_ready' in c for c in chunks), 'name must be reusable after cancel'
    retry.close()


def test_cancel_during_dependency_install(build_env):
    state = AppState()
    gen = kiro_integration.build_project_stream(
        {'name': 'My App', 'requirements': 'an app'}, state)()
    consumed = list(_until(gen, 'Installing dependencies'))
    assert any('Installing dependencies' in c for c in consumed)
    # The generator is suspended at the install-phase step event: the project
    # is reserved and registered but no dev server exists yet.
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'building'

    gen.close()

    assert build_env.killed == [], 'no process exists yet at this phase'
    _assert_cancelled_clean_and_name_reusable(build_env, state)


def test_cancel_during_kiro_run(build_env):
    state = AppState()
    gen = kiro_integration.build_project_stream(
        {'name': 'My App', 'requirements': 'an app'}, state)()
    consumed = list(_until(gen, 'file_write'))
    assert any('file_write' in c for c in consumed), 'Kiro never started writing'

    gen.close()

    assert build_env.killed == [build_env.fake_dev], 'the dev server must be killed'
    _assert_cancelled_clean_and_name_reusable(build_env, state)


# 1x1 transparent PNG
_REF_PNG = ('data:image/png;base64,'
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')


def test_reference_images_sit_inside_the_requirements_as_instructions(build_env):
    """A reference image's note is the user's instruction: it goes inside the
    requirements, before the closing "Build this application now." line (it
    used to be appended after it and was treated as a style hint), and Kiro is
    told to open the image and report conflicts."""
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'a product analytics dashboard',
                   'reference_images': [{'image': _REF_PNG,
                                         'description': 'give it a landing page that looks like this'}]},
                  state)
    assert events[-1]['status'] == 'complete'
    prompt = build_env.kiro_calls[0]['prompt']

    requirements_at = prompt.index('PROJECT REQUIREMENTS:')
    note_at = prompt.index('Note: "give it a landing page that looks like this"')
    closing_at = prompt.index('Build this application now.')
    assert requirements_at < prompt.index('a product analytics dashboard') < note_at < closing_at
    assert "instruction for its image" in prompt
    assert 'Image mode' in prompt
    assert 'list each conflict' in prompt
    # The image was saved, so later chat edits can use it.
    refs = build_env.projects / 'my-app' / 'ncfb' / 'references'
    assert len(list(refs.glob('*.png'))) == 1


def test_build_records_its_conversation_before_reflection(build_env, monkeypatch):
    # Reflection passes start conversations of their own in the project
    # directory; the thread must be the build's, recorded before they run.
    import kiro_cli
    build_id = 'cfda0d1a-8304-407c-a3c7-a7c014fba37e'
    store: list[dict] = []
    monkeypatch.setattr(kiro_cli, 'list_kiro_sessions', lambda cwd: [dict(s) for s in store])

    def kiro(prompt, cwd, app_state=None, **kw):
        store.insert(0, {'id': build_id, 'title': '<role>', 'updated_at': '2026-10-21T21:49:20Z'})
        yield '[tool] Creating src/pages/Home.tsx'  # a write, so reflection runs
        yield 'Building the app now.'

    reflection_kwargs: dict = {}

    def reflection(**kwargs):
        reflection_kwargs.update(kwargs)
        store.insert(0, {'id': 'a0000000-0000-4000-8000-00000000000f', 'title': 'Fix these errors',
                         'updated_at': '2026-10-21T21:50:00Z'})
        yield sse_event({'status': 'reflection'})

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', kiro)
    monkeypatch.setattr(code_validator, 'run_reflection_loop', reflection)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)
    assert events[-1]['status'] == 'complete'
    entry = state.get_project('my-app')
    assert entry is not None and entry['kiro_session_id'] == build_id
    assert reflection_kwargs['resume_id'] == build_id, 'fix passes continue the build conversation'


def test_build_logs_the_brief_and_kiros_reply_with_v0(build_env):
    import chat_log
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'a product analytics dashboard'}, state)
    assert events[-1]['status'] == 'complete'
    [entry] = chat_log.read_entries(build_env.projects / 'my-app')
    assert entry['mode'] == 'build'
    # The brief as typed, not the composed prompt around it.
    assert entry['request'] == 'a product analytics dashboard'
    assert entry['version'] == 0
    assert entry['reply'] == 'Building the app now.'  # prose only: no [tool] or CLI noise lines
