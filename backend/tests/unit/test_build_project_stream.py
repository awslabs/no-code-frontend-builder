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

import errno
import json
import subprocess
from types import SimpleNamespace

import pytest

import code_validator
import config
import kiro_cli
import kiro_integration
import process_manager
import project_files
import settings_service
from sse import sse_event
from state import AppState

# The real restart, captured before build_env replaces it with a fake.
REAL_RESTART = process_manager.restart_dev_server_after_change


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
    monkeypatch.setattr(process_manager.time, 'sleep', lambda s: None)
    monkeypatch.setattr(process_manager, 'find_npm_executable', lambda: '/test/npm')
    monkeypatch.setattr(settings_service, 'APP_SETTINGS_FILE', tmp_path / 'settings.json')

    monkeypatch.setattr(subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout='', stderr=''))
    fake_dev = FakeProc()
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', lambda *a, **k: fake_dev)
    # Fake dev servers listen nowhere: a port that answers (_port_accepts)
    # counts as theirs, and the first server is not waited for.
    monkeypatch.setattr(process_manager, '_listener_owner', lambda process, port, timeout=0: 'child')
    monkeypatch.setattr(kiro_integration, 'FIRST_PREVIEW_WAIT_S', 0.0)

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

    def fake_restart(project, project_path, log_tag, on_spawn=None, **_checks):
        # The real restart swaps in a fresh dev process (and reports it to
        # the build); mirror that so the ownership test can pin which
        # process the finished entry carries.
        project['dev_process'] = replacement_dev
        if on_spawn is not None:
            on_spawn(replacement_dev)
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


@pytest.mark.parametrize('exc, reason', [
    (RuntimeError('/Users/someone/projects/my-app/ncfb/project.json is odd'), kiro_integration.APP_LOG_HINT),
    (OSError(errno.ENOSPC, 'No space left on device', '/Users/someone/projects/my-app/ncfb/project.json'),
     'Your disk is full. Free up space and try again.'),
], ids=['unexpected', 'disk-full'])
def test_a_failed_metadata_write_warns_without_the_exception_text(build_env, monkeypatch, exc, reason):
    """v0 is saved and the build completes; the warning names the problem
    only when the user can act on it, and never carries the exception's text."""
    real_update = kiro_integration.update_project_metadata

    def failing_update(project_path, values):
        if values.get('creation_complete'):
            raise exc
        return real_update(project_path, values)

    monkeypatch.setattr(kiro_integration, 'update_project_metadata', failing_update)
    events = _run({'name': 'My App', 'requirements': 'an app'}, AppState())

    assert events[-1]['status'] == 'complete'
    warnings = [e['message'] for e in events if e.get('status') == 'warning']
    assert warnings == [f'The first version is saved, but the build details could not be recorded. {reason}']
    assert '/Users/someone' not in json.dumps(events)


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
    # The OSError text stays in the log; the client gets the fixed message.
    assert events[-1]['error'] == kiro_integration.BUILD_FAILED_MESSAGE
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()


def test_a_full_disk_tells_the_user_what_to_do(build_env, monkeypatch):
    def disk_full(source, target, **kwargs):
        raise OSError(errno.ENOSPC, 'No space left on device', str(target / 'src' / 'App.tsx'))

    monkeypatch.setattr(kiro_integration.shutil, 'copytree', disk_full)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert events[-1] == {'error': 'Your disk is full. Free up space and try again.'}
    assert state.get_project('my-app') is None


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


class ExitedProc(FakeProc):
    def poll(self):
        return 1


# What npm 10 prints for a failed install: its error code first, the path
# of its debug log (in the user's home folder) last.
NPM10_ENOTFOUND_STDERR = (
    'npm error code ENOTFOUND\n'
    'npm error syscall getaddrinfo\n'
    'npm error errno ENOTFOUND\n'
    'npm error network request to https://registry.npmjs.org/react failed, reason: getaddrinfo ENOTFOUND\n'
    'npm error network This is a problem related to network connectivity.\n'
    "npm error network If you are behind a proxy, please make sure that the 'proxy' config is set properly.\n"
    'npm error A complete log of this run can be found in: '
    '/Users/someone/.npm/_logs/2026-12-04T10_00_00_000Z-debug-0.log\n'
)


