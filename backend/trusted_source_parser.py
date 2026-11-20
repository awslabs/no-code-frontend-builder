# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Parse untrusted source using only application-owned code and Node runtimes."""

import json
import os
from pathlib import Path
import subprocess
import sys

PARSER_DIR = Path(__file__).resolve().parent / 'trusted_parser' / 'dist'
MAX_SOURCE_BYTES = 1024 * 1024
# One parser process handles at most this much source; larger inputs are split
# across invocations so a big project cannot exceed the heap or the timeout.
MAX_BATCH_BYTES = 8 * MAX_SOURCE_BYTES
MAX_BATCH_FILES = 256
# Written by `npm run build` in backend/trusted_parser (developer setup only).
# Machine-specific and git-ignored; the desktop package never ships it.
NODE_RECORD = 'node-runtime.json'
# Common install locations checked after the recorded runtime (never PATH).
SYSTEM_NODE_PATHS = ('/opt/homebrew/bin/node', '/usr/local/bin/node', '/usr/bin/node')


class ParserUnavailable(RuntimeError):
    """The trusted parser could not run; callers must not fall back to regex."""


class InvalidSource(ValueError):
    """The source is not a complete, valid JSX/TypeScript program."""


def _recorded_node() -> tuple[Path | None, str | None]:
    """The Node that ran the trusted parser build, or why it cannot be used."""
    record = PARSER_DIR / NODE_RECORD
    try:
        raw = json.loads(record.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None, f'{record} is unreadable'
    value = raw.get('node') if isinstance(raw, dict) else None
    if not isinstance(value, str) or not value:
        return None, f'{record} is invalid'
    node = Path(value)
    expected = 'node.exe' if sys.platform == 'win32' else 'node'
    # A project's node_modules/.bin must never become the parser runtime.
    if (not node.is_absolute() or node.name.lower() != expected
            or 'node_modules' in (part.lower() for part in node.parts)):
        return None, f'{record} does not name a Node executable'
    if not node.is_file() or not os.access(node, os.X_OK):
        return None, f'The Node runtime recorded in {record} no longer exists: {node}'
    return node, None


def _node_executable() -> Path:
    backend = Path(__file__).resolve().parent
    app = backend.parent
    relative = Path('node.exe') if sys.platform == 'win32' else Path('bin/node')
    if app.name == 'app':
        # Electron resources/app/backend and resources/node are siblings.
        # A packaged app only ever uses its bundled runtime.
        candidates = [app.parent / 'node' / relative]
        problem = None
    else:
        candidates = [
            app / 'node-standalone' / relative,
            app / 'desktop' / 'node-standalone' / relative,
        ]
        recorded, problem = _recorded_node()
        if recorded:
            candidates.append(recorded)
        if sys.platform != 'win32':
            candidates.extend(Path(p) for p in SYSTEM_NODE_PATHS)
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    # Never search PATH: it may contain a generated project's node_modules/.bin.
    if problem:
        raise ParserUnavailable(f'{problem}. Run `npm run build` in backend/trusted_parser again.')
    raise ParserUnavailable(
        'Application Node runtime is missing. Run `npm ci && npm run build` in '
        'backend/trusted_parser to record the Node used for development.')


def _run(request: dict, timeout: float) -> dict:
    runner = PARSER_DIR / 'runner.cjs'
    if not runner.is_file() or not (PARSER_DIR / 'babel-parser.cjs').is_file():
        raise ParserUnavailable('Build backend/trusted_parser before parsing source')
    # No NODE_OPTIONS, NODE_PATH, loader injection, or project configuration.
    env = {key: value for key, value in os.environ.items()
           if key.upper() in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR', 'LANG', 'LC_ALL', 'TZ')}
    try:
        result = subprocess.run(
            [str(_node_executable()), '--max-old-space-size=128', str(runner)],
            input=json.dumps(request),
            capture_output=True, text=True, encoding='utf-8', cwd=PARSER_DIR,
            env=env, timeout=timeout, check=False,
        )
        if result.returncode != 0:
            raise ParserUnavailable('Source parser exited unsuccessfully')
        response = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, UnicodeError, json.JSONDecodeError) as exc:
        raise ParserUnavailable('Source parser could not run') from exc
    if not isinstance(response, dict) or not isinstance(response.get('ok'), bool):
        raise ParserUnavailable('Invalid source parser response')
    return response


def parse_source(source: str, operation: str, **options) -> dict:
    if len(source.encode('utf-8')) > MAX_SOURCE_BYTES:
        raise InvalidSource('Source is too large')
    response = _run({'source': source, 'operation': operation, **options}, timeout=10)
    if not response['ok']:
        raise InvalidSource('Source could not be parsed')
    return response


def _batches(sources: list[str]):
    batch: list[int] = []
    size = 0
    for index, source in enumerate(sources):
        length = len(source.encode('utf-8'))
        if batch and (size + length > MAX_BATCH_BYTES or len(batch) >= MAX_BATCH_FILES):
            yield batch
            batch = []
            size = 0
        batch.append(index)
        size += length
    if batch:
        yield batch


def parse_routes_batch(sources: list[str]) -> list[list[dict] | None]:
    """Routes for each source, in order; ``None`` where a source is invalid.

    Raises ParserUnavailable when the parser itself cannot run, so callers can
    tell "no routes" from "could not look".
    """
    results: list[list[dict] | None] = [None] * len(sources)
    parseable = [i for i, s in enumerate(sources) if len(s.encode('utf-8')) <= MAX_SOURCE_BYTES]
    for batch in _batches([sources[i] for i in parseable]):
        indices = [parseable[i] for i in batch]
        response = _run({'operation': 'routes-batch', 'sources': [sources[i] for i in indices]},
                        timeout=10 + 0.1 * len(indices))
        items = response.get('results')
        if not response['ok'] or not isinstance(items, list) or len(items) != len(indices):
            raise ParserUnavailable('Invalid source parser response')
        for index, item in zip(indices, items, strict=True):
            if isinstance(item, dict) and item.get('ok') is True and isinstance(item.get('routes'), list):
                results[index] = item['routes']
    return results


def parser_revision() -> tuple:
    """Changes whenever the shipped parser files change (cache invalidation)."""
    try:
        return tuple((stat.st_mtime_ns, stat.st_size) for stat in (
            (PARSER_DIR / 'runner.cjs').stat(), (PARSER_DIR / 'babel-parser.cjs').stat()))
    except OSError:
        return ()
