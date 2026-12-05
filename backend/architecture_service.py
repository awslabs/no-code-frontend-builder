# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Architecture and documentation generation."""

import re
import json
from pathlib import Path

from config import logger
from errors import APP_LOG_HINT, client_error_message
from kiro_integration import (
    run_kiro_stream
)
from sse import sse_event
from project_files import authorized_project_root
from settings_service import effective_project_settings
from snapshot_service import fold_into_latest_version
from validation import validate_unlinked_project_path

# The generated document covers more than architecture (overview, components,
# data flow, tech stack, endpoints), so it is named for what it is. Projects
# built before the rename carry ARCHITECTURE.md; it is still read so their
# cached document is not orphaned, and a forced regenerate migrates them onto
# the current name. Only these two constants know the filenames — the frontend
# never references either.
DOC_FILENAME = 'DOCUMENTATION.md'
LEGACY_DOC_FILENAME = 'ARCHITECTURE.md'


# Emoji and pictographs removed from the generated document (the prompt asks
# for none). Supplementary pictograph blocks, the BMP symbol blocks emoji live
# in, the few emoji elsewhere in the BMP, and the joiner and variation
# selector that build emoji sequences. Text in other scripts (CJK, Hangul,
# Cyrillic, ...), box drawing and ordinary arrows and math symbols is kept:
# an earlier range, U+24C2 to U+1F251, also deleted most of the BMP.
_EMOJI_RE = re.compile(
    '['
    '\u200d'               # zero-width joiner
    '\u231a\u23cf\u23e9'    # watch, eject, fast-forward
    '\u24c2'               # circled M
    '\u25aa\u25ab\u25b6\u25c0\u25fb-\u25fe'  # emoji geometric shapes
    '\u2600-\u26ff\u2700-\u27bf'  # misc symbols and dingbats; not the Braille block
    '\u2934\u2935\u2b05-\u2b07\u2b1b\u2b1c\u2b50\u2b55'
    '\u3030\u3297\u3299'    # wavy dash, circled ideographs
    '\ufe0f'               # emoji presentation selector
    '\U0001f1e6-\U0001f1ff'  # regional flags
    '\U0001f300-\U0001f64f\U0001f680-\U0001f6ff'  # pictographs, emoticons and transport
    '\U0001f900-\U0001f9ff\U0001fa70-\U0001faff'  # supplemental and extended pictographs
    ']+'
)


def strip_emojis(text: str) -> str:
    return _EMOJI_RE.sub('', text)


def existing_doc_file(project_path: Path) -> Path | None:
    """The project's documentation file, preferring the current name."""
    for name in (DOC_FILENAME, LEGACY_DOC_FILENAME):
        candidate = project_path / name
        # A link here would make GET /architecture return any host file the
        # user can read (the same file is already refused by GET /files).
        if validate_unlinked_project_path(candidate, project_path) and candidate.is_file():
            return candidate
    return None


def get_architecture(project_id, app_state):
    """Return the project's documentation markdown, or None if there is none."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)

    if project_path is None:
        return None  # caller handles 404

    doc_file = existing_doc_file(project_path)
    if doc_file is not None:
        return doc_file.read_text(encoding='utf-8')

    return None  # no existing documentation doc


def _record_in_current_version(project_path: Path) -> None:
    """Fold a freshly written document into the version it describes.

    The frontend generates the document right after a build's version is cut,
    so without this the next project open found it missing from the latest
    version and cut an "External changes" version holding only this file:
    every new project got one. The fold updates that version in place, so it
    keeps its snapshot, timestamp and place in the list even when it is a
    version the user has already seen (a first edit can be saved before the
    document is written). Only DOCUMENTATION.md is folded; a forced
    regenerate that also removes a legacy ARCHITECTURE.md still shows up as
    an external change, so no older file ever drops out of a version. Best
    effort: the document is already written, and a failure here leaves
    exactly the old behaviour.
    """
    try:
        fold_into_latest_version(project_path, (DOC_FILENAME,))
    except OSError as exc:
        logger.warning('[DOCS] Could not record %s in the current version: %s', DOC_FILENAME, exc)


def generate_architecture(project_id, request_data, app_state):
    """Generate the documentation document using Kiro — returns a generator for SSE streaming.

    Generation is a Kiro run costing tens of seconds and real tokens, and the
    frontend now starts one in the background as soon as a build finishes. So
    an existing document is only replaced when the caller explicitly asks:
    without ``force``, an existing document is streamed back from disk and
    Kiro is never invoked. The Refresh button is the one path that sets it.
    """

    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)

    if project_path is None:
        return None  # caller handles 404

    settings = effective_project_settings(project or {'id': project_id, 'path': str(project_path)})

    force = bool((request_data or {}).get('force'))
    existing = existing_doc_file(project_path)
    # Always write the current filename, even when migrating a legacy doc.
    arch_file = project_path / DOC_FILENAME

    def strip_ansi(text):
        return re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', text)

    def clean_text(text):
        return strip_emojis(strip_ansi(text))

    def generate():
        if existing is not None and not force:
            # Nothing to do: hand back what is already on disk. This is the
            # path the post-build background trigger takes on a project that
            # already has a document, so it must not invoke Kiro.
            yield sse_event({'text': existing.read_text(encoding='utf-8')})
            yield sse_event({'cached': True, 'done': True})
            return

        prompt = """Analyze this project and generate a professional, high-level architecture document in Markdown.