def _npm_installs(monkeypatch, codes: list[int]) -> list[list]:
    """Answer each ``npm install`` with the next exit code (the last repeats)."""
    seen: list[list] = []

    def run(argv, *a, **k):
        if list(argv[1:]) == ['install']:
            seen.append(list(argv))
            code = codes.pop(0) if len(codes) > 1 else codes[0]
            return subprocess.CompletedProcess(argv, code, stdout='',
                                               stderr=NPM10_ENOTFOUND_STDERR if code else '')
        return subprocess.CompletedProcess(argv, 0, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', run)
    return seen


def test_initial_install_failure_warns_and_the_final_restart_recovers(build_env, monkeypatch):
    """The first-build install failure is shown as a warning, and the
    recovery attempt (the restart's install) is kept: it succeeds, so the
    build ends ready with no preview_unavailable."""
    installs = _npm_installs(monkeypatch, [1, 0])
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', lambda *a, **k: FakeProc())
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', REAL_RESTART)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert [_kind(e) for e in events] == [
        'setup', 'setup', 'warning', 'starting', 'preview_ready', 'building',
        'file_write', 'output', 'reflection', 'version', 'restarting', 'complete',
    ], events
    assert events[2]['message'] == ('npm install failed with exit code 1 (npm error ENOTFOUND). '
                                    'The build will continue and install again when it finishes.')
    assert '/Users/' not in json.dumps(events)
    assert len(installs) == 2
    entry = state.get_project('my-app')
    assert entry is not None
    assert entry['status'] == 'built' and entry['port'] is not None
    assert events[-1] == {'status': 'complete', 'project_id': 'my-app'}


def test_final_preview_failure_keeps_source_and_v0_but_is_not_ready(build_env, monkeypatch):
    """Both installs fail and the restarted server exits: the build still
    completes with its source and v0, but the stream says the preview is
    unavailable instead of implying a ready app."""
    _npm_installs(monkeypatch, [1])
    procs = iter([FakeProc(), ExitedProc()])  # the initial dev server, then the restart's
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', lambda *a, **k: next(procs))
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', REAL_RESTART)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert [_kind(e) for e in events] == [
        'setup', 'setup', 'warning', 'starting', 'preview_ready', 'building',
        'file_write', 'output', 'reflection', 'version', 'restarting',
        'warning', 'preview_unavailable', 'complete',
    ], events
    assert not any('error' in e for e in events)
    assert 'stopped (exit code 1)' in events[-2]['message']
    assert events[9]['version']['version'] == 0
    entry = state.get_project('my-app')
    assert entry is not None
    assert entry['status'] == 'built'
    assert entry['port'] is None and entry['dev_process'] is None
    assert (build_env.projects / 'my-app' / 'src' / 'App.tsx').exists()


def test_dev_server_start_failure_errors_and_cleans_up(build_env, monkeypatch):
    def fail_popen(*a, **k):
        raise OSError('vite spawn failed')

    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', fail_popen)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert _kind(events[-1]) == 'error'
    assert events[-1]['error'] == kiro_integration.BUILD_FAILED_MESSAGE
    assert not any(e.get('status') == 'complete' for e in events)
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()
    assert build_env.killed == []


def _fail_final_preview(monkeypatch, build_env, where: str) -> None:
    """Make one step of the final preview restart raise.

    Everything up to and including v0 works; only the restart after it
    fails, at ``where``: the second spawn (the first is the build's own dev
    server), the kill of that first server, the Vite cache removal, the
    restart's install, or the readiness wait.
    """
    spawns: list = []

    def popen(*a, **k):
        spawns.append(a)
        if len(spawns) == 1:
            return build_env.fake_dev
        if where == 'spawn':
            raise OSError('final preview spawn failed')
        return FakeProc()

    def broken(*a, **k):
        raise RuntimeError(f'{where} failed')

    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', popen)
    monkeypatch.setattr(process_manager, 'restart_dev_server_after_change', REAL_RESTART)
    monkeypatch.setattr(process_manager, '_port_accepts', lambda port: True)
    if where == 'kill':
        monkeypatch.setattr(process_manager, 'kill_process_tree', broken)
    elif where == 'cache':
        monkeypatch.setattr(process_manager, '_remove_vite_cache', broken)
    elif where == 'wait':
        # The build's first server waits through the same helper; only the
        # final restart's wait (the second) fails.
        real_wait = process_manager._wait_for_preview
        waits: list = []

        def second_wait_raises(*a, **k):
            waits.append(a)
            if len(waits) > 1:
                broken()
            return real_wait(*a, **k)

        monkeypatch.setattr(process_manager, '_wait_for_preview', second_wait_raises)
    elif where == 'install':
        real_install = process_manager._run_install
        installs: list = []

        def second_install_raises(*a, **k):
            installs.append(a)
            if len(installs) > 1:
                raise RuntimeError('install failed')
            return real_install(*a, **k)

        monkeypatch.setattr(process_manager, '_run_install', second_install_raises)


