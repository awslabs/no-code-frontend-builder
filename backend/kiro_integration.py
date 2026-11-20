# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Kiro CLI interaction: prompt loading, output parsing, build/chat/spec streaming."""

import re
import socket
import subprocess
import shutil
import tempfile
import time
from datetime import datetime, UTC
from contextlib import closing
from pathlib import Path
from typing import Any

from config import APP_VERSION, PROMPT_DIR, PROJECTS_DIR, logger
from project_files import project_fingerprint, resolve_project_path
from sse import sse_event
from transcript_service import refresh_project_transcript
from errors import InvalidRequest
from screenshot_service import _SCREENSHOT_NAME_RE
from validation import validate_unlinked_project_path
import chat_log
import design_system_service
import kiro_thread
import reference_image_service
from settings_service import (
    SettingsValidationError, create_project_settings, effective_project_settings,
    get_app_settings, update_project_metadata, validate_settings,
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
from kiro_parse import parse_kiro_output, extract_json_object, clean_kiro_output  # noqa: F401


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


def _get_chat_context_prefix(project: dict) -> str:
    """Build a design system context prefix for chat messages.

    Args:
        project: Project metadata dict from app_state.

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

    project = app_state.get_project(project_id)
    if not project:
        project_path = PROJECTS_DIR / project_id
        if not project_path.exists():
            return None  # caller handles 404
        app_state.set_project(project_id, {'id': project_id, 'path': str(project_path), 'status': 'built', 'has_conversation': False})
        project = app_state.get_project(project_id)

    message = request_data.get('message', '')
    user_prompt = message  # raw prompt, before context is prepended; used as the version label
    new_thread = request_data.get('new_thread', False)
    screenshot = request_data.get('screenshot', None)

    if not message:
        raise InvalidRequest('Message is required')

    project_path = Path(project['path'])
    settings = effective_project_settings(project)
    context_prefix = _get_chat_context_prefix(project)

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
            errors.append(str(e))
            yield sse_event({'error': str(e)})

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

    project = app_state.get_project(project_id)
    if not project:
        project_path = PROJECTS_DIR / project_id
        if not project_path.exists():
            return None  # caller handles 404
        app_state.set_project(project_id, {'id': project_id, 'path': str(project_path), 'status': 'built', 'has_conversation': False})
        project = app_state.get_project(project_id)

    question = (request_data.get('message') or '').strip()
    if not question:
        raise InvalidRequest('Message is required')
    if len(question) > 4000:
        raise InvalidRequest('Question is too long (4,000 characters max)')

    project_path = Path(project['path'])
    settings = effective_project_settings(project)
    prompt = _get_chat_context_prefix(project) + ASK_PROMPT_PREFIX + question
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
            errors.append(str(e))
            yield sse_event({'error': str(e)})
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
    project_path = resolve_project_path(project_id, project=project)

    if not project_path.exists():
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

    settings = effective_project_settings(project) if project else get_app_settings()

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
            for line in run_kiro_stream(full_prompt, temp_dir, app_state, settings=settings):
                clean_line = clean_kiro_output(line)
                if clean_line:
                    yield sse_event({'text': clean_line + chr(10)})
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
    (and therefore what cleanup may delete); ``completed`` flips only after
    the finalize phase so ``_cleanup_partial_build`` is a no-op for a
    successful build; ``dev_process`` is tracked separately so a dev server
    spawned before registration is still killed on failure.
    """

    def __init__(self) -> None:
        self.created_here = False
        self.completed = False
        self.dev_process: Any = None
        self.owned_project: dict[str, Any] | None = None


def _cleanup_partial_build(run: _BuildRun, app_state, safe_name: str, project_path: Path) -> None:
    """Clean up only this request's incomplete resources.

    Runs in build_project_stream's ``finally``, so it is reachable from every
    early return, any raised exception, AND the GeneratorExit path (client
    cancelled the build). Must stay a no-op on success: a completed build's
    project is preserved.
    """
    # Deferred on purpose: tests monkeypatch process_manager.kill_process_tree.
    from process_manager import kill_process_tree

    if run.completed:
        return
    for proc in {id(pr): pr for pr in ((run.owned_project or {}).get('dev_process'), run.dev_process)
                 if pr is not None}.values():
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
        if run.owned_project is not None and current_project is run.owned_project:
            app_state.remove_project(safe_name)
        if (run.created_here and project_path.exists()
                and (current_project is None or current_project is run.owned_project)):
            try:
                shutil.rmtree(project_path)
            except OSError as exc:
                logger.warning(f"[BUILD] Could not remove partial project {safe_name}: {exc}")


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


def _install_dependencies(project_path: Path) -> str | None:
    """Phase 3: run npm install. Returns the npm path, or None when npm is missing.

    An install *failure* is logged but deliberately not fatal — Kiro's run
    installs the component library itself and the dev-server restart at the
    end picks up new dependencies.
    """
    # Deferred on purpose: tests monkeypatch process_manager.find_npm_executable.
    from process_manager import find_npm_executable

    npm_path = find_npm_executable()
    if not npm_path:
        logger.error("[BUILD] npm not found - cannot proceed")
        return None

    logger.info(f"[BUILD] npm install in {project_path} (ui-only)")
    try:
        result = subprocess.run(
            [npm_path, 'install'],
            cwd=str(project_path),
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=180
        )
        if result.returncode != 0:
            logger.error(f"[BUILD] npm install failed: {result.stderr[:300] if result.stderr else 'no output'}")
        else:
            logger.info("[BUILD] npm install done (ui-only)")
    except (OSError, subprocess.SubprocessError) as e:
        logger.error(f"[BUILD] npm install error: {e}")
    return npm_path


def _start_dev_server(run: _BuildRun, project_path: Path, npm_path: str) -> int:
    """Phase 4: start the Vite dev server on a free port and wait for it."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('', 0))
        port = s.getsockname()[1]

    logger.info("[BUILD] Starting dev server...")
    logger.info(f"[BUILD] Using port {port}")
    logger.info("[BUILD] Starting standard dev server")
    run.dev_process = subprocess.Popen(
        [npm_path, 'run', 'dev', '--', '--port', str(port), '--host', '127.0.0.1'],
        cwd=str(project_path),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True
    )

    for _ in range(10):
        time.sleep(0.5)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(('localhost', port)) == 0:
                    logger.info(f"[BUILD] Standard server ready on port {port}")
                    break
        except OSError as exc:
            logger.debug('dev server wait: ignoring %s', exc, exc_info=True)
    return port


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


def _stream_kiro_build(kiro_prompt: str, project_path: Path, app_state, settings: dict, file_tracker,
                       result: dict | None = None, reply: list[str] | None = None):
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
        exit_info=exit_info,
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
                          resume_id: str | None = None):
    """Phase 6: reflection/validation loop, honoring the project's settings.

    ``resume_id`` is the build's conversation, so the fix passes continue it.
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
        )


