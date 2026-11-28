# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Mock data shape validation: typed mock objects versus their declared interfaces."""

import logging
import re
from pathlib import Path
from code_validator.imports import _is_project_local_import, _resolve_import_path
from code_validator.models import CriticIssue
from code_validator.routes import _parse_imports_map

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Mock Data Shape Validation
# ---------------------------------------------------------------------------

# Patterns for typed mock declarations:
# const mockData: TypeName = { ... }
# export const mockData: TypeName = { ... }
# const mockData: TypeName[] = [{ ... }]
_TYPED_DECL_RE = re.compile(
    r'''(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*:\s*([A-Za-z_$][A-Za-z0-9_$<>,\s]*?)(\[\])?\s*=''',
)

# Type assertion on closing line: } as TypeName  or  ] as TypeName
_AS_ASSERTION_LINE_RE = re.compile(
    r'''^\s*[}\]]\s*as\s+([A-Za-z_$][A-Za-z0-9_$]*)''',
)

# Satisfies on closing line: } satisfies TypeName  or  ] satisfies TypeName
_SATISFIES_LINE_RE = re.compile(
    r'''^\s*[}\]]\s*satisfies\s+([A-Za-z_$][A-Za-z0-9_$]*)''',
)

# Variable assignment without type annotation (for as/satisfies lookback)
_UNTYPED_DECL_RE = re.compile(
    r'''(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*[{\[]''',
)

# Interface field: name: type  or  name?: type
_INTERFACE_FIELD_RE = re.compile(
    r'''^\s*(?:readonly\s+)?([A-Za-z_$][A-Za-z0-9_$]*)\s*(\?)?:\s*(.+?)\s*;?\s*$''',
)

# Interface declaration block
_INTERFACE_DECL_RE = re.compile(
    r'''(?:export\s+)?interface\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:extends\s+[^{]*)?\{''',
)

# Type alias with object literal: type Foo = { ... }
_TYPE_ALIAS_OBJ_RE = re.compile(
    r'''(?:export\s+)?type\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*\{''',
)

# Object keys in mock data: { key1: ..., key2: ... }
_OBJECT_KEY_RE = re.compile(
    r'''^\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*[:?]''',
)


def _extract_interface_fields(content: str, type_name: str) -> dict[str, bool] | None:
    """Extract fields from a TypeScript interface or type alias.

    Returns a dict of field_name → is_required, or None if the type
    is not found in the content.
    """
    # Try interface declaration
    for m in _INTERFACE_DECL_RE.finditer(content):
        if m.group(1) != type_name:
            continue
        return _parse_type_body(content, m.end() - 1)

    # Try type alias with object literal
    for m in _TYPE_ALIAS_OBJ_RE.finditer(content):
        if m.group(1) != type_name:
            continue
        return _parse_type_body(content, m.end() - 1)

    return None


def _parse_type_body(content: str, brace_start: int) -> dict[str, bool]:
    """Parse the body of an interface/type starting at the opening brace.

    Returns field_name → is_required mapping.
    """
    fields: dict[str, bool] = {}
    depth = 0
    body_start = None

    for i in range(brace_start, len(content)):
        ch = content[i]
        if ch == '{':
            depth += 1
            if depth == 1:
                body_start = i + 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                # Extract the body between the outermost braces
                body = content[body_start:i] if body_start is not None else ''
                for line in body.split('\n'):
                    line = line.strip()
                    if not line or line.startswith('//') or line.startswith('/*'):
                        continue
                    fm = _INTERFACE_FIELD_RE.match(line)
                    if fm:
                        field_name = fm.group(1)
                        is_optional = fm.group(2) == '?'
                        fields[field_name] = not is_optional
                return fields

    return fields


