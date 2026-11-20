# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Route definition validation for React Router JSX routes and router objects."""

import logging
import re
from pathlib import Path
from code_validator.imports import (
    _extract_exports,
    _is_project_local_import,
    _resolve_import_path,
)
from code_validator.models import CriticIssue

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Route Definition Validation
# ---------------------------------------------------------------------------

# Regex: <Route ... path="..." ... element={<ComponentName ... />} ... />
# Captures the path attribute and the component name from the element prop.
_ROUTE_JSX_PATH_RE = re.compile(
    r'''<Route\s[^>]*?path\s*=\s*['"]([^'"]+)['"]''',
)
_ROUTE_JSX_ELEMENT_RE = re.compile(
    r'''<Route\s[^>]*?element\s*=\s*\{\s*<\s*([A-Za-z_$][A-Za-z0-9_$.]*)''',
)
# Combined: capture both path and element from a single <Route ...> tag
_ROUTE_JSX_FULL_RE = re.compile(
    r'''<Route\s[^>]*?path\s*=\s*['"](?P<path>[^'"]+)['"][^>]*?element\s*=\s*\{\s*<\s*(?P<component>[A-Za-z_$][A-Za-z0-9_$.]*)'''
    r'''|'''
    r'''<Route\s[^>]*?element\s*=\s*\{\s*<\s*(?P<component2>[A-Za-z_$][A-Za-z0-9_$.]*)[^>]*?path\s*=\s*['"](?P<path2>[^'"]+)['"]''',
)

# Regex for createBrowserRouter route objects: { path: "...", element: <Component /> }
_ROUTER_OBJ_PATH_RE = re.compile(
    r'''path\s*:\s*['"]([^'"]+)['"]''',
)
_ROUTER_OBJ_ELEMENT_RE = re.compile(
    r'''element\s*:\s*<\s*([A-Za-z_$][A-Za-z0-9_$.]*)''',
)

# Detect createBrowserRouter usage
_CREATE_BROWSER_ROUTER_RE = re.compile(
    r'''createBrowserRouter\s*\(''',
)

# Parse import statements to build component → module map
_IMPORT_ALL_RE = re.compile(
    r'''import\s+(?:(?:\{([^}]+)\})|(?:([A-Za-z_$][A-Za-z0-9_$]*)))\s+from\s+['"]([^'"]+)['"]''',
)


def _parse_imports_map(content: str) -> dict[str, str]:
    """Build a map of imported name → module path from file content.

    Handles both named imports (import { A, B } from '...') and
    default imports (import X from '...').
    """
    imports: dict[str, str] = {}
    for m in _IMPORT_ALL_RE.finditer(content):
        named_clause = m.group(1)
        default_name = m.group(2)
        module_path = m.group(3)

        if named_clause:
            for item in named_clause.split(','):
                item = item.strip()
                if not item:
                    continue
                # Skip type-only imports
                if item.startswith('type '):
                    continue
                # Handle "Foo as Bar" — local name is Bar
                if ' as ' in item:
                    local_name = item.split(' as ')[-1].strip()
                else:
                    local_name = item
                imports[local_name] = module_path

        if default_name:
            imports[default_name] = module_path

    return imports


def _extract_jsx_route_refs(content: str) -> list[tuple[str | None, str | None, int]]:
    """Extract (path, component_name, line_number) tuples from JSX <Route> elements.

    Scans for <Route path="..." element={<Component />} /> patterns.
    Either path or component may be None if only one is present on the tag.
    """
    refs: list[tuple[str | None, str | None, int]] = []
    lines = content.split('\n')

    for line_num, line_text in enumerate(lines, start=1):
        stripped = line_text.strip()
        if '<Route' not in stripped:
            continue

        # Try to extract path
        path_match = _ROUTE_JSX_PATH_RE.search(stripped)
        route_path = path_match.group(1) if path_match else None

        # Try to extract element component
        elem_match = _ROUTE_JSX_ELEMENT_RE.search(stripped)
        component = elem_match.group(1) if elem_match else None

        if route_path is not None or component is not None:
            refs.append((route_path, component, line_num))

    return refs


