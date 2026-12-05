# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kiro CLI interaction: prompt loading, output parsing, build/chat/spec streaming."""

import re
import subprocess
import shutil
import tempfile
from datetime import datetime, UTC
from contextlib import closing
from pathlib import Path
from typing import Any

import local_server
from config import APP_VERSION, PROMPT_DIR, PROJECTS_DIR, logger
from project_files import authorized_project_root, iter_project_files, project_fingerprint
from sse import sse_event
from transcript_service import refresh_project_transcript
from errors import APP_LOG_HINT, InvalidRequest, UserFacingError, client_error_message
from screenshot_service import _SCREENSHOT_NAME_RE
from validation import validate_unlinked_project_path
import chat_log
import design_system_service
import kiro_thread
import project_catalog
import reference_image_service
from settings_service import (
    SettingsValidationError, create_project_settings, effective_project_settings,
    get_app_settings, update_project_metadata, validate_project_settings as validate_settings,
)
# Re-exported so existing importers keep working after the split:
# app.py (check_kiro_auth, list_kiro_models, list_kiro_agents),
# component_service/project_service (run_kiro_for_json), settings_service
# and architecture_service/code_validator/kiro_output (run_kiro_stream),
# plus the parser tests. The implementations moved to kiro_cli and
# kiro_parse.
from kiro_cli import (  # noqa: F401
    build_kiro_command, check_kiro_auth, list_kiro_models, list_kiro_agents,
    validate_model_choice, run_kiro_stream, run_kiro_for_json,
)
from kiro_parse import parse_kiro_output, extract_json_object, clean_kiro_output, discovery_prose  # noqa: F401


def load_prompt(name: str) -> str:
    """Load a prompt from the prompt directory"""
    prompt_file = PROMPT_DIR / f'{name}.txt'
    if prompt_file.exists():
        return prompt_file.read_text(encoding='utf-8')
    raise FileNotFoundError(f"Prompt '{name}' not found")


def _format_brand_colors(brand_colors: dict | None, component_lib: str) -> str:
    """Return library-specific brand color instructions for prompt injection.

    Args:
        brand_colors: Dict with 'primary', 'secondary', 'accent' hex values.
        component_lib: One of 'shadcn', 'mui', 'chakra', 'antd', 'cloudscape'.

    Returns:
        A formatted instruction string using the correct syntax for the selected library,
        or a generic default when brand_colors is empty/None.
    """
    if not brand_colors:
        return "Use a modern violet/purple color scheme as the default."

    primary = brand_colors.get('primary', '#8b5cf6')
    secondary = brand_colors.get('secondary', '#ec4899')
    accent = brand_colors.get('accent', '#06b6d4')

    common = (
        f"Use these brand colors throughout the application:\n"
        f"- Primary: {primary} (main buttons, headers, active states)\n"
        f"- Secondary: {secondary} (secondary buttons, highlights, gradients)\n"
        f"- Accent: {accent} (links, icons, subtle highlights)\n"
    )

    if component_lib == 'shadcn':
        return common + (
            f"\nApply using Tailwind arbitrary values:\n"
            f"- bg-[{primary}], text-[{primary}], border-[{primary}]\n"
            f"- Gradients: bg-gradient-to-r from-[{primary}] to-[{secondary}]\n"
            f"Also define CSS variables in :root for --primary, --secondary, --accent."
        )

    if component_lib == 'mui':
        return common + (
            f"\nApply via MUI's createTheme():\n"
            f"  palette: {{ primary: {{ main: '{primary}' }}, secondary: {{ main: '{secondary}' }}, info: {{ main: '{accent}' }} }}\n"
            f"Use sx prop: sx={{{{ backgroundColor: '{primary}', color: '#fff' }}}}\n"
            f"Do NOT use Tailwind classes.\n"
            f"IMPORTANT: Only override brand-specific colors (primary, secondary, info). Do NOT override "
            f"palette.background.default or palette.background.paper — MUI handles backgrounds "
            f"automatically for both light and dark modes based on palette.mode."
        )

    if component_lib == 'chakra':
        return common + (
            f"\nApply via extendTheme():\n"
            f"  colors: {{ brand: {{ 500: '{primary}', 600: darken({primary}) }}, secondary: {{ 500: '{secondary}' }}, accent: {{ 500: '{accent}' }} }}\n"
            f"Use style props: bg=\"brand.500\", color=\"white\"\n"
            f"Do NOT use Tailwind classes.\n"
            f"IMPORTANT: Only override brand-specific color tokens. Do NOT hardcode background colors — "
            f"Chakra's color mode system and semantic tokens handle backgrounds automatically for both light and dark modes."
        )

    if component_lib == 'antd':
        return common + (
            f"\nApply via ConfigProvider theme prop:\n"
            f"  theme={{{{ token: {{ colorPrimary: '{primary}', colorInfo: '{accent}' }} }}}}\n"
            f"Use component props and style prop for secondary color.\n"
            f"Do NOT use Tailwind classes.\n"
            f"IMPORTANT: Only override brand-specific tokens (colorPrimary, colorInfo). Do NOT override "
            f"colorBgLayout, colorBgContainer, or colorBgElevated — Ant Design's algorithm generates "
            f"the correct backgrounds automatically for both light and dark modes."
        )

    if component_lib == 'cloudscape':
        return common + (
            f"\nApply via CSS custom properties or Cloudscape theming API:\n"
            f"  --color-background-button-primary-default: {primary};\n"
            f"  --color-text-accent: {accent};\n"
            f"Use Cloudscape design tokens. Do NOT use Tailwind classes.\n"
            f"IMPORTANT: Only override brand-specific accent/button colors. Do NOT override background colors "
            f"(colorBackgroundLayoutMain, colorBackgroundContainerContent, etc.) — Cloudscape handles "
            f"backgrounds automatically for both light and dark modes via applyMode()."
        )

    return common


def _get_chat_context_prefix(project: dict, project_path: Path | None = None) -> str:
    """Build a design system context prefix for chat messages.

    Args:
        project: Project metadata dict from app_state.
        project_path: The project's authorized root, when the caller holds
            it; reference images are read from there, not from the entry.

    Returns:
        A context string to prepend to chat messages containing the library name,
        color mode, styling rules, and brand color instructions.
    """
    settings = effective_project_settings(project)
    component_lib = settings['component_lib']
    theme_mode = settings['theme_mode']
    brand_colors = settings['brand_colors']

    lib_rules = {
        'shadcn': 'Use ShadCN components with Tailwind CSS utility classes.',
        'mui': 'Use MUI components and sx prop for styling. Do NOT use Tailwind classes.',
        'chakra': 'Use Chakra UI components and style props. Do NOT use Tailwind classes.',
        'antd': 'Use Ant Design components and ConfigProvider for theming. Do NOT use Tailwind classes.',
        'cloudscape': 'Use Cloudscape components and design tokens. Do NOT use Tailwind classes.',
    }

    prefix = (
        f"[CONTEXT: Design System]\n"
        f"- Component library: {component_lib}\n"
        f"- Color scheme: {theme_mode} by default; the app must support both. The `dark` class on <html> is the source of truth (the builder toggles it live). Surface colours come from theme tokens, never hard-coded.\n"
        f"- {lib_rules.get(component_lib, lib_rules['cloudscape'])}\n"
        f"- The user selected {component_lib} at build time. Do NOT switch to a different component library. "
        f"If the user asks to change the design system, respond that this requires a new build with the desired library selected, "
        f"and do NOT generate code using a different library.\n"
    )

    design_system = design_system_service.resolve_for_settings(settings)
    if design_system:
        prefix += design_system_service.design_system_instructions(
            design_system, component_lib, _format_brand_colors) + "\n"
    elif brand_colors:
        prefix += _format_brand_colors(brand_colors, component_lib) + "\n"

    # Append reference images if available
    if project_path is None:
        project_path = Path(project.get('path', PROJECTS_DIR / project.get('id', '')))
    if project_path.exists():
        ref_ctx = reference_image_service.get_reference_image_context(project_path)
        if ref_ctx:
            prefix += ref_ctx

    # Demo data lives in data/*.json so the user can edit it without Kiro
    prefix += (
        "[CONTEXT: Demo Data]\n"
        "Sample/mock data belongs in JSON files under `data/` (sibling of `src/`), imported with "
        "`import x from '../data/x.json'`. Prefer arrays of flat objects. If you add or change sample "
        "data, put it there rather than hard-coding it in components.\n\n"
    )

    return prefix