def _extract_mock_object_keys(content: str, var_name: str) -> set[str] | None:
    """Extract top-level keys from a mock data object declaration.

    Finds the variable assignment and parses the first object literal's keys.
    For arrays, parses the first element's keys.
    Returns None if the variable or its object body can't be found.
    """
    # Find the assignment: varName = { ... } or varName = [{ ... }]
    pattern = re.compile(
        rf'''(?:export\s+)?(?:const|let|var)\s+{re.escape(var_name)}\s*(?::[^=]*)?\s*=\s*''',
    )
    m = pattern.search(content)
    if not m:
        return None

    rest = content[m.end():]
    # Skip whitespace
    rest = rest.lstrip()

    # Determine if it's an array or object
    if rest.startswith('['):
        # Find the first { in the array
        brace_idx = rest.find('{')
        if brace_idx == -1:
            return None
        rest = rest[brace_idx:]
    elif not rest.startswith('{'):
        return None

    # Parse the object keys from the first { ... }
    keys: set[str] = set()
    depth = 0
    body_start = None

    for i, ch in enumerate(rest):
        if ch == '{':
            depth += 1
            if depth == 1:
                body_start = i + 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                body = rest[body_start:i] if body_start is not None else ''
                # Only parse top-level keys (depth == 1 relative to our object)
                inner_depth = 0
                for line in body.split('\n'):
                    stripped = line.strip()
                    if not stripped:
                        continue
                    # Track nested braces/brackets to skip nested objects
                    inner_depth += stripped.count('{') + stripped.count('[')
                    inner_depth -= stripped.count('}') + stripped.count(']')
                    # Only parse keys at the top level of this object
                    if inner_depth <= 0:
                        inner_depth = 0
                    km = _OBJECT_KEY_RE.match(stripped)
                    if km and inner_depth <= (stripped.count('{') + stripped.count('[')):
                        keys.add(km.group(1))
                return keys

    return None


def _find_type_source(
    content: str,
    type_name: str,
    source_file: Path,
    project_root: Path,
) -> str | None:
    """Find the source file content where a type is defined.

    Checks imports in the file to find where the type comes from,
    then reads that file. Returns the file content or None.
    """
    # Check if the type is defined in the same file
    if _INTERFACE_DECL_RE.search(content) or _TYPE_ALIAS_OBJ_RE.search(content):
        fields = _extract_interface_fields(content, type_name)
        if fields is not None:
            return content

    # Look through imports to find the type source
    imports_map = _parse_imports_map(content)

    # Also check type-only imports: import type { Foo } from '...'
    type_import_re = re.compile(
        r'''import\s+type\s+\{([^}]+)\}\s+from\s+['"]([^'"]+)['"]''',
    )
    for m in type_import_re.finditer(content):
        names = [n.strip() for n in m.group(1).split(',')]
        for name in names:
            if ' as ' in name:
                name = name.split(' as ')[0].strip()
            if name == type_name:
                imports_map[type_name] = m.group(2)

    # Also check inline type imports: import { type Foo } from '...'
    inline_type_re = re.compile(
        r'''import\s+\{[^}]*\btype\s+''' + re.escape(type_name) + r'''[^}]*\}\s+from\s+['"]([^'"]+)['"]''',
    )
    itm = inline_type_re.search(content)
    if itm:
        imports_map[type_name] = itm.group(1)

    module_path = imports_map.get(type_name)
    if not module_path:
        return None

    if not _is_project_local_import(module_path):
        return None

    target = _resolve_import_path(module_path, source_file, project_root)
    if target is None:
        return None

    try:
        return target.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None


def _clean_type_name(raw_type: str) -> str:
    """Strip generic parameters, array brackets, and whitespace from a type annotation.

    Examples:
        'User[]' → 'User'
        'Array<User>' → 'User'
        'Partial<User>' → 'User'
        'Record<string, User>' → 'User'
        'User' → 'User'
    """
    name = raw_type.strip()
    # Remove trailing []
    name = re.sub(r'\[\]$', '', name)
    # Handle Array<T>, Partial<T>, Required<T>, Readonly<T>, etc.
    generic_match = re.match(r'^(?:Array|Partial|Required|Readonly|Record)\s*<\s*(?:.*,\s*)?([A-Za-z_$][A-Za-z0-9_$]*)\s*>$', name)
    if generic_match:
        name = generic_match.group(1)
    # Handle simple generic: SomeType<T> → SomeType
    name = re.sub(r'<.*>$', '', name)
    return name.strip()