@pytest.mark.parametrize('where', ['spawn', 'kill', 'cache', 'install', 'wait'])
def test_final_preview_error_after_v0_keeps_the_saved_build(build_env, monkeypatch, where):
    """M3: once v0 and the build metadata are written, an exception from the
    final preview restart (the second spawn, the kill, the cache removal, the
    install or the readiness wait) must not delete the project or announce
    a ready preview. It ends 'source saved, preview unavailable', then
    complete, and the project stays retriable."""
    import project_catalog
    import snapshot_service

    _fail_final_preview(monkeypatch, build_env, where)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    kinds = [_kind(e) for e in events]
    assert kinds[-4:] == ['version', 'restarting', 'preview_unavailable', 'complete'], events
    assert not any('error' in e for e in events), events
    assert kinds.count('preview_ready') == 1 and kinds.index('preview_ready') < kinds.index('version')
    assert 'Retry the preview' in events[-2]['message']
    assert events[-1] == {'status': 'complete', 'project_id': 'my-app'}

    folder = build_env.projects / 'my-app'
    assert (folder / 'src' / 'App.tsx').is_file()
    assert [v['version'] for v in snapshot_service._iter_versions(folder)] == [0]
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['port'] is None and entry['dev_process'] is None


def test_retry_after_a_failed_final_preview_spawn_starts_the_preview(build_env, monkeypatch, flask_app):
    """The 'preview unavailable' state left by a failed final spawn is
    retriable: the existing start endpoint launches a fresh preview."""
    import app as app_module

    _fail_final_preview(monkeypatch, build_env, 'spawn')
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)
    assert [_kind(e) for e in events][-2:] == ['preview_unavailable', 'complete'], events

    retried = FakeProc()
    monkeypatch.setattr(kiro_integration.subprocess, 'Popen', lambda *a, **k: retried)
    monkeypatch.setattr(process_manager, 'PROJECTS_DIR', build_env.projects)
    monkeypatch.setattr('preview_plugins.sync_preview_plugins', lambda p: None)
    monkeypatch.setattr(app_module, 'app_state', state)
    with flask_app.test_client() as client:
        response = client.post('/api/projects/my-app/start')

    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    entry = state.get_project('my-app')
    assert entry is not None
    assert entry['dev_process'] is retried and entry['port'] == body['port']
    assert body['url'] == f"http://localhost:{body['port']}"


def test_failure_cutting_v0_still_removes_the_partial_build(build_env, monkeypatch):
    """A real pre-save failure (v0 could not be written) still cleans up."""
    import project_catalog
    import snapshot_service

    def no_v0(*a, **k):
        raise OSError('disk full')

    monkeypatch.setattr(snapshot_service, 'create_version', no_v0)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert _kind(events[-1]) == 'error' and events[-1]['error'] == kiro_integration.BUILD_FAILED_MESSAGE
    assert not any(e.get('status') in ('version', 'complete') for e in events)
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()
    assert project_catalog.instance_id('my-app') is None


def test_cancel_after_v0_keeps_the_saved_build_and_stops_its_preview(build_env):
    """Closing the stream once v0 is saved stops the build's dev server but
    keeps the source, v0 and the catalog record, as a built project whose
    preview is retried from the start endpoint."""
    import project_catalog
    import snapshot_service

    state = AppState()
    gen = kiro_integration.build_project_stream({'name': 'My App', 'requirements': 'an app'}, state)()
    consumed = list(_until(gen, '"status": "version"'))
    assert any('"status": "version"' in c for c in consumed)

    gen.close()

    folder = build_env.projects / 'my-app'
    assert (folder / 'src' / 'App.tsx').is_file()
    assert [v['version'] for v in snapshot_service._iter_versions(folder)] == [0]
    assert project_catalog.instance_id('my-app') is not None
    entry = state.get_project('my-app')
    assert entry is not None and entry['status'] == 'built'
    assert entry['port'] is None and entry['dev_process'] is None
    assert build_env.fake_dev in build_env.killed