def _extract_router_object_refs(content: str) -> list[tuple[str | None, str | None, int]]:
    """Extract (path, component_name, line_number) from createBrowserRouter route objects.

    Looks for patterns like:
        { path: "/dashboard", element: <Dashboard /> }
    within createBrowserRouter([...]) blocks.
    """
    refs: list[tuple[str | None, str | None, int]] = []

    if not _CREATE_BROWSER_ROUTER_RE.search(content):
        return refs

    lines = content.split('\n')
    # Track when we're inside a createBrowserRouter block (simple brace counting)
    in_router_block = False
    brace_depth = 0

    for line_num, line_text in enumerate(lines, start=1):
        stripped = line_text.strip()

        if _CREATE_BROWSER_ROUTER_RE.search(stripped):
            in_router_block = True
            brace_depth = 0

        if in_router_block:
            brace_depth += stripped.count('(') + stripped.count('[') + stripped.count('{')
            brace_depth -= stripped.count(')') + stripped.count(']') + stripped.count('}')

            path_match = _ROUTER_OBJ_PATH_RE.search(stripped)
            elem_match = _ROUTER_OBJ_ELEMENT_RE.search(stripped)

            route_path = path_match.group(1) if path_match else None
            component = elem_match.group(1) if elem_match else None

            if route_path is not None or component is not None:
                refs.append((route_path, component, line_num))

            if brace_depth <= 0 and in_router_block and line_num > 1:
                in_router_block = False

    return refs


def validate_route_definitions(
    route_files: list[str],
    project_path: str,
) -> list[CriticIssue]:
    """Validate React Router route definitions reference existing components.

    Scans route/router files for React Router v6 patterns (<Route>,
    createBrowserRouter) and verifies that:
    - Referenced components are imported
    - Imported components are actually exported by their source modules
    - No duplicate route paths exist

    Read-only: only reads file contents, never modifies.
    """
    issues: list[CriticIssue] = []
    project_root = Path(project_path).resolve()

    for rel_path in route_files:
        source_file = project_root / rel_path
        if not source_file.is_file():
            continue

        try:
            content = source_file.read_text(encoding='utf-8', errors='replace')
        except OSError:
            logger.warning("route-validation: could not read %s", rel_path)
            continue

        # Build import map: component name → module path
        imports_map = _parse_imports_map(content)

        # Collect route references from both JSX and createBrowserRouter patterns
        route_refs = _extract_jsx_route_refs(content)
        route_refs.extend(_extract_router_object_refs(content))

        # Track route paths for duplicate detection
        seen_paths: dict[str, int] = {}  # path → first line number

        for route_path, component_name, line_num in route_refs:
            # Check for duplicate route paths
            if route_path is not None:
                if route_path in seen_paths:
                    issues.append(CriticIssue(
                        file=rel_path,
                        line=line_num,
                        severity='error',
                        category='route',
                        message=(
                            f"Duplicate route path '{route_path}' "
                            f"(first defined on line {seen_paths[route_path]})."
                        ),
                        suggested_fix=(
                            f"Remove the duplicate route for '{route_path}' or "
                            f"use a different path."
                        ),
                    ))
                else:
                    seen_paths[route_path] = line_num

            # Check component references
            if component_name is None:
                continue

            # Check if the component is imported
            if component_name not in imports_map:
                issues.append(CriticIssue(
                    file=rel_path,
                    line=line_num,
                    severity='error',
                    category='route',
                    message=(
                        f"Route element references '{component_name}' "
                        f"but it is not imported in this file."
                    ),
                    suggested_fix=(
                        f"Add an import for '{component_name}' at the top of the file."
                    ),
                ))
                continue

            # Component is imported — verify the source module exports it
            module_path = imports_map[component_name]
            if not _is_project_local_import(module_path):
                # External module (e.g., from a library) — skip deep check
                continue

            target = _resolve_import_path(module_path, source_file, project_root)
            if target is None:
                issues.append(CriticIssue(
                    file=rel_path,
                    line=line_num,
                    severity='error',
                    category='route',
                    message=(
                        f"Route element references '{component_name}' imported from "
                        f"'{module_path}', but the module cannot be resolved."
                    ),
                    suggested_fix=(
                        f"Create the module '{module_path}' and export '{component_name}' from it."
                    ),
                ))
                continue

            try:
                target_content = target.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue

            exported_names, has_default = _extract_exports(target_content)

            # Check if the component is in the named exports or is the default export
            # For default imports, the component name won't be in named exports
            # but has_default should be True
            if component_name not in exported_names and not has_default:
                target_rel = str(target.relative_to(project_root))
                issues.append(CriticIssue(
                    file=rel_path,
                    line=line_num,
                    severity='error',
                    category='route',
                    message=(
                        f"Route element references '{component_name}' but it is not "
                        f"exported from '{module_path}'. "
                        f"Module exports: {sorted(exported_names) if exported_names else 'none'}."
                    ),
                    suggested_fix=(
                        f"Export '{component_name}' from '{module_path}' "
                        f"(file: {target_rel})."
                    ),
                ))

    return issues
