# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Scan a project for React components."""

import re
from pathlib import Path

from project_files import resolve_project_path
from validation import validate_unlinked_project_path

# Match exported React components: PascalCase function/const exports
_EXPORT_FUNCTION_RE = re.compile(
    r'export\s+(?:default\s+)?function\s+([A-Z][A-Za-z0-9]+)',
)
_EXPORT_CONST_RE = re.compile(
    r'export\s+(?:default\s+)?(?:const|let)\s+([A-Z][A-Za-z0-9]+)',
)
# Also match: export { Foo } or export { Foo as Bar }
_EXPORT_NAMED_RE = re.compile(
    r'export\s*\{([^}]+)\}',
)

# Declarations, whether exported or not. Kiro routinely emits a whole app as a
# single App.tsx where every page is a local `function PageName()` and only App
# is exported, so matching exports alone found nothing at all in those projects.
# Nothing here needs the component to be importable: the panel lists it and
# generates mock props from its source, it never imports it.
_DECL_FUNCTION_RE = re.compile(
    r'(?:export\s+(?:default\s+)?)?function\s+([A-Z][A-Za-z0-9_$]*)\s*[(<]',
)
# A const only counts when its value is function-shaped — `const Colors = {...}`
# is a lookup table, not a screen. An `export` is taken as the author vouching
# for it (see _EXPORT_CONST_RE); without one, the shape has to say so.
_DECL_CONST_FN_RE = re.compile(
    r'(?:export\s+(?:default\s+)?)?(?:const|let)\s+([A-Z][A-Za-z0-9_$]*)'
    r'(?::[^=;\n]+)?'                               # optional type annotation
    r'\s*=\s*(?:async\s+)?'
    r'(?:\(|function\b|[A-Za-z_$][\w$]*\s*[(<])',   # arrow, function, memo(, forwardRef(
)

# Skip common non-component exports
_SKIP_NAMES = {'App', 'Root', 'Router', 'Provider', 'StrictMode'}


def _is_component_name(name: str) -> bool:
    """PascalCase, not SCREAMING_CASE.

    ``const PAGE = 20`` is a constant but starts with a capital, so requiring a
    lowercase letter somewhere is what separates a name like ``PageHeader`` from
    one like ``PAGE`` or ``API``.
    """
    return bool(name) and name[0].isupper() and any(c.islower() for c in name)


def _extract_components(path: Path) -> list[dict]:
    """Extract component names declared in a single file, exported or not."""
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []

    names: set[str] = set()

    for m in _EXPORT_FUNCTION_RE.finditer(text):
        names.add(m.group(1))
    for m in _EXPORT_CONST_RE.finditer(text):
        names.add(m.group(1))
    for m in _DECL_FUNCTION_RE.finditer(text):
        names.add(m.group(1))
    for m in _DECL_CONST_FN_RE.finditer(text):
        names.add(m.group(1))
    for m in _EXPORT_NAMED_RE.finditer(text):
        for part in m.group(1).split(','):
            part = part.strip()
            # Handle "Foo as Bar"
            if ' as ' in part:
                part = part.split(' as ')[-1].strip()
            if part and part[0].isupper():
                names.add(part)

    # Filter out non-component names
    names -= _SKIP_NAMES

    return [{'name': n} for n in sorted(n for n in names if _is_component_name(n))]


def get_project_components(project_id: str, app_state) -> dict | None:
    """Return all discovered React components for a project."""
    project = app_state.get_project(project_id)
    project_path = resolve_project_path(project_id, project=project)

    if not project_path.exists():
        return None

    src_dir = project_path / 'src'
    if not src_dir.exists():
        return {'components': []}

    components: list[dict] = []
    seen: set[str] = set()

    for ext in ('*.tsx', '*.jsx'):
        for f in sorted(src_dir.rglob(ext)):
            if 'node_modules' in f.parts or '__pycache__' in f.parts:
                continue
            # rglob yields linked files; their content would be parsed and
            # returned as component source.
            if not validate_unlinked_project_path(f, project_path):
                continue
            rel = f.relative_to(project_path).as_posix()  # '/' on Windows too, like every other UI path
            for comp in _extract_components(f):
                if comp['name'] not in seen:
                    seen.add(comp['name'])
                    components.append({
                        'name': comp['name'],
                        'file': rel,
                    })

    return {'components': components}