The document should include:
1. **Overview** - A brief description of what this application does
2. **Component Diagram** - Use a Mermaid flowchart diagram (```mermaid code block) to show the app's main components and how they connect. Use graph TD (top-down) layout. Keep node labels short and clear.
3. **Key Components** - A table listing the main components and their responsibilities
4. **Data Flow** - Use a Mermaid sequence diagram (```mermaid code block) to show how data flows through the system
5. **Technology Stack** - A table of technologies used
6. **API Endpoints** (if applicable) - Document the main API endpoints in a table

IMPORTANT RULES:
- Do NOT use any emojis
- Use clean, professional formatting
- For ALL diagrams, use Mermaid syntax inside ```mermaid code blocks - do NOT use ASCII art
- Keep Mermaid diagrams simple: short node IDs (A, B, C or short words), concise labels, no special characters in labels
- Keep it concise and business-appropriate
- Focus on architecture, not implementation details

Output ONLY the markdown content, starting with a # heading. No explanations or preamble."""

        full_content = ""
        in_markdown = False

        # The post-build trigger runs this unattended, so a crash in the Kiro
        # run has to surface as an error event. Letting it propagate out of the
        # generator just truncates the SSE stream, which a background caller
        # cannot distinguish from a slow one.
        try:
            kiro_lines = run_kiro_stream(prompt, str(project_path), app_state, settings=settings)
            for line in kiro_lines:
                line = clean_text(line)

                if not line.strip():
                    if in_markdown:
                        full_content += '\n'
                        yield sse_event({'text': chr(10)})
                    continue

                if line.startswith('{"type":"text"'):
                    try:
                        data = json.loads(line)
                        if data.get('type') == 'text' and data.get('text'):
                            text = clean_text(data['text'])
                            if not in_markdown and '#' in text:
                                in_markdown = True
                            if in_markdown:
                                full_content += text
                                yield sse_event({'text': text})
                    except (json.JSONDecodeError, TypeError) as exc:  # TypeError: `text` not a string
                        logger.debug('generate: ignoring %s', exc, exc_info=True)
                elif not line.startswith('{') and not line.startswith('['):
                    if line.strip().startswith('#'):
                        in_markdown = True

                    if in_markdown:
                        skip_patterns = [
                            'Tool:', 'Reading', '✓ Success', '⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏',
                            'Loading...', 'Completed in', 'Operation', '↱', '⋮', 'Summary:',
                            'Error:', 'Welcome to', 'Model:', 'All tools', 'Agents can',
                            'Learn more', 'Generate codebase', 'Batch fs_read', '/Users/',
                            '▸ Time:', 'using tool:'
                        ]
                        if not any(pattern in line for pattern in skip_patterns):
                            full_content += line + '\n'
                            yield sse_event({'text': line + chr(10)})

        except Exception as exc:  # noqa: BLE001 - surfaced to the client as an event
            logger.error('generate: documentation run failed: %s', exc, exc_info=True)
            reason = client_error_message(exc, APP_LOG_HINT)
            yield sse_event({'error': f'Documentation generation failed. {reason}'})
            return

        if full_content.strip() and full_content.strip().startswith('#'):
            if not validate_unlinked_project_path(arch_file, project_path):
                yield sse_event({'error': f'{DOC_FILENAME} is a link; refusing to overwrite it'})
                return
            arch_file.write_text(full_content, encoding='utf-8')
            # Migrating a legacy project: the old name would otherwise sit
            # alongside the new one and shadow nothing, but it would still show
            # up in the code view as a stale duplicate.
            if existing is not None and existing.name == LEGACY_DOC_FILENAME:
                try:
                    existing.unlink()
                except OSError as exc:
                    logger.debug('generate: could not remove legacy doc: %s', exc, exc_info=True)
            _record_in_current_version(project_path)
            yield sse_event({'done': True})
        else:
            yield sse_event({'error': 'Failed to generate clean documentation document'})

    return generate
