# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Read-only access to a project's source files for the in-app code view.

Revives the Preview/Code tab from the 2.1.x builder (commit 2ff4973) on top
of today's shared ``project_files`` exclusion set: the tree is exactly what a
version snapshot or ZIP export would contain, lock files are hidden unless
asked for, excluded directories never appear, and files are served with a
size cap and a binary sniff. There is deliberately no write route — edits go
through chat, inline text editing, or Kiro IDE.
"""

from pathlib import Path

from errors import InvalidRequest, NotFound
from project_files import authorized_project_root, is_excluded, iter_project_files
from validation import validate_unlinked_project_path

MAX_FILE_BYTES = 1024 * 1024
LOCK_FILES = frozenset({'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml', 'bun.lockb'})

_LANGUAGES = {
    '.tsx': 'tsx', '.ts': 'ts', '.jsx': 'jsx', '.js': 'js', '.mjs': 'js', '.cjs': 'js',
    '.json': 'json', '.css': 'css', '.scss': 'scss', '.html': 'html', '.md': 'md',
    '.svg': 'xml', '.yml': 'yaml', '.yaml': 'yaml', '.txt': 'text', '.d.mts': 'ts', '.mts': 'ts',
}
_TEXT_FILENAMES = {'.gitignore', '.env.example', 'LICENSE', 'README'}


def _resolve_project_path(project_id, app_state) -> Path | None:
    """The project's authorized root, or None (see ``authorized_project_root``)."""
    project = app_state.get_project(project_id)
    return authorized_project_root(project_id, project)


def language_for(name: str) -> str:
    lower = name.lower()
    if lower.endswith('.d.mts') or lower.endswith('.d.ts'):
        return 'ts'
    suffix = Path(lower).suffix
    if suffix in _LANGUAGES:
        return _LANGUAGES[suffix]
    return 'text' if name in _TEXT_FILENAMES or not suffix else 'binary'


def is_probably_binary(sample: bytes) -> bool:
    if b'\x00' in sample:
        return True
    if not sample:
        return False
    text_chars = bytes(range(32, 127)) + b'\n\r\t\b\f'
    non_text = sum(1 for b in sample if b not in text_chars and b < 0x80)
    return non_text / len(sample) > 0.30


# The code view shows the parts of a project a prototype author edits: the
# application source, the demo data, and the root files they may legitimately
# want to read (package.json, index.html, vite.config.ts, the generated
# DOCUMENTATION.md). Two things are withheld: other top-level directories
# (public/, dist/) because they are not source, and the ncfb-* preview plugins
# because they are our tooling riding along in the user's project rather than
# their code. Everything stays readable through the file route regardless —
# "Reveal in code" may point at it.
CODE_VIEW_DIRS = ('src', 'data')


def _hidden_in_root(name: str) -> bool:
    """True for a root-level file the code view should not list.

    Lock files are generated noise. The ncfb-* plugins are app-internal: the
    glob set is duplicated from ``preview_plugins.PLUGIN_GLOBS`` deliberately
    rather than imported, because importing it here would pull the plugin
    syncing module (and its template path resolution) into every code-view
    request. Keep the two in step.
    """
    if name in LOCK_FILES:
        return True
    return name.startswith('ncfb-') and (
        name.endswith('.mjs') or name.endswith('.d.mts') or name.endswith('.client.js')
    )


def build_tree(project_path: Path) -> list[dict]:
    """Nested ``[{name, path, type: 'dir'|'file', size?, language?, children?}]`` sorted dirs-first."""
    root: dict = {'children': {}}
    for abs_path, rel in iter_project_files(project_path):
        if len(rel.parts) == 1:
            # A root-level file: listed unless it is generated or app-internal.
            if _hidden_in_root(rel.name):
                continue
        elif rel.parts[0] not in CODE_VIEW_DIRS:
            continue
        node = root
        for part in rel.parts[:-1]:
            node = node['children'].setdefault(part, {'children': {}})
        try:
            size = abs_path.stat().st_size
        except OSError:
            continue
        node['children'][rel.name] = {'size': size, 'language': language_for(rel.name)}

    def materialize(children: dict, prefix: str) -> list[dict]:
        out = []
        for name, value in children.items():
            path = f'{prefix}/{name}' if prefix else name
            if 'children' in value:
                out.append({'name': name, 'path': path, 'type': 'dir', 'children': materialize(value['children'], path)})
            else:
                out.append({'name': name, 'path': path, 'type': 'file', 'size': value['size'], 'language': value['language']})
        out.sort(key=lambda n: (n['type'] != 'dir', n['name'].lower()))
        return out

    return materialize(root['children'], '')


def list_project_files(project_id, app_state):
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    return {'tree': build_tree(project_path), 'dirs': list(CODE_VIEW_DIRS)}


def resolve_readable_file(project_path: Path, rel: str) -> Path | None:
    """Absolute path for a project-relative file that the code view may serve, else None."""
    if not rel or not isinstance(rel, str) or '\x00' in rel:
        return None
    rel = rel.replace('\\', '/').lstrip('/')
    rel_path = Path(rel)
    if any(part in ('', '.', '..') for part in rel_path.parts) or is_excluded(rel_path):
        return None
    candidate = project_path / rel_path
    # Refuse a link anywhere below the project root, not only one that
    # resolves outside it: a link named App.tsx -> .env would pass a
    # resolve-and-compare check and defeat the exclusion list.
    if not validate_unlinked_project_path(candidate, project_path):
        return None
    return candidate


def get_project_file(project_id, rel: str, app_state):
    project_path = _resolve_project_path(project_id, app_state)
    if project_path is None:
        return None
    target = resolve_readable_file(project_path, rel)
    if target is None:
        raise InvalidRequest('Invalid file path')
    if not target.is_file():
        raise NotFound('File not found')
    size = target.stat().st_size
    language = language_for(target.name)
    if size > MAX_FILE_BYTES:
        return {'path': rel, 'size': size, 'language': language, 'content': None, 'truncated': True,
                'reason': f'File is larger than {MAX_FILE_BYTES // 1024} KB'}
    data = target.read_bytes()
    if language == 'binary' or is_probably_binary(data[:8192]):
        return {'path': rel, 'size': size, 'language': 'binary', 'content': None, 'truncated': True,
                'reason': 'Binary file'}
    return {'path': rel, 'size': size, 'language': language,
            'content': data.decode('utf-8', errors='replace'), 'truncated': False}