def validate_mock_data_shapes(
    mock_files: list[str],
    project_path: str,
) -> list[CriticIssue]:
    """Validate that mock data shapes match their corresponding TypeScript interfaces.

    For each mock/fixture/data file:
    1. Find typed variable declarations (explicit type annotations, as-assertions, satisfies)
    2. Resolve the TypeScript interface/type the mock references
    3. Extract required fields from the interface
    4. Extract keys from the mock data object
    5. Flag any required fields missing from the mock data

    Read-only: only reads file contents, never modifies.
    """
    issues: list[CriticIssue] = []
    project_root = Path(project_path).resolve()

    for rel_path in mock_files:
        source_file = project_root / rel_path
        if not source_file.is_file():
            continue

        if not (rel_path.endswith('.ts') or rel_path.endswith('.tsx')):
            continue

        try:
            content = source_file.read_text(encoding='utf-8', errors='replace')
        except OSError:
            logger.warning("mock-data: could not read %s", rel_path)
            continue

        # Collect typed declarations: (var_name, type_name, line_number)
        typed_decls: list[tuple[str, str, int]] = []

        lines = content.split('\n')
        # Track untyped variable declarations for as/satisfies lookback
        # Maps var_name → declaration line number
        pending_untyped: dict[str, int] = {}

        for line_num, line_text in enumerate(lines, start=1):
            # Check explicit type annotation: const x: Type = ...
            m = _TYPED_DECL_RE.search(line_text)
            if m:
                var_name = m.group(1)
                raw_type = m.group(2)
                type_name = _clean_type_name(raw_type)
                if type_name and type_name[0].isupper():
                    typed_decls.append((var_name, type_name, line_num))
                continue

            # Check for untyped declaration start: const x = { or const x = [
            um = _UNTYPED_DECL_RE.search(line_text)
            if um:
                pending_untyped[um.group(1)] = line_num

            # Check for } as TypeName or ] as TypeName (closing line)
            am = _AS_ASSERTION_LINE_RE.search(line_text)
            if am:
                type_name = _clean_type_name(am.group(1))
                if type_name and type_name[0].isupper() and pending_untyped:
                    # Associate with the most recent untyped declaration
                    last_var = max(pending_untyped, key=lambda name: pending_untyped[name])
                    decl_line = pending_untyped.pop(last_var)
                    typed_decls.append((last_var, type_name, decl_line))
                continue

            # Check for } satisfies TypeName or ] satisfies TypeName
            sm = _SATISFIES_LINE_RE.search(line_text)
            if sm:
                type_name = _clean_type_name(sm.group(1))
                if type_name and type_name[0].isupper() and pending_untyped:
                    last_var = max(pending_untyped, key=lambda name: pending_untyped[name])
                    decl_line = pending_untyped.pop(last_var)
                    typed_decls.append((last_var, type_name, decl_line))

        # For each typed declaration, validate the mock data shape
        for var_name, type_name, line_num in typed_decls:
            # Find the interface/type definition
            type_source = _find_type_source(
                content, type_name, source_file, project_root,
            )
            if type_source is None:
                logger.warning(
                    "mock-data: could not find type '%s' for variable '%s' in %s",
                    type_name, var_name, rel_path,
                )
                continue

            fields = _extract_interface_fields(type_source, type_name)
            if fields is None:
                continue

            required_fields = {name for name, required in fields.items() if required}
            if not required_fields:
                continue

            # Extract mock object keys
            mock_keys = _extract_mock_object_keys(content, var_name)
            if mock_keys is None:
                continue

            # Find missing required fields
            missing = required_fields - mock_keys
            if missing:
                for field_name in sorted(missing):
                    issues.append(CriticIssue(
                        file=rel_path,
                        line=line_num,
                        severity='warning',
                        category='mock-data',
                        message=(
                            f"Mock data '{var_name}' is missing required field "
                            f"'{field_name}' defined in {type_name} interface."
                        ),
                        suggested_fix=(
                            f"Add '{field_name}' field to the '{var_name}' mock data object."
                        ),
                    ))

    return issues
