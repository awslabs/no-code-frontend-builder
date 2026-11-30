# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared filtering and collection for raw kiro-cli output.

kiro-cli interleaves the assistant's answer with terminal noise: spinner
glyphs, box-drawing characters, ``[tool] ...`` progress lines, ``[warn]``
diagnostics, and ``> `` prompt echoes. Services that collect Kiro's prose
output (design critique, handoff) previously each carried their own copy of
the same prefix tuple; this module is the single home for that filter and the
run-and-collect loop built on it.

Other consumers filter differently on purpose and do NOT use this module:

- ``kiro_parse.parse_kiro_output`` classifies lines into structured
  events (file edits, warnings, prose) for the chat/build streams.
- ``kiro_parse.extract_json_object`` strips ``[tool]``/``[warn]``/
  ``> `` while hunting for a JSON object in a captured blob
  (``run_kiro_for_json``).
- ``architecture_service.generate_architecture`` uses a substring-based
  ``skip_patterns`` list tied to its markdown-detection state machine.
"""

from project_files import authorized_project_root
from settings_service import effective_project_settings


# Canonical noise-line prefixes for raw kiro-cli output: spinner frames,
# box-drawing characters, tool/diagnostic markers, and the prompt echo.
# "[denied] tool permission approval is not supported in non-interactive
# mode. ..." is kiro-cli refusing a tool call under --no-interactive.
KIRO_NOISE_PREFIXES = (
    '⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏',
    '●', '↳', '╭', '│', '╰', '├', '└', '─',
    '[tool]', '[warn]', '[denied]', '> ',
)


def is_kiro_noise(line: str) -> bool:
    """True when a raw kiro-cli output line is progress/diagnostic noise."""
    stripped = line.strip()
    return stripped.startswith(KIRO_NOISE_PREFIXES) or stripped == '>'


def run_kiro_collect(prompt: str, cwd: str, app_state=None,
                     settings: dict | None = None,
                     exit_info: dict | None = None):
    """Run kiro-cli and yield its output lines with noise filtered out.

    Yields raw (unstripped) lines exactly as ``run_kiro_stream`` produced
    them, skipping lines that :func:`is_kiro_noise` classifies as CLI noise.
    Blank lines are passed through — callers decide whether to keep them
    (handoff preserves paragraph breaks; critique drops them).

    ``exit_info``, when given, is forwarded to ``run_kiro_stream`` which
    records the child's exit code in it.
    """
    # Deferred import: keeps this module importable without pulling in the
    # whole kiro_integration module tree, and lets tests monkeypatch
    # kiro_integration.run_kiro_stream.
    from kiro_integration import run_kiro_stream

    for line in run_kiro_stream(prompt, cwd, app_state,
                                settings=settings, exit_info=exit_info):
        stripped = line.strip()
        if not stripped:
            yield line
            continue
        if is_kiro_noise(stripped):
            continue
        yield line


def prepare_kiro_project(project_id: str, app_state):
    """Resolve a project entry, its directory, and effective Kiro settings.

    Returns ``(project, project_path, settings)`` or ``None`` when there is
    no authorized project directory to run kiro-cli in (see
    ``project_files.authorized_project_root``). ``project`` is the
    registered state entry, or ``None`` for an unregistered legacy folder
    found directly under ``PROJECTS_DIR``.

    ``effective_project_settings()`` takes the PROJECT ENTRY dict — never
    ``(project_id, app_state)``; passing the wrong arguments has repeatedly
    broken Kiro-backed services with a TypeError at request time.
    """
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None
    settings = effective_project_settings(
        project or {"id": project_id, "path": str(project_path)})
    return project, project_path, settings
