# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Import / export consistency check for project-local TypeScript modules."""

import logging
import re
from pathlib import Path
from code_validator.models import CriticIssue

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Import / Export consistency check
# ---------------------------------------------------------------------------

# Regex patterns for parsing TypeScript imports
# Matches: import { Foo, Bar } from './module'
_NAMED_IMPORT_RE = re.compile(
    r'''import\s+\{([^}]+)\}\s+from\s+['"]([^'"]+)['"]''',
)
# Matches: import Foo from './module'
_DEFAULT_IMPORT_RE = re.compile(
    r'''import\s+([A-Za-z_$][A-Za-z0-9_$]*)\s+from\s+['"]([^'"]+)['"]''',
)
# Matches: import * as Foo from './module'  (namespace imports — always valid, skip checking)
_NAMESPACE_IMPORT_RE = re.compile(
    r'''import\s+\*\s+as\s+[A-Za-z_$][A-Za-z0-9_$]*\s+from\s+['"]([^'"]+)['"]''',
)

# Regex patterns for parsing TypeScript exports
# Matches: export const/let/var/function/class/type/interface/enum Name
_NAMED_EXPORT_DECL_RE = re.compile(
    r'''export\s+(?:const|let|var|function\*?|class|type|interface|enum|abstract\s+class)\s+([A-Za-z_$][A-Za-z0-9_$]*)''',
)
# Matches: export { Foo, Bar } or export { Foo as Baz }
_NAMED_EXPORT_LIST_RE = re.compile(
    r'''export\s+\{([^}]+)\}''',
)
# Matches: export default ...
_DEFAULT_EXPORT_RE = re.compile(
    r'''(?:^|(?<=\n))export\s+default\s''',
)

# File extensions to try when resolving a bare import path
_RESOLVE_EXTENSIONS = ['.ts', '.tsx', '.js', '.jsx']
_RESOLVE_INDEX_FILES = ['index.ts', 'index.tsx', 'index.js', 'index.jsx']


def _is_project_local_import(module_path: str) -> bool:
    """Return True if the import path is project-local (starts with ./ or ../)."""
    return module_path.startswith('./') or module_path.startswith('../')


def _resolve_import_path(module_path: str, source_file: Path, project_root: Path) -> Path | None:
    """Resolve a relative import path to an actual file on disk.

    Tries the path as-is, then with common TS/JS extensions, then as
    a directory with an index file. Returns None if nothing resolves.
    """
    source_dir = source_file.parent
    target = (source_dir / module_path).resolve()

    # If the path already has an extension and exists, use it
    if target.is_file():
        return target

    # Try adding extensions
    for ext in _RESOLVE_EXTENSIONS:
        candidate = target.parent / (target.name + ext)
        if candidate.is_file():
            return candidate

    # Try as a directory with index files
    if target.is_dir():
        for idx in _RESOLVE_INDEX_FILES:
            candidate = target / idx
            if candidate.is_file():
                return candidate

    return None


def _extract_exports(content: str) -> tuple[set[str], bool]:
    """Extract named exports and whether a default export exists from file content.

    Returns (named_exports, has_default_export).
    """
    named: set[str] = set()

    # Named export declarations: export const Foo, export function bar, etc.
    for m in _NAMED_EXPORT_DECL_RE.finditer(content):
        named.add(m.group(1))

    # Named export lists: export { Foo, Bar as Baz }
    for m in _NAMED_EXPORT_LIST_RE.finditer(content):
        items = m.group(1)
        for item in items.split(','):
            item = item.strip()
            if not item:
                continue
            # Handle "Foo as Bar" — the exported name is Bar
            if ' as ' in item:
                parts = item.split(' as ')
                named.add(parts[-1].strip())
            else:
                named.add(item)

    has_default = bool(_DEFAULT_EXPORT_RE.search(content))

    return named, has_default