def test_kiro_exception_errors_and_cleans_up(build_env, monkeypatch):
    def exploding_kiro(prompt, cwd, app_state=None, **kw):
        raise RuntimeError('kiro fell over')
        yield  # pragma: no cover

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', exploding_kiro)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert _kind(events[-1]) == 'error'
    assert events[-1]['error'] == kiro_integration.BUILD_FAILED_MESSAGE
    assert not any(e.get('status') == 'complete' for e in events)
    assert state.get_project('my-app') is None
    assert not (build_env.projects / 'my-app').exists()
    assert build_env.fake_dev in build_env.killed


@pytest.mark.parametrize('error', [
    kiro_integration.BuildSuperseded('This project was removed or replaced while it was building.'),
    kiro_cli.KiroCliIncompatible('Kiro CLI 9.0.0 is newer than this version supports.'),
    kiro_cli.KiroAgentNotPrepared('Could not prepare the Kiro agent for this project.'),
], ids=lambda error: type(error).__name__)
def test_user_facing_kiro_failures_keep_their_message(build_env, monkeypatch, error):
    """Failures whose message tells the user what to do reach the stream as written."""
    def refusing_kiro(prompt, cwd, app_state=None, **kw):
        raise error
        yield  # pragma: no cover

    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', refusing_kiro)
    state = AppState()
    events = _run({'name': 'My App', 'requirements': 'an app'}, state)

    assert events[-1] == {'error': error.message}
    assert state.get_project('my-app') is None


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


def test_v3_generation_leaves_no_v3_thread_for_v2_reflection_or_chat(build_env, monkeypatch):
    from pathlib import Path
    import kiro_cli
    monkeypatch.setattr(kiro_integration, 'get_app_settings',
                        lambda: {**settings_service.BUILTIN_DEFAULTS, 'generation_engine': 'v3'})
    monkeypatch.setattr(kiro_cli, 'generation_engine_capabilities', lambda: {'v3': True})
    monkeypatch.setattr(kiro_cli, 'list_kiro_sessions', lambda cwd: pytest.fail('unexpected V3 session lookup'))

    def generate(prompt, cwd, app_state, **kwargs):
        assert kwargs['v3_generation'] and 'file tools only' in prompt
        (Path(cwd) / 'src' / 'App.tsx').write_text('export default () => "built"', encoding='utf-8')
        yield 'Created your app.'
    monkeypatch.setattr(kiro_integration, 'run_kiro_stream', generate)
    state = AppState()
    events = _run({'name': 'New App', 'requirements': 'an app'}, state)
    assert events[-1]['status'] == 'complete'
    project = state.get_project('new-app')
    assert project is not None and 'kiro_session_id' not in project
    assert build_env.reflection_calls[0]['resume_id'] is None


def test_v3_text_only_answer_does_not_register_template_as_a_completed_build(build_env, monkeypatch):
    import kiro_cli
    monkeypatch.setattr(kiro_integration, 'get_app_settings',
                        lambda: {**settings_service.BUILTIN_DEFAULTS, 'generation_engine': 'v3'})
    monkeypatch.setattr(kiro_cli, 'generation_engine_capabilities', lambda: {'v3': True})
    state = AppState()
    events = _run({'name': 'New App', 'requirements': 'an app'}, state)
    assert 'without changing the frontend source' in events[-1]['error']
    assert state.get_project('new-app') is None


def test_v3_unsupported_fails_before_reservation_or_npm(build_env, monkeypatch):
    import kiro_cli
    monkeypatch.setattr(kiro_integration, 'get_app_settings',
                        lambda: {**settings_service.BUILTIN_DEFAULTS, 'generation_engine': 'v3'})
    monkeypatch.setattr(kiro_cli, 'generation_engine_capabilities', lambda: {'v3': False})
    state = AppState()
    events = _run({'name': 'New App', 'requirements': 'an app'}, state)
    assert 'Switch generation back to V2' in events[-1]['error']
    assert not build_env.kiro_calls and not list(build_env.projects.iterdir())
