# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for check_import_export_consistency() in code_validator/imports.py."""

import tempfile
from pathlib import Path


from code_validator.imports import check_import_export_consistency


class TestCheckImportExportConsistency:
    """Tests for the import/export consistency checker."""

    def _make_project(self, files: dict[str, str]) -> str:
        """Create a temp project directory with the given files.

        Args:
            files: mapping of relative path -> file content

        Returns:
            The project root directory path.
        """
        tmpdir = tempfile.mkdtemp()
        for rel_path, content in files.items():
            full = Path(tmpdir) / rel_path
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding='utf-8')
        return tmpdir

    # ----- No issues cases -----

    def test_empty_file_list(self, tmp_path):
        issues = check_import_export_consistency([], str(tmp_path))
        assert issues == []

    def test_no_ts_files(self, tmp_path):
        issues = check_import_export_consistency(['readme.md', 'style.css'], str(tmp_path))
        assert issues == []

    def test_valid_named_import(self):
        project = self._make_project({
            'src/utils.ts': 'export const helper = 1;\nexport function doStuff() {}\n',
            'src/main.ts': "import { helper, doStuff } from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert issues == []

    def test_valid_default_import(self):
        project = self._make_project({
            'src/Widget.tsx': 'export default function Widget() { return null; }\n',
            'src/App.tsx': "import Widget from './Widget';\n",
        })
        issues = check_import_export_consistency(['src/App.tsx'], project)
        assert issues == []

    def test_node_modules_import_skipped(self):
        """Requirement 2.10: SHALL not flag imports from node_modules."""
        project = self._make_project({
            'src/App.tsx': "import React from 'react';\nimport { useState } from 'react';\n",
        })
        issues = check_import_export_consistency(['src/App.tsx'], project)
        assert issues == []

    def test_namespace_import_skipped(self):
        project = self._make_project({
            'src/utils.ts': 'export const a = 1;\n',
            'src/main.ts': "import * as Utils from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert issues == []

    # ----- Named import mismatch cases -----

    def test_named_import_not_exported(self):
        """Requirement 2.6: flag named import referencing non-existent export."""
        project = self._make_project({
            'src/utils.ts': 'export const helper = 1;\n',
            'src/main.ts': "import { helper, missing } from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert len(issues) == 1
        assert issues[0].category == 'import-export'
        assert issues[0].severity == 'error'
        assert 'missing' in issues[0].message
        assert issues[0].file == 'src/main.ts'
        assert issues[0].line == 1

    def test_multiple_missing_named_imports(self):
        project = self._make_project({
            'src/utils.ts': 'export const a = 1;\n',
            'src/main.ts': "import { a, b, c } from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert len(issues) == 2
        names = {i.message for i in issues}
        assert any('b' in m for m in names)
        assert any('c' in m for m in names)

    # ----- Default import mismatch cases -----

    def test_default_import_no_default_export(self):
        """Requirement 2.7: flag default import from module with no default export."""
        project = self._make_project({
            'src/UserCard.ts': 'export const UserCard = "card";\n',
            'src/App.tsx': "import UserCard from './UserCard';\n",
        })
        issues = check_import_export_consistency(['src/App.tsx'], project)
        assert len(issues) == 1
        assert issues[0].category == 'import-export'
        assert issues[0].severity == 'error'
        assert 'default' in issues[0].message.lower()

    # ----- File resolution cases -----

    def test_resolves_tsx_extension(self):
        project = self._make_project({
            'src/Widget.tsx': 'export const Widget = () => null;\n',
            'src/App.tsx': "import { Widget } from './Widget';\n",
        })
        issues = check_import_export_consistency(['src/App.tsx'], project)
        assert issues == []

    def test_resolves_index_file(self):
        project = self._make_project({
            'src/components/index.ts': 'export const Button = "btn";\n',
            'src/App.tsx': "import { Button } from './components';\n",
        })
        issues = check_import_export_consistency(['src/App.tsx'], project)
        assert issues == []

    def test_unresolvable_import_skipped(self):
        """If the target file can't be found, skip it (tsc will catch it)."""
        project = self._make_project({
            'src/App.tsx': "import { Foo } from './nonexistent';\n",
        })
        issues = check_import_export_consistency(['src/App.tsx'], project)
        assert issues == []

    # ----- Export parsing cases -----

    def test_export_list_syntax(self):
        project = self._make_project({
            'src/utils.ts': 'const a = 1;\nconst b = 2;\nexport { a, b };\n',
            'src/main.ts': "import { a, b } from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert issues == []

    def test_export_as_alias(self):
        project = self._make_project({
            'src/utils.ts': 'const internal = 1;\nexport { internal as external };\n',
            'src/main.ts': "import { external } from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert issues == []

    def test_import_as_alias(self):
        """import { Foo as Bar } — we check 'Foo' against exports."""
        project = self._make_project({
            'src/utils.ts': 'export const Foo = 1;\n',
            'src/main.ts': "import { Foo as Bar } from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert issues == []

    def test_type_imports_skipped(self):
        """Type-only imports should not be flagged."""
        project = self._make_project({
            'src/types.ts': 'export interface User { name: string; }\n',
            'src/main.ts': "import { type User } from './types';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert issues == []

    def test_various_export_kinds(self):
        project = self._make_project({
            'src/lib.ts': (
                'export let x = 1;\n'
                'export var y = 2;\n'
                'export function fn() {}\n'
                'export class MyClass {}\n'
                'export type MyType = string;\n'
                'export interface MyInterface {}\n'
                'export enum MyEnum { A, B }\n'
            ),
            'src/main.ts': (
                "import { x, y, fn, MyClass, MyType, MyInterface, MyEnum } from './lib';\n"
            ),
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert issues == []

    def test_nonexistent_source_file_skipped(self):
        """If the modified file doesn't exist on disk, skip it."""
        issues = check_import_export_consistency(
            ['src/ghost.ts'], tempfile.mkdtemp()
        )
        assert issues == []

    def test_relative_parent_import(self):
        project = self._make_project({
            'src/utils.ts': 'export const helper = 1;\n',
            'src/pages/Home.tsx': "import { helper } from '../utils';\n",
        })
        issues = check_import_export_consistency(['src/pages/Home.tsx'], project)
        assert issues == []

    def test_suggested_fix_present(self):
        """Issues should include a suggested_fix."""
        project = self._make_project({
            'src/utils.ts': 'export const a = 1;\n',
            'src/main.ts': "import { missing } from './utils';\n",
        })
        issues = check_import_export_consistency(['src/main.ts'], project)
        assert len(issues) == 1
        assert issues[0].suggested_fix is not None