def _exit_error(exit_code, exit_info: dict, consequence: str) -> str:
    """The chat error for a failed kiro-cli run, with kiro-cli's last line.

    kiro-cli prints why it stopped (signed out, "Session ... not found") as
    its last output; the bare exit code used to hide it.
    """
    tail = [line for line in (exit_info.get('output_tail') or []) if line]
    detail = f': {tail[-1]}' if tail else ''
    return f'Kiro exited with code {exit_code}{detail} — {consequence}'

def _conversation_project(project_id, app_state):
    project = app_state.get_project(project_id)
    root = authorized_project_root(project_id, project, projects_dir=PROJECTS_DIR)
    if root is None:
        return None
    if not project:
        app_state.set_project(project_id, {'id': project_id, 'path': str(PROJECTS_DIR / project_id), 'status': 'built',
                                           'has_conversation': False})
        project = app_state.get_project(project_id)
    return project, root


def chat_with_project(project_id, request_data, app_state):
    """Chat with Kiro to modify the project — returns a generator for SSE streaming.

    Args:
        project_id: The project identifier
        request_data: Dict with 'message', 'new_thread', 'screenshot' keys
        app_state: AppState instance
    """
    # Deferred on purpose. process_manager.restart_dev_server_after_change and
    # snapshot_service.create_version are monkeypatched on their home modules
    # by the build/chat test suites, so they must be looked up at call time;
    # code_validator imports this module (reflection -> run_kiro_stream), so a
    # module-level import here would close that cycle.
    from process_manager import restart_dev_server_after_change
    from snapshot_service import create_version
    from code_validator import ModifiedFileTracker, run_reflection_loop

    prepared = _conversation_project(project_id, app_state)
    if prepared is None:
        return None
    project, project_path = prepared

    message = request_data.get('message', '')
    user_prompt = message  # raw prompt, before context is prepended; used as the version label
    new_thread = request_data.get('new_thread', False)
    screenshot = request_data.get('screenshot', None)

    if not message:
        raise InvalidRequest('Message is required')

    settings = effective_project_settings(project)
    context_prefix = _get_chat_context_prefix(project, project_path)

    # If a screenshot is referenced, add context to the message for Kiro
    if screenshot:
        # The value is joined onto a path and interpolated into the agent's
        # prompt, so accept only a name this server generated (the same rule
        # screenshot_service applies when serving the file). An absolute path
        # or `..` would otherwise probe arbitrary host files and inject text.
        if not isinstance(screenshot, str) or not _SCREENSHOT_NAME_RE.fullmatch(screenshot):
            raise InvalidRequest('Invalid screenshot reference')
        screenshot_path = project_path / 'screenshots' / screenshot
        if screenshot_path.is_file() and validate_unlinked_project_path(screenshot_path, project_path):
            message = f"""{context_prefix}[Visual Reference: I've attached a screenshot of the current UI at screenshots/{screenshot}]

Please look at the screenshot to understand what I'm referring to.

User request: {message}

Note: The screenshot shows the current state of the app. Make changes based on what you see in the image."""
    elif context_prefix:
        message = context_prefix + message

    # Continue the project's own conversation unless a new thread was asked
    # for or none has been recorded yet (see kiro_thread).
    resume_id = kiro_thread.resume_id_for(project, new_thread)

    def generate():
        lock = kiro_thread.thread_lock(project_id)
        if not lock.acquire(blocking=False):
            # Only the error: a 'complete' would add a "no changes" line and
            # a "Kiro replied" notification for a run that never started.
            yield sse_event({'type': 'error', 'error': kiro_thread.BUSY_MESSAGE})
            return
        try:
            yield from _generate()
        finally:
            lock.release()

    def _generate():
        thread_status = 'new_thread' if not resume_id else 'resuming'
        yield sse_event({'status': 'processing', 'thread': thread_status})
        sessions_before = kiro_thread.sessions_before(str(project_path), resume_id)

        # Fingerprint before Kiro runs. A version is cut only when the run
        # actually changed project files — the rule Ask already applies — so a
        # question answered in Build mode, or a run that failed before writing
        # anything, leaves no empty version behind. The fingerprint ignores the
        # per-run agent file, ncfb/ state, .history and node_modules.
        before = project_fingerprint(project_path)

        def _changed() -> bool:
            return project_fingerprint(project_path) != before

        file_tracker = ModifiedFileTracker()
        output_tail: list[str] = []
        # The whole reply and every error, for the chat log (see chat_log).
        reply: list[str] = []
        errors: list[str] = []
        sent_at = chat_log.now_iso()
        kind = 'edit'

        def _log(version: dict | None) -> dict | None:
            """Record the run; returns the version as it now stands (see refresh_project_transcript)."""
            chat_log.append_entry(
                project_path, mode='edit', request=user_prompt, reply='\n'.join(reply),
                time=sent_at, version=version.get('version') if isinstance(version, dict) else None,
                files=file_tracker.get_modified_files(), errors=errors,
            )
            refolded = refresh_project_transcript(project_path, project.get('name') or project_id)
            return refolded if version is not None and refolded is not None else version

        def _cut_version(final_kind: str) -> dict:
            return create_version(
                project_path, user_prompt, final_kind,
                files_modified=file_tracker.get_modified_files(),
                summary='\n'.join(output_tail).strip() or None,
            )

        exit_info: dict = {}
        try:
            for line in run_kiro_stream(message, str(project_path), app_state, resume_id=resume_id,
                                        settings=settings, exit_info=exit_info):
                parsed = parse_kiro_output(line)
                if parsed:
                    if parsed.get('type') in ('file_write', 'file_edit'):
                        file_tracker.track(parsed.get('path', parsed.get('file', '')))
                    if parsed.get('type') == 'output' and parsed.get('text'):
                        output_tail.append(parsed['text'])
                        del output_tail[:-8]
                        if not chat_log.is_tool_line(parsed['text']):
                            reply.append(parsed['text'])
                    if parsed.get('error'):
                        kind = 'failed'
                        errors.append(str(parsed['error']))
                    yield sse_event(parsed)

            exit_code = exit_info.get('code')
            if exit_code not in (0, None):
                # kiro-cli failed: record the version as failed instead of a
                # normal edit and tell the user (the exit code used to be
                # discarded, so failed runs looked like successful edits).
                kind = 'failed'
                errors.append(_exit_error(exit_code, exit_info, 'the change may be incomplete'))
                yield sse_event({'type': 'error', 'error': errors[-1]})

            # Record (or forget) the thread before reflection, whose passes
            # start conversations of their own in this directory.
            lost = kiro_thread.record_thread(project, str(project_path), message, resume_id,
                                             sessions_before, exit_info)
            if lost:
                errors.append(lost)
                yield sse_event({'type': 'error', 'error': lost})

            # Mark that this project now has conversation history
            project['has_conversation'] = True

            # Run reflection/validation loop before cutting the version
            modified_files = file_tracker.get_modified_files()
            reflection = settings.get('reflection', {})
            if modified_files and reflection.get('enabled', True) and reflection.get('max_iterations', 3) > 0:
                for sse_line in run_reflection_loop(
                    project_path=str(project_path),
                    build_scope='ui-only',
                    modified_files=modified_files,
                    max_iterations=reflection.get('max_iterations', 3),
                    app_state=app_state,
                    settings=settings,
                    resume_id=kiro_thread.resume_id_for(project),
                ):
                    yield sse_line
        except GeneratorExit:
            # Client disconnected mid-run: still record what happened (if the
            # run changed anything) so it can be rewound. No yields allowed.
            errors.append('Stopped before Kiro finished')
            _log(_cut_version('failed') if _changed() else None)
            raise
        # SSE error boundary, deliberately broad: a raise would truncate the
        # stream, so the failure is delivered as an error event and the run
        # is still recorded as a `failed` version below.
        except Exception as e:  # noqa: BLE001
            kind = 'failed'
            logger.error('[CHAT] Change for %s failed: %s', project.get('id'), e, exc_info=True)
            shown = client_error_message(e, CHAT_FAILED_MESSAGE)
            errors.append(shown)
            yield sse_event({'error': shown})

        # One Kiro run that changed files = one version, success or not. A run
        # that changed nothing (a question, or a failure before any write) cuts
        # no version and needs no dev-server restart. `changed` is reported on
        # the complete event so the chat can say nothing was saved.
        changed = _changed()
        version = _log(_cut_version(kind) if changed else None)
        if changed:
            yield sse_event({'status': 'version', 'version': version})

            # Restart dev server so new deps and Vite's cache reflect the edit
            yield from restart_dev_server_after_change(project, project_path, 'CHAT')
        else:
            logger.info(f"[CHAT] No project files changed for {project.get('id')}; no version cut")

        yield sse_event({'status': 'complete', 'changed': changed})

    return generate