def _parse_named_imports(import_clause: str) -> list[str]:
    """Parse the names from an import clause like 'Foo, Bar as Baz, type Qux'.

    Returns the local binding names. For 'X as Y', the imported name
    from the source module is X (that's what we need to check against exports).
    Skips type-only imports (prefixed with 'type ').
    """
    names: list[str] = []
    for item in import_clause.split(','):
        item = item.strip()
        if not item:
            continue
        # Skip type-only imports: import { type Foo } from ...
        if item.startswith('type '):
            continue
        # Handle "Foo as Bar" — the source export name is Foo
        if ' as ' in item:
            source_name = item.split(' as ')[0].strip()
            # Also skip if the source name starts with 'type '
            if source_name.startswith('type '):
                continue
            names.append(source_name)
        else:
            names.append(item)
    return names


def check_import_export_consistency(
    modified_files: list[str],
    project_path: str,
) -> list[CriticIssue]:
    """Analyze import/export consistency across modified .ts/.tsx files.

    For each modified TypeScript file, parses import statements, resolves
    project-local target files, extracts their exports, and flags:
    - Named imports referencing symbols not exported by the target module
    - Default imports from modules that have no default export

    Skips node_modules imports (only project-local imports are checked).
    Read-only: only reads file contents, never modifies.
    """
    issues: list[CriticIssue] = []
    project_root = Path(project_path).resolve()

    ts_files = [f for f in modified_files if f.endswith('.ts') or f.endswith('.tsx')]

    for rel_path in ts_files:
        source_file = project_root / rel_path
        if not source_file.is_file():
            continue

        try:
            content = source_file.read_text(encoding='utf-8', errors='replace')
        except OSError:
            logger.warning("import-export: could not read %s", rel_path)
            continue

        # Track line numbers for better issue reporting
        lines = content.split('\n')

        for line_num, line_text in enumerate(lines, start=1):
            stripped = line_text.strip()

            # Skip namespace imports — import * as X is always valid
            if _NAMESPACE_IMPORT_RE.search(stripped):
                continue

            # Check named imports: import { Foo, Bar } from './module'
            named_match = _NAMED_IMPORT_RE.search(stripped)
            if named_match:
                import_clause = named_match.group(1)
                module_path = named_match.group(2)

                if not _is_project_local_import(module_path):
                    continue

                target = _resolve_import_path(module_path, source_file, project_root)
                if target is None:
                    # Can't resolve the file — skip (tsc will catch this)
                    continue

                try:
                    target_content = target.read_text(encoding='utf-8', errors='replace')
                except OSError:
                    continue

                exported_names, _has_default = _extract_exports(target_content)
                imported_names = _parse_named_imports(import_clause)

                for name in imported_names:
                    if name not in exported_names:
                        target_rel = str(target.relative_to(project_root))
                        issues.append(CriticIssue(
                            file=rel_path,
                            line=line_num,
                            severity='error',
                            category='import-export',
                            message=(
                                f"Named import '{name}' not found in '{module_path}'. "
                                f"Module exports: {sorted(exported_names) if exported_names else 'none'}."
                            ),
                            suggested_fix=(
                                f"Check that '{name}' is exported from '{module_path}'. "
                                f"Available exports: {sorted(exported_names)}."
                            ) if exported_names else (
                                f"The module '{module_path}' has no named exports. "
                                f"Verify the export statement in {target_rel}."
                            ),
                        ))
                continue

            # Check default imports: import Foo from './module'
            default_match = _DEFAULT_IMPORT_RE.search(stripped)
            if default_match:
                _imported_name = default_match.group(1)
                module_path = default_match.group(2)

                if not _is_project_local_import(module_path):
                    continue

                target = _resolve_import_path(module_path, source_file, project_root)
                if target is None:
                    continue

                try:
                    target_content = target.read_text(encoding='utf-8', errors='replace')
                except OSError:
                    continue

                _exported_names, has_default = _extract_exports(target_content)

                if not has_default:
                    target_rel = str(target.relative_to(project_root))
                    issues.append(CriticIssue(
                        file=rel_path,
                        line=line_num,
                        severity='error',
                        category='import-export',
                        message=(
                            f"Default import from '{module_path}' but module has no default export."
                        ),
                        suggested_fix=(
                            f"Add 'export default' to {target_rel}, or change to a named import "
                            f"if the module uses named exports."
                        ),
                    ))

    return issues