def _finalize_build(run: _BuildRun, project_path: Path, safe_name: str, file_tracker,
                    model_used: str | None = None, effort_selected: str = '',
                    chat_entry: dict | None = None):
    """Phase 7: cut v0, restart the dev server, and mark the build complete.

    ``run.completed`` flips before the final event so a disconnect at the last
    yield no longer counts as a partial build for cleanup. ``chat_entry``
    (``request``, ``reply``, ``time``) is written to the chat log with the
    version just cut; a failed build is removed, so it is never logged.
    """
    # v0: the initial build, cut after reflection and before the dev-server restart.
    # Deferred on purpose: tests monkeypatch snapshot_service.create_version.
    from snapshot_service import create_version
    version = create_version(project_path, 'Initial build', 'build',
                             files_modified=file_tracker.get_modified_files())
    if chat_entry is not None:
        chat_log.append_entry(
            project_path, mode='build', request=chat_entry.get('request', ''),
            reply=chat_entry.get('reply', ''), time=chat_entry.get('time'),
            version=version.get('version') if isinstance(version, dict) else None,
            files=file_tracker.get_modified_files(),
        )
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
        'project_version': version.get('version') if isinstance(version, dict) else None,
        'model_used': model_used,
        'effort_used': effort_used,
    })
    yield sse_event({'status': 'version', 'version': version})

    # Restart dev server so new deps and Vite's cache reflect the build.
    # Deferred on purpose: tests monkeypatch process_manager.restart_dev_server_after_change.
    from process_manager import restart_dev_server_after_change
    owned = run.owned_project
    if owned is None:  # pragma: no cover - reservation precedes finalize
        raise RuntimeError('build finalized without a reserved project entry')
    yield from restart_dev_server_after_change(owned, project_path, 'BUILD')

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
    try:
        settings = validate_settings(overrides, base=get_app_settings())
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
            npm_path = _install_dependencies(project_path)
            if not npm_path:
                yield sse_event({'error': 'npm not found. Please ensure Node.js is installed and in PATH.'})
                return

            yield sse_event({'type': 'step', 'status': 'starting', 'message': 'Starting implementation...'})
            port = _start_dev_server(run, project_path, npm_path)

            logger.info(f"[BUILD] Project {safe_name} setup complete, starting Kiro...")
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
            sessions_before = kiro_thread.sessions_before(str(project_path), None)
            exit_code = yield from _stream_kiro_build(kiro_prompt, project_path, app_state,
                                                      settings, file_tracker, result=build_result,
                                                      reply=build_reply)
            if exit_code not in (0, None):
                # kiro-cli failed (crashed, signed out, killed): the project
                # is at best partial, so fail the build and let
                # _cleanup_partial_build() remove it. chat_with_project got the
                # same fix earlier; the build path kept discarding the exit
                # code, so failed runs were reported as successful builds.
                logger.error(f"[BUILD] Kiro exited with code {exit_code} for {safe_name}")
                yield sse_event({'error': _exit_error(exit_code, build_result, 'the build did not complete')})
                return
            # Before reflection, whose passes start conversations of their own.
            kiro_thread.record_thread(run.owned_project, str(project_path), kiro_prompt, None,
                                      sessions_before, build_result)

            yield from _run_build_reflection(project_path, file_tracker.get_modified_files(),
                                             settings, app_state,
                                             resume_id=kiro_thread.resume_id_for(run.owned_project))
            yield from _finalize_build(run, project_path, safe_name, file_tracker,
                                       model_used=build_result.get('model_used'),
                                       effort_selected=settings.get('effort', ''),
                                       chat_entry={'request': requirements, 'reply': '\n'.join(build_reply),
                                                   'time': sent_at})

        except GeneratorExit:
            if run.created_here and not run.completed:
                logger.info(f"[BUILD] Build for {safe_name} cancelled by the client; cleaning up")
            raise
        # SSE error boundary, deliberately broad: a raise would truncate the
        # stream; the error event lets the client fail the build and the
        # `finally` below removes the partial project.
        except Exception as e:  # noqa: BLE001
            yield sse_event({'error': str(e)})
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