ASK_PROMPT_PREFIX = """You are answering a question about this project for a non-technical user.
Read whatever files you need, then reply in plain language (short paragraphs or a bulleted list; Markdown is fine).
Do NOT modify, create, or delete any file, and do NOT propose or run shell commands — this is a read-only question.
If the user is really asking for a change, describe what you would change and say they can press "Make this change".

Question: """


def ask_project(project_id, request_data, app_state):
    """Answer a question about the project without changing it — SSE generator.

    Runs Kiro with the read-only tool set (``read, glob, grep``) and a
    read-only prompt prefix, resumes the project's conversation when one
    exists so the answer knows what was built, and never cuts a version or
    restarts the dev server. As a belt-and-braces check the project
    fingerprint is compared before and after; if anything changed (it should
    not be possible) an ``edit`` version is cut so the change is inspectable
    and a ``warning`` event is emitted.
    """
    # Deferred on purpose: snapshot_service.create_version is monkeypatched on
    # its home module by tests; code_validator -> kiro_integration cycle.
    from snapshot_service import create_version
    from code_validator import ModifiedFileTracker

    prepared = _conversation_project(project_id, app_state)
    if prepared is None:
        return None
    project, project_path = prepared

    question = (request_data.get('message') or '').strip()
    if not question:
        raise InvalidRequest('Message is required')
    if len(question) > 4000:
        raise InvalidRequest('Question is too long (4,000 characters max)')

    settings = effective_project_settings(project)
    prompt = _get_chat_context_prefix(project, project_path) + ASK_PROMPT_PREFIX + question
    # Continue the project's conversation so the answer knows what was built.
    # With none recorded the question runs in a conversation of its own, which
    # is never recorded: Ask must not become the edit thread.
    resume_id = kiro_thread.resume_id_for(project)

    def generate():
        lock = kiro_thread.thread_lock(project_id)
        if not lock.acquire(blocking=False):
            yield sse_event({'error': kiro_thread.BUSY_MESSAGE})
            return
        try:
            yield from _generate()
        finally:
            lock.release()

    def _generate():
        yield sse_event({'status': 'processing', 'mode': 'ask'})
        before = project_fingerprint(project_path)
        tracker = ModifiedFileTracker()
        answer: list[str] = []
        errors: list[str] = []
        sent_at = chat_log.now_iso()
        exit_info: dict = {}

        def _log(version: dict | None = None) -> dict | None:
            """Record the question; returns the version as it now stands (see refresh_project_transcript)."""
            chat_log.append_entry(
                project_path, mode='ask', request=question, reply='\n'.join(answer).strip(),
                time=sent_at, version=version.get('version') if isinstance(version, dict) else None,
                files=tracker.get_modified_files() if version else [], errors=errors,
            )
            refolded = refresh_project_transcript(project_path, project.get('name') or project_id)
            return refolded if version is not None and refolded is not None else version

        try:
            for line in run_kiro_stream(prompt, str(project_path), app_state, resume_id=resume_id,
                                        settings=settings, read_only=True, exit_info=exit_info):
                parsed = parse_kiro_output(line)
                if not parsed:
                    continue
                if parsed.get('type') in ('file_write', 'file_edit'):
                    tracker.track(parsed.get('path', parsed.get('file', '')))
                if parsed.get('type') == 'output' and parsed.get('text'):
                    # kiro-cli 2.21 prints tool progress as "[tool] ..." lines; they are
                    # streamed as events but kept out of the answer body.
                    if not chat_log.is_tool_line(parsed['text']):
                        answer.append(parsed['text'])
                if parsed.get('error'):
                    errors.append(str(parsed['error']))
                yield sse_event(parsed)
        except GeneratorExit:
            # Client disconnected: keep the partial answer. No yields allowed.
            errors.append('Stopped before Kiro finished')
            _log()
            raise
        except Exception as e:  # noqa: BLE001 - surfaced to the client as an event
            logger.error('[ASK] Question for %s failed: %s', project.get('id'), e, exc_info=True)
            shown = client_error_message(e, ASK_FAILED_MESSAGE)
            errors.append(shown)
            yield sse_event({'error': shown})
        else:
            exit_code = exit_info.get('code')
            if exit_code not in (0, None):
                errors.append(_exit_error(exit_code, exit_info, 'the answer may be incomplete'))
                yield sse_event({'error': errors[-1]})
            lost = kiro_thread.record_thread(project, str(project_path), prompt, resume_id, None, exit_info)
            if lost:
                errors.append(lost)
                yield sse_event({'error': lost})

        version = None
        if project_fingerprint(project_path) != before:
            version = create_version(project_path, 'Unexpected change during Ask', 'edit',
                                     files_modified=tracker.get_modified_files(),
                                     summary='\n'.join(answer[-8:]).strip() or None)
            errors.append(f"Files changed during Ask; saved as v{version.get('version')} so you can rewind.")
        version = _log(version)
        if version is not None:
            yield sse_event({'status': 'warning', 'version': version, 'message': errors[-1]})

        final = {'status': 'complete', 'answer': '\n'.join(answer).strip()}
        yield sse_event(final)

    return generate


def generate_spec(project_id, request_data, app_state):
    """Generate a spec document using Kiro — returns a generator for SSE streaming."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None  # caller handles 404

    # Gather source code
    src_path = project_path / 'src'
    code_content = []

    if src_path.exists():
        for file in src_path.rglob('*'):
            if (file.is_file() and file.suffix in ['.tsx', '.ts', '.jsx', '.js', '.css']
                    and validate_unlinked_project_path(file, project_path)):
                try:
                    content = file.read_text(encoding="utf-8", errors="replace")
                    rel_path = file.relative_to(project_path)
                    code_content.append(f"// File: {rel_path}\n{content}")
                except OSError as exc:
                    logger.debug('generate_spec: ignoring %s', exc, exc_info=True)

    all_code = "\n\n".join(code_content)
    system_prompt = load_prompt('generate_spec')
    full_prompt = f"{system_prompt}\n\nAnalyze this application and generate a spec:\n\n{all_code}"

    # A project on disk but not yet registered in this process (after a
    # relaunch, before the list reloads) still takes its tool trust and agent
    # from the catalog, never from the app defaults.
    settings = effective_project_settings(project or {'id': project_id, 'path': str(project_path)})

    def generate():
        for line in run_kiro_stream(full_prompt, str(project_path), app_state, settings=settings):
            clean_line = clean_kiro_output(line)
            if clean_line:
                yield sse_event({'text': clean_line + chr(10)})
        yield sse_event({'done': True})

    return generate


def working_backwards_stream(request_data, app_state):
    """Working backwards discovery mode using Kiro — returns a generator for SSE streaming."""

    user_input = request_data.get('input', '')
    conversation = request_data.get('conversation', [])

    system_prompt = load_prompt('working_backwards')

    # Build conversation history
    history = "\n".join([f"{m['role']}: {m['content']}" for m in conversation])
    if history:
        full_prompt = f"{system_prompt}\n\nConversation so far:\n{history}\n\nuser: {user_input}\n\nRespond as the assistant:"
    else:
        full_prompt = f"{system_prompt}\n\nuser: {user_input}\n\nRespond as the assistant:"

    temp_dir = tempfile.mkdtemp()

    # Discovery runs before a project exists: apply the app defaults, letting
    # the build screen override model/effort/agent/trust for the session.
    try:
        settings = validate_settings(request_data.get('settings') or {}, base=get_app_settings())
    except SettingsValidationError as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise InvalidRequest(str(e)) from e

    def generate():
        try:
            for line in discovery_prose(run_kiro_stream(full_prompt, temp_dir, app_state, settings=settings)):
                yield sse_event({'text': line + '\n'})
            yield sse_event({'done': True})
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    return generate


def set_initial_color_scheme(project_path: Path, theme_mode: str) -> None:
    """Put the project's default colour scheme on <html> in index.html.

    The generated app treats the ``dark`` class on <html> as the single source
    of truth (see the template's src/index.css and useColorScheme hook); the
    builder's preview toggle flips that class live. Setting the initial class
    here, deterministically, means Kiro never has to.
    """
    index_html = project_path / 'index.html'
    try:
        html = index_html.read_text(encoding='utf-8')
    except OSError:
        return
    match = re.search(r'<html\b[^>]*>', html)
    if not match:
        return
    tag = match.group(0)
    new_tag = re.sub(r'\s+class="[^"]*"', '', tag)
    if theme_mode == 'dark':
        new_tag = new_tag[:-1] + ' class="dark">'
    if new_tag != tag:
        index_html.write_text(html.replace(tag, new_tag, 1), encoding='utf-8')

# =============================================================================
# Project build: request validation in build_project_stream, then one private
# function per phase. All phases stay in this module so the test suites can
# keep monkeypatching kiro_integration.run_kiro_stream / PROJECTS_DIR and the
# shared stdlib modules. Imports of code_validator stay deferred (call-time)
# because code_validator imports this module; imports of process_manager,
# snapshot_service, validation and config.FRONTEND_TEMPLATE_DIR stay deferred
# because the test suites monkeypatch those names on their home modules.
# =============================================================================

class _BuildRun:
    """Mutable lifecycle state shared by the build phases and cleanup.

    ``created_here`` / ``owned_project`` record what this request reserved
    (and therefore what cleanup may delete); ``instance_id`` is the catalog
    record created with the reservation, checked before every later write;
    ``project_path`` / ``dir_identity`` are the reserved folder and its
    ``[st_dev, st_ino]``, checked with it; ``completed`` flips only after the
    finalize phase so ``_cleanup_partial_build`` is a no-op for a successful
    build; ``saved`` flips as soon as v0 exists, after which cleanup stops
    the preview but never deletes the project; ``dev_process`` is the
    build's first dev server and ``spawned`` every dev server this build
    started (that one and the final restart's), the only processes its
    cleanup stops once v0 is saved.
    """

    def __init__(self) -> None:
        self.created_here = False
        self.completed = False
        self.saved = False
        self.dev_process: Any = None
        self.spawned: list[Any] = []
        self.owned_project: dict[str, Any] | None = None
        self.instance_id: str | None = None
        self.project_path: Path | None = None
        self.dir_identity: list[int] | None = None


def _owns_reserved_directory(run: _BuildRun) -> bool:
    """True while the folder at the reserved path is still the one reserved.

    A folder moved away and replaced outside the app keeps the path, the
    state entry and the catalog record, but not the directory identity.
    An identity that is unknown, at reservation or now (no inode number, or
    a failing stat), never matches: ownership that cannot be established is
    not ownership.
    """
    return (run.dir_identity is not None and run.project_path is not None
            and project_catalog.same_directory(run.dir_identity, run.project_path))


# What the build, chat and Ask streams report for an unexpected failure; the
# exception itself is in the backend log. The chat and Ask texts are also
# recorded in the chat log, and so in TRANSCRIPT.md.
BUILD_FAILED_MESSAGE = f'The build failed unexpectedly. {APP_LOG_HINT}'
CHAT_FAILED_MESSAGE = f'The change failed unexpectedly. {APP_LOG_HINT}'
ASK_FAILED_MESSAGE = f'Ask failed unexpectedly. {APP_LOG_HINT}'


class BuildSuperseded(UserFacingError, RuntimeError):
    """The build can no longer establish that it owns the project it reserved:
    the project was deleted or replaced under its id, or its folder's
    identity cannot be read."""


def _build_owns_project(run: _BuildRun, app_state, safe_name: str) -> bool:
    """True while this build still owns ``safe_name``.

    The registered state entry, the catalog instance and the folder itself
    (its directory identity, so a folder replaced outside the app is caught
    too) must still be the ones reserved.
    """
    with app_state.project_lock(safe_name):
        owns_entry = run.owned_project is not None and app_state.get_project(safe_name) is run.owned_project
        owns_record = run.instance_id is not None and project_catalog.instance_id(safe_name) == run.instance_id
        owns_dir = _owns_reserved_directory(run)
    return owns_entry and owns_record and owns_dir


def _require_build_ownership(run: _BuildRun, app_state, safe_name: str) -> None:
    """Raise BuildSuperseded unless this build still owns ``safe_name``.

    Delete, rename and duplicate refuse a project that is still building, so
    this does not fire in normal use. It guards the app's own steps after a
    long one (npm install, the Kiro run, each reflection pass) against a
    project that was removed and recreated under the same id meanwhile, or
    replaced outside the app. It runs between steps: what Kiro itself wrote
    during a run, before the change was noticed, stays where it was written.
    """
    if not _build_owns_project(run, app_state, safe_name):
        logger.warning(f"[BUILD] {safe_name} was removed or replaced during its build; "
                       "discarding the rest of the build")
        raise BuildSuperseded('This project was removed or replaced while it was building, so the '
                              'build stopped. Files Kiro wrote before that was noticed may remain.')


def _own_processes(run: _BuildRun) -> list[Any]:
    """The dev servers this build started, newest first (the final restart's,
    then the first one)."""
    procs: list[Any] = []
    for proc in (*reversed(run.spawned), run.dev_process):
        if proc is not None and all(proc is not seen for seen in procs):
            procs.append(proc)
    return procs


def _cleanup_partial_build(run: _BuildRun, app_state, safe_name: str, project_path: Path) -> None:
    """Clean up only this request's incomplete resources.

    Runs in build_project_stream's ``finally``, so it is reachable from every
    early return, any raised exception, AND the GeneratorExit path (client
    cancelled the build). Must stay a no-op on success: a completed build's
    project is preserved.

    Once the build is ``saved`` (v0 is on disk) the project is the user's:
    only the dev servers this build started are stopped, and the entry it
    registered becomes a ``built`` project, which the start endpoint can
    retry. A preview such a retry started meanwhile is not this build's and
    is left running. Nothing is deleted. If the folder at the path is no
    longer provably the one reserved (replaced outside the app, or its
    identity unreadable), or its catalog record is no longer this build's,
    the entry is dropped instead, so the folder there is not adopted as
    this project. A version published by another request (opening the
    project while it builds publishes an ``Imported`` v0), or a history
    that cannot be read, keeps the folder this build created the same way.
    """
    # Deferred on purpose: tests monkeypatch process_manager.kill_process_tree.
    from process_manager import kill_process_tree
    from snapshot_service import has_published_version

    if run.completed:
        return
    own = _own_processes(run)
    stop = list(own)
    if not run.saved:
        # Before v0 the project is deleted below together with its entry: a
        # server a start put on that entry while it was building would
        # outlive its folder, so it goes with it, as on delete.
        entry_proc = (run.owned_project or {}).get('dev_process')
        if entry_proc is not None and all(entry_proc is not proc for proc in stop):
            stop.insert(0, entry_proc)
    for proc in stop:
        if getattr(proc, 'returncode', None) is not None:
            # Already stopped and reaped (the restart stops the servers it
            # replaces): its ID may belong to another process by now, such
            # as the preview a retry started, so it is not signalled again.
            continue
        try:
            kill_process_tree(proc)
        # Deliberately broad: this is the build's `finally`; a raise here
        # would mask the original failure and skip the state/directory
        # cleanup that follows.
        except Exception as exc:  # noqa: BLE001
            logger.debug('build cleanup: kill ignored %s', exc, exc_info=True)
    # Under the lifecycle lock so Home's discovery cannot re-register
    # the directory between removing the state and deleting the files.
    with app_state.project_lock(safe_name):
        current_project = app_state.get_project(safe_name)
        # Checked under the lock the start endpoint holds while it publishes
        # its baseline, so a version it published is seen here.
        if run.saved or (run.created_here and has_published_version(project_path)):
            owned = run.owned_project if current_project is run.owned_project else None
            if not (_owns_reserved_directory(run)
                    and project_catalog.instance_id(safe_name) == run.instance_id):
                # v0 left with the folder that was moved away (or the folder
                # cannot be verified, or its record was removed or replaced).
                # The one at this path is not provably this build's: drop the
                # entry (and its Kiro session) rather than describe that
                # folder with it. The record stays; its identity grants the
                # folder at the path nothing.
                if owned is not None:
                    app_state.remove_project(safe_name)
                logger.warning(f"[BUILD] {safe_name}: the saved folder or its record was replaced outside "
                               "the app or cannot be verified; leaving the folder at its path in place")
                return
            if owned is not None:
                owned.update({'status': 'built', 'has_conversation': True})
                preview = owned.get('dev_process')
                # ``stop`` is ``own`` once saved; it also holds a server a
                # start put on the entry, stopped above when only a version
                # another request published keeps the folder.
                if preview is None or any(preview is proc for proc in stop):
                    owned.update({'port': None, 'dev_process': None})
            logger.info(f"[BUILD] {safe_name} was saved before the build stopped; keeping it")
            return
        if run.owned_project is not None and current_project is run.owned_project:
            app_state.remove_project(safe_name)
        # Only a folder still carrying this build's catalog instance is ours
        # to delete; a project created under the same id since then is not,
        # and neither is a folder put at this path outside the app (a
        # different directory identity).
        record_is_ours = (run.instance_id is not None
                          and project_catalog.instance_id(safe_name) == run.instance_id)
        deletable = (run.created_here and record_is_ours and project_path.exists()
                     and (current_project is None or current_project is run.owned_project))
        if deletable and not _owns_reserved_directory(run):
            logger.warning(f"[BUILD] {safe_name}: the folder was replaced outside the app; "
                           "leaving it in place")
            deletable = False
        if deletable:
            try:
                shutil.rmtree(project_path)
            except OSError as exc:
                logger.warning(f"[BUILD] Could not remove partial project {safe_name}: {exc}")
        if record_is_ours:
            try:
                project_catalog.remove(safe_name, instance_id=run.instance_id)
            except OSError as exc:
                logger.warning(f"[BUILD] Could not remove the catalog record of {safe_name}: {exc}")


def _reserve_build_directory(run: _BuildRun, app_state, safe_name: str, project_name: str,
                             project_path: Path, requirements: str, settings: dict) -> bool:
    """Phase 1: reserve the directory and register this request's state together.

    Home's list_projects() registers any unowned directory it finds as a
    finished project; registering late let a backgrounded build be adopted
    during npm install, and cancel then left it behind. The lock is not held
    across install or the Kiro run. Returns False when the name is taken.
    """
    with app_state.project_lock(safe_name):
        if project_path.exists() or app_state.get_project(safe_name) is not None:
            return False
        try:
            project_path.mkdir()
        except FileExistsError:
            # Lost a same-name race with a concurrent build: the
            # other request owns the directory — do not touch it.
            return False
        # The folder just created; its identity binds the record's trust to
        # it and is checked, with the instance id, before every later write.
        dir_identity = project_catalog.directory_identity(project_path)
        if dir_identity is None:
            # Without it no later check could tell this folder from one put
            # here outside the app, so the build writes nothing. It removes
            # nothing either: the lock does not stop another program, and
            # without an identity the folder at the path cannot be shown to
            # be the one just created, so even an empty-folder rmdir could
            # remove someone else's.
            logger.warning(f"[BUILD] {safe_name}: the file system reports no directory identity; "
                           "refusing to build into a folder that cannot be verified, and leaving it in place")
            raise BuildSuperseded('The build stopped before writing anything: the file system did not '
                                  'report an identity for the new project folder, so the build could not '
                                  'verify that the folder stays its own. The folder is left in place; '
                                  'delete it before using this name again.')
        # A fresh catalog record: the trust chosen for this build, and the
        # instance id every later write of this build is checked against.
        try:
            record = project_catalog.create(safe_name, tool_trust=settings['tool_trust'],
                                            agent=settings['agent'], dir_identity=dir_identity)
        except OSError:
            try:
                project_path.rmdir()
            except OSError as exc:
                logger.warning(f"[BUILD] Could not remove the reserved folder {safe_name}: {exc}")
            raise
        run.instance_id = record['instance_id']
        run.project_path = project_path
        run.dir_identity = dir_identity
        run.created_here = True
        run.owned_project = {
            'id': safe_name,
            'name': project_name,
            'safe_name': safe_name,
            'path': str(project_path),
            'requirements': requirements,
            'component_lib': settings['component_lib'],
            'build_scope': 'ui-only',
            'status': 'building',
            'port': None,
            'dev_process': None,
            'theme_mode': settings['theme_mode'],
            'brand_colors': settings['brand_colors'],
            'model': settings['model'],
            'settings': settings,
        }
        app_state.set_project(safe_name, run.owned_project)
    return True


def _copy_template(project_path: Path, settings: dict) -> None:
    """Phase 2: copy the UI-only template and scaffold the initial state."""
    # Deferred on purpose: the build tests monkeypatch config.FRONTEND_TEMPLATE_DIR
    # to point at a fixture template.
    from config import FRONTEND_TEMPLATE_DIR

    shutil.copytree(FRONTEND_TEMPLATE_DIR, project_path, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('node_modules', '.git'))
    # The packaged template loses dotfiles (electron-builder's glob), so the
    # demo-data directory referenced by tsconfig is created explicitly.
    (project_path / 'data').mkdir(exist_ok=True)
    set_initial_color_scheme(project_path, settings.get('theme_mode', 'light'))


def _install_dependencies(project_path: Path, warnings: list[str] | None = None) -> str | None:
    """Phase 3: run npm install. Returns the npm path, or None when npm is missing.

    An install *failure* is deliberately not fatal — Kiro's run installs the
    component library itself and the dev-server restart at the end installs
    again — but it is reported: its message is appended to ``warnings`` for
    the stream to show, so an offline or proxied machine learns why.
    """
    # Deferred on purpose: tests monkeypatch process_manager.find_npm_executable.
    from process_manager import INSTALL_TIMEOUT_S, _run_install, find_npm_executable

    npm_path = find_npm_executable()
    if not npm_path:
        logger.error("[BUILD] npm not found - cannot proceed")
        return None

    failure = _run_install([npm_path, 'install'], project_path, 'BUILD', INSTALL_TIMEOUT_S)
    if failure and warnings is not None:
        warnings.append(f'{failure.message} The build will continue and install again when it finishes.')
    return npm_path


# How long the build waits for its first dev server before going on (the old
# fixed wait), and how many fresh ports it tries when another program
# answers on the one it was given.
FIRST_PREVIEW_WAIT_S = 5.0
FIRST_PREVIEW_ATTEMPTS = 3


def _start_dev_server(run: _BuildRun, project_path: Path, npm_path: str) -> int:
    """Phase 4: start the Vite dev server on a free port and wait for it.

    Returns the port preview_ready names. It is never a port on which
    another program was seen answering: a port taken before the spawn, or a
    listener outside this server's process group while it starts, gets this
    server stopped and a fresh port tried. A server that exits or is still
    starting at the deadline is kept, as before, without proof that it
    serves: the renderer shows the URL only after the final restart, which
    starts a server on this port again and checks it the same way.
    """
    # Deferred on purpose: process_manager -> kiro_integration cycle, and
    # tests monkeypatch these process_manager helpers.
    from process_manager import (
        _find_free_port, _port_accepts, _port_in_use, _port_taken, _wait_for_preview, kill_process_tree,
    )

    logger.info("[BUILD] Starting dev server...")
    failure = None
    for _ in range(FIRST_PREVIEW_ATTEMPTS):
        port = _find_free_port()
        logger.info(f"[BUILD] Using port {port}")
        failure = _port_taken(port)
        if failure:
            continue
        # --strictPort: if another program took the port meanwhile, Vite exits
        # instead of serving the next port while preview_ready names this one.
        run.dev_process = subprocess.Popen(
            [npm_path, 'run', 'dev', '--', '--port', str(port), '--strictPort', '--host', '127.0.0.1'],
            cwd=str(project_path),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True
        )
        run.spawned.append(run.dev_process)
        local_server.report_group_started(run.dev_process)
        failure = _wait_for_preview(run.dev_process, port, FIRST_PREVIEW_WAIT_S)
        if failure is None:
            logger.info(f"[BUILD] Standard server ready on port {port}")
            return port
        # A server that exited while something still answers on its port
        # lost the port (to a listener lsof may not see): try another one.
        lost_port = failure.kind == 'PortInUse' or (failure.kind == 'PreviewExited' and _port_accepts(port))
        if not lost_port:
            logger.warning(f"[BUILD] {failure.message} The build goes on; the final restart starts it again.")
            return port
        failure = _port_in_use(port)
        logger.warning(f"[BUILD] {failure.message} Trying another port.")
        if getattr(run.dev_process, 'returncode', None) is None:
            kill_process_tree(run.dev_process)
        # Otherwise the readiness wait has already reaped it (and reported
        # its group stopped): its ID may be another process's by now, so it
        # is not signalled.
        run.dev_process = None
    raise failure or RuntimeError('no port for the preview server')


def _compose_build_prompt(project_path: Path, requirements: str,
                          settings: dict, reference_images: list) -> str:
    """Phase 5a: assemble the Kiro build prompt.

    Also persists reference images sent with the build request so the prompt
    (and later edits) can use them.
    """
    component_lib = settings['component_lib']

    build_scope_instructions = _get_build_scope_instructions('ui-only', component_lib)

    # Design system (if the project references one) supersedes bare brand colors
    design_system = design_system_service.resolve_for_settings(settings)
    if design_system:
        brand_colors_instructions = design_system_service.design_system_instructions(
            design_system, component_lib, _format_brand_colors)
    else:
        brand_colors_instructions = _format_brand_colors(settings['brand_colors'], component_lib)

    # Persist reference images sent with the build request first, so the
    # section below lists them.
    for ref in (reference_images or [])[:reference_image_service.MAX_REFERENCES]:
        if isinstance(ref, dict):
            _, ref_err = reference_image_service.save_reference_image_to_path(
                project_path, ref.get('image', ''), ref.get('description', ''))
            if ref_err:
                logger.warning(f"[BUILD] Skipping reference image: {ref_err}")

    # The reference images go inside the requirements, before the template's
    # closing "Build this application now." line: each note is the user's
    # instruction for its image. Appended after the closing line, they read as
    # an afterthought and were treated as a style hint (a note asking for a
    # landing page got none).
    ref_img_context = reference_image_service.get_reference_image_context(project_path, for_build=True)
    if ref_img_context:
        requirements = requirements.rstrip() + '\n' + ref_img_context

    kiro_prompt = load_prompt('kiro_build').format(
        requirements=requirements,
        component_lib=component_lib,
        build_scope='ui-only',
        build_scope_instructions=build_scope_instructions,
        brand_colors_instructions=brand_colors_instructions,
        theme_mode=settings['theme_mode']
    )

    return kiro_prompt


def _frontend_file_states(project_path: Path) -> dict[str, tuple[int, int]]:
    """Track actual template edits independently of the engine's terminal output."""
    files = {}
    for path, rel in iter_project_files(project_path):
        if rel.parts[0] == 'src' or rel.as_posix() == 'index.html':
            info = path.stat()
            files[rel.as_posix()] = (info.st_size, info.st_mtime_ns)
    return files


def _stream_kiro_build(kiro_prompt: str, project_path: Path, app_state, settings: dict, file_tracker,
                       result: dict | None = None, reply: list[str] | None = None, *, v3_generation: bool = False):
    """Phase 5b: run Kiro and stream its parsed events. Returns the exit code.

    run_kiro_stream is resolved as a module global at call time so the build
    suites can monkeypatch kiro_integration.run_kiro_stream. Closing this
    generator (client cancelled) closes the inner stream, whose ``finally``
    kills and reaps the kiro-cli child. When ``result`` is given, it receives
    run_kiro_stream's exit info: ``code``, ``model_used`` (the real model id
    kiro-cli used) and ``output_tail``. When ``reply`` is given, Kiro's text
    output (without ``[tool]`` lines) is appended to it for the chat log.
    """
    exit_info: dict = {}
    with closing(run_kiro_stream(
        kiro_prompt, str(project_path), app_state, settings=settings,
        exit_info=exit_info, v3_generation=v3_generation,
    )) as kiro_stream:
        for line in kiro_stream:
            parsed = parse_kiro_output(line)
            if parsed:
                if parsed.get('type') in ('file_write', 'file_edit'):
                    file_tracker.track(parsed.get('path', parsed.get('file', '')))
                if (reply is not None and parsed.get('type') == 'output' and parsed.get('text')
                        and not chat_log.is_tool_line(parsed['text'])):
                    reply.append(parsed['text'])
                yield sse_event(parsed)
    if result is not None:
        # model_used for the build metadata; code and output_tail for the
        # error message and for recording the build's conversation.
        result.update(exit_info)
    return exit_info.get('code')


def _run_build_reflection(project_path: Path, modified_files: list, settings: dict, app_state,
                          resume_id: str | None = None, owns_project=None):
    """Phase 6: reflection/validation loop, honoring the project's settings.

    ``resume_id`` is the build's conversation, so the fix passes continue it.
    ``owns_project`` is checked before each validation and fix pass, which
    run the project's compiler and Kiro in the folder.
    """
    # Deferred on purpose: code_validator imports this module (cycle), and tests
    # monkeypatch code_validator.run_reflection_loop.
    from code_validator import run_reflection_loop

    reflection = settings.get('reflection', {})
    if modified_files and reflection.get('enabled', True) and reflection.get('max_iterations', 3) > 0:
        yield from run_reflection_loop(
            project_path=str(project_path),
            build_scope='ui-only',
            modified_files=modified_files,
            max_iterations=reflection.get('max_iterations', 3),
            app_state=app_state,
            settings=settings,
            resume_id=resume_id,
            owns_project=owns_project,
        )


def _finalize_build(run: _BuildRun, project_path: Path, safe_name: str, file_tracker, app_state,
                    model_used: str | None = None, effort_selected: str = '',
                    chat_entry: dict | None = None):
    """Phase 7: cut v0, restart the dev server, and mark the build complete.

    ``run.completed`` flips before the final event so a disconnect at the last
    yield no longer counts as a partial build for cleanup. Each write is
    preceded by an ownership check (``_require_build_ownership``). ``chat_entry``
    (``request``, ``reply``, ``time``) is written to the chat log with the
    version just cut; a failed build is removed, so it is never logged.

    A preview that cannot start does not fail the build: the source and v0
    are kept and the restart yields ``preview_unavailable`` before
    ``complete``, so the client offers a retry instead of announcing a ready
    app. ``run.saved`` flips as soon as v0 is published, at the rename
    itself (create_version's ``on_published``), so no later failure (inside
    create_version after the rename, the chat log or metadata write, the
    restart, a disconnect) removes the project (see
    ``_cleanup_partial_build``). A failed metadata write is a stream
    warning. The chat log writer logs and drops its own filesystem errors,
    so those reach the log only; anything else it raises is a warning.

    The restart checks ownership before its cache removal, install and
    spawn, and ownership is checked again after the restart and once more
    immediately before the build is marked complete, after any
    ``preview_unavailable`` (the client can hold the stream at that event),
    so a folder replaced meanwhile is neither used nor adopted. A restart
    that stopped at a check which passes again by then (a stat that failed
    once, or a folder moved away and back) has stopped the first server and
    started none: ``preview_unavailable`` says so.
    """
    # v0: the initial build, cut after reflection and before the dev-server restart.
    # Deferred on purpose: tests monkeypatch snapshot_service.create_version.
    from snapshot_service import create_version
    _require_build_ownership(run, app_state, safe_name)

    def v0_published() -> None:
        # Called by create_version right after the rename that publishes
        # v0, before its own bookkeeping: whatever raises after that, v0
        # exists and cleanup must keep it. Also called when the rename
        # raised but v0 may exist anyway (its directory is there, or that
        # could not be checked). Nothing reads the history back to find
        # out, so an unreadable history cannot hide v0.
        run.saved = True

    version = create_version(project_path, 'Initial build', 'build',
                             files_modified=file_tracker.get_modified_files(),
                             on_published=v0_published)
    # v0 exists: from here on the source and v0 are the user's, whatever
    # happens to the writes below, the preview or the stream.
    run.saved = True
    version_number = version.get('version') if isinstance(version, dict) else None
    warnings: list[str] = []
    if chat_entry is not None:
        _require_build_ownership(run, app_state, safe_name)
        try:
            chat_log.append_entry(
                project_path, mode='build', request=chat_entry.get('request', ''),
                reply=chat_entry.get('reply', ''), time=chat_entry.get('time'),
                version=version_number, files=file_tracker.get_modified_files(),
            )
        # Deliberately broad: v0 is saved, so a lost chat-log entry never
        # fails (and removes) the build. append_entry logs and drops its
        # own filesystem errors without raising, so those show no warning;
        # anything else it raises (text it cannot encode) is a warning.
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[BUILD] {safe_name}: could not record the build in the chat log: {exc}")
            warnings.append('The first version is saved, but the build could not be added to the chat history.')
    _require_build_ownership(run, app_state, safe_name)
    try:
        # Resolve the effort kiro-cli effectively ran at. An explicit build-screen
        # choice wins; otherwise kiro-cli's default is per-model (chat.modelDefaults),
        # so look it up for the model actually used. None means "unknown / CLI
        # built-in default" — the session log records modelId but never effort.
        effort_used = (effort_selected or '').strip() or None
        if effort_used is None and model_used:
            from kiro_cli import _kiro_default_effort_for_model
            effort_used = _kiro_default_effort_for_model(model_used) or None
        # Complete the build metadata: finish time, the version just cut, the model
        # kiro-cli actually used, and the effort it effectively ran at (both None
        # fall back to the configured settings already stored flat).
        update_project_metadata(project_path, {
            'creation_complete': datetime.now(UTC).isoformat(),
            'project_version': version_number,
            'model_used': model_used,
            'effort_used': effort_used,
        })
    # Deliberately broad: as above, the metadata is informational and v0 is
    # saved; a failed write must not fail (and remove) the build.
    # The write goes to ncfb/project.json, so a full disk or a permission
    # problem is named; the exception itself, which can name local paths,
    # stays in the log.
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[BUILD] {safe_name}: could not record the build metadata: {exc}", exc_info=True)
        warnings.append('The first version is saved, but the build details could not be recorded. '
                        f'{client_error_message(exc, APP_LOG_HINT)}')
    yield sse_event({'status': 'version', 'version': version})
    for message in warnings:
        yield sse_event({'status': 'warning', 'message': message})

    # Restart dev server so new deps and Vite's cache reflect the build.
    # Deferred on purpose: tests monkeypatch process_manager.restart_dev_server_after_change.
    from process_manager import restart_dev_server_after_change
    owned = run.owned_project
    if owned is None:  # pragma: no cover - reservation precedes finalize
        raise RuntimeError('build finalized without a reserved project entry')
    _require_build_ownership(run, app_state, safe_name)
    # The restart checks ownership before each step that uses the folder and
    # reports the server it starts, so cleanup can stop exactly that one.
    # Records every restart check that failed or raised (the restart then
    # stops without an event).
    failed_checks: list[bool] = []

    def owns_for_restart() -> bool:
        try:
            owns = _build_owns_project(run, app_state, safe_name)
        except Exception:
            failed_checks.append(True)
            raise
        if not owns:
            failed_checks.append(True)
        return owns

    yield from restart_dev_server_after_change(
        owned, project_path, 'BUILD', owns_project=owns_for_restart, on_spawn=run.spawned.append)
    # A restart that lost ownership stops quietly; never complete on it.
    _require_build_ownership(run, app_state, safe_name)
    if failed_checks:
        # The folder is provably the build's again, but the restart stopped
        # at the check that failed: the first server is stopped and none
        # was started. Without this the client would show the stopped
        # server's URL as a ready app instead of offering Retry.
        logger.warning(f"[BUILD] {safe_name}: an ownership check failed during the preview restart and "
                       "passes again; the build is kept without a preview")
        yield sse_event({'status': 'preview_unavailable',
                         'message': 'The preview was not restarted because the project folder could not '
                                    'be verified at that moment. Retry the preview.'})

    # Last check, after every event above: the client can hold the stream
    # at preview_unavailable (the restart's or the one just above) for as
    # long as it likes, and the folder can be replaced, or its identity
    # become unreadable, meanwhile. A build that no longer owns the folder
    # is not finished on it; cleanup keeps the files and drops the entry.
    _require_build_ownership(run, app_state, safe_name)
    owned['status'] = 'built'
    owned['has_conversation'] = True
    run.completed = True
    yield sse_event({'status': 'complete', 'project_id': safe_name})


def build_project_stream(request_data, app_state):
    """Build a new project with streaming output — returns a generator for SSE streaming.

    Validates the request synchronously (returning ``(dict, 400)`` on bad
    input), then returns a generator that walks the private ``_``-prefixed
    build phases above in order: reserve/register, copy template, install
    dependencies, start dev server, compose prompt + run Kiro, reflection,
    finalize. ``_cleanup_partial_build`` runs in the generator's ``finally``.
    """
    # Deferred on purpose: tests monkeypatch validation.validate_path_within_directory
    # to reach the containment branch.
    from validation import validate_project_name, sanitize_project_name, validate_path_within_directory

    logger.info("========== BUILD REQUEST RECEIVED ==========")

    project_name = request_data.get('name', '').strip()
    requirements = request_data.get('requirements', '')
    build_scope = 'ui-only'

    # Effective settings for the new project: app defaults, overridden by the
    # request's `settings` object, overridden by legacy top-level fields the
    # renderer still sends (component_lib, brand_colors, theme_mode, model).
    overrides = dict(request_data.get('settings') or {})
    for key in ('component_lib', 'brand_colors', 'theme_mode', 'model'):
        if request_data.get(key) not in (None, ''):
            overrides[key] = request_data[key]
    app_defaults = get_app_settings()
    v3_generation = app_defaults.get('generation_engine') == 'v3'
    try:
        settings = validate_settings(overrides, base=app_defaults)
    except SettingsValidationError as e:
        raise InvalidRequest(str(e)) from e

    logger.info(f"Project: {project_name}, Scope: {build_scope}, Model: {settings['model'] or 'default'}, "
                f"Effort: {settings['effort'] or 'default'}, Trust: {settings['tool_trust']}")

    # Validate project name
    is_valid, error_msg = validate_project_name(project_name)
    if not is_valid:
        raise InvalidRequest(error_msg)

    # Sanitize to filesystem-safe name
    safe_name = sanitize_project_name(project_name)
    project_path = PROJECTS_DIR / safe_name

    # Verify the path is within PROJECTS_DIR (defense in depth)
    if not validate_path_within_directory(project_path, PROJECTS_DIR):
        raise InvalidRequest('Invalid project path')

    def generate():
        # Deferred on purpose: tests monkeypatch config.FRONTEND_TEMPLATE_DIR;
        # code_validator -> kiro_integration cycle.
        from config import FRONTEND_TEMPLATE_DIR
        from code_validator import ModifiedFileTracker

        run = _BuildRun()
        # When the build request was accepted — the metadata's created_started.
        # Captured before setup so it reflects submission, not post-npm-install.
        submitted_at = datetime.now(UTC).isoformat()
        try:
            # Fast rejection; the locked check in _reserve_build_directory is
            # the authoritative one.
            if project_path.exists() or app_state.get_project(safe_name) is not None:
                yield sse_event({'error': 'Project already exists'})
                return
            if v3_generation:
                from kiro_cli import require_v3_generation
                require_v3_generation()

            logger.info(f"[BUILD] Setting up project at {project_path}")
            yield sse_event({'type': 'step', 'status': 'setup', 'message': 'Setting up project...'})

            if not FRONTEND_TEMPLATE_DIR.exists():
                yield sse_event({'error': 'UI-only template not found'})
                return
            if not _reserve_build_directory(run, app_state, safe_name, project_name,
                                            project_path, requirements, settings):
                yield sse_event({'error': 'Project already exists'})
                return
            # Reservation succeeded, so run.owned_project was registered.
            if run.owned_project is None:  # pragma: no cover - unreachable
                raise RuntimeError('build reserved no project entry')
            _copy_template(project_path, settings)

            yield sse_event({'type': 'step', 'status': 'setup', 'message': 'Installing dependencies...'})
            install_warnings: list[str] = []
            npm_path = _install_dependencies(project_path, install_warnings)
            if not npm_path:
                yield sse_event({'error': 'npm not found. Please ensure Node.js is installed and in PATH.'})
                return
            for message in install_warnings:
                yield sse_event({'status': 'warning', 'message': message})

            yield sse_event({'type': 'step', 'status': 'starting', 'message': 'Starting implementation...'})
            # npm install is a long step: never start a dev server (the
            # folder's own scripts) in a folder that replaced ours meanwhile.
            _require_build_ownership(run, app_state, safe_name)
            port = _start_dev_server(run, project_path, npm_path)

            logger.info(f"[BUILD] Project {safe_name} setup complete, starting Kiro...")
            _require_build_ownership(run, app_state, safe_name)
            create_project_settings(project_path, settings)
            # Seed build metadata (preserved alongside settings in project.json).
            # created_started is set now; creation_complete/project_version/
            # model_used/effort_used are filled in by _finalize_build.
            update_project_metadata(project_path, {
                'project_name': project_name,
                'ncfb_version': APP_VERSION,
                'created_started': submitted_at,
                'creation_complete': None,
                'project_version': None,
                'model_used': None,
                'effort_used': None,
            })
            # Update the state registered at reservation; never replace it, or
            # cleanup's identity check would stop recognising it as ours.
            run.owned_project.update({'port': port, 'dev_process': run.dev_process})

            yield sse_event({'status': 'preview_ready', 'url': f'http://localhost:{port}',
                             'project_id': safe_name})
            yield sse_event({'status': 'building', 'message': 'Kiro is writing your code...'})

            kiro_prompt = _compose_build_prompt(project_path, requirements,
                                                settings, request_data.get('reference_images'))
            file_tracker = ModifiedFileTracker()
            build_result: dict = {}
            build_reply: list[str] = []
            sent_at = chat_log.now_iso()
            if v3_generation:
                if get_app_settings().get('generation_engine') != 'v3':
                    yield sse_event({'error': 'Generation engine changed during setup. Start the build again.'})
                    return
                kiro_prompt += ('\n\nFor this generation you have file tools only. Use dependencies already '
                                'in the template. Do not run commands; the builder runs the preview and validation.')
            before_files = _frontend_file_states(project_path) if v3_generation else {}
            sessions_before = None if v3_generation else kiro_thread.sessions_before(str(project_path), None)
            exit_code = yield from _stream_kiro_build(kiro_prompt, project_path, app_state,
                                                      settings, file_tracker, result=build_result,
                                                      reply=build_reply, v3_generation=v3_generation)
            if exit_code not in (0, None):
                # kiro-cli failed (crashed, signed out, killed): the project
                # is at best partial, so fail the build and let
                # _cleanup_partial_build() remove it. chat_with_project got the
                # same fix earlier; the build path kept discarding the exit
                # code, so failed runs were reported as successful builds.
                logger.error(f"[BUILD] Kiro exited with code {exit_code} for {safe_name}")
                yield sse_event({'error': _exit_error(exit_code, build_result, 'the build did not complete')})
                return
            _require_build_ownership(run, app_state, safe_name)
            if v3_generation:
                changed = [name for name, state in _frontend_file_states(project_path).items()
                           if before_files.get(name) != state]
                if not changed:
                    yield sse_event({'error': 'Kiro V3 finished without changing the frontend source. '
                                              'Try again or switch generation to V2 in Default settings.'})
                    return
                for name in changed:
                    file_tracker.track(name)
            # Before reflection, whose passes start conversations of their own.
            if not v3_generation:
                kiro_thread.record_thread(run.owned_project, str(project_path), kiro_prompt, None,
                                          sessions_before, build_result)

            # Each pass runs the project's compiler or Kiro in the folder: stop
            # at the next one if the folder is no longer this build's.
            yield from _run_build_reflection(project_path, file_tracker.get_modified_files(),
                                             settings, app_state,
                                             resume_id=kiro_thread.resume_id_for(run.owned_project),
                                             owns_project=lambda: _build_owns_project(run, app_state, safe_name))
            yield from _finalize_build(run, project_path, safe_name, file_tracker, app_state,
                                       model_used=build_result.get('model_used'),
                                       effort_selected=settings.get('effort', ''),
                                       chat_entry={'request': requirements, 'reply': '\n'.join(build_reply),
                                                   'time': sent_at})

        except GeneratorExit:
            if run.created_here and not run.completed and not run.saved:
                logger.info(f"[BUILD] Build for {safe_name} cancelled by the client; cleaning up")
            raise
        # SSE error boundary, deliberately broad: a raise would truncate the
        # stream; the error event lets the client fail the build and the
        # `finally` below removes the partial project.
        except Exception as e:  # noqa: BLE001
            logger.error('[BUILD] Build for %s failed: %s', safe_name, e, exc_info=True)
            yield sse_event({'error': client_error_message(e, BUILD_FAILED_MESSAGE)})
        finally:
            _cleanup_partial_build(run, app_state, safe_name, project_path)

    return generate


def _get_build_scope_instructions(build_scope, component_lib='cloudscape'):
    """Return UI-only implementation instructions for the Kiro prompt."""
    if build_scope == 'ui-only':
        return f"""UI ONLY MODE:
- Build a frontend-only application. Do not add a backend, authentication
  provider, cloud configuration, deployment flow, or remote API integration.
- Use mocked data and browser localStorage for local persistence when needed.

STACK (DO NOT SWAP):
- React + TypeScript + Vite
- {component_lib} as the selected component library. Install it and any
  required peers with npm before importing it.
- react-router-dom for navigation

PROJECT STRUCTURE (already scaffolded — extend, don't rebuild):
- src/App.tsx         — application routes and shared shell.
- src/main.tsx        — BrowserRouter and App entry point.
- src/index.css       — global styles.
- vite.config.ts      — do not modify unless required to resolve a build issue.

RULES:
- Build pages with the selected component library. Do not import a different
  component library unless the user explicitly changes the selection.
- Add routes and components under src/ and register routes in App.tsx.
- Do not call /api/* directly. There is no development backend.
- Do not add cloud credentials, environment-specific endpoints, or deployment
  configuration to this project.

DEV SERVER:
- The dev server is ALREADY RUNNING - DO NOT start it yourself
- DO NOT run npm run dev, npm start, or any server commands
- Just write/edit files and the preview will hot-reload automatically"""
