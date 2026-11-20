# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for validate_mock_data_shapes() in code_validator/mock_data.py."""

import os
import shutil
import tempfile
import unittest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from code_validator.mock_data import (
    validate_mock_data_shapes,
    _extract_interface_fields,
    _extract_mock_object_keys,
    _clean_type_name,
)


class TestCleanTypeName(unittest.TestCase):
    """Tests for _clean_type_name helper."""

    def test_plain_type(self):
        assert _clean_type_name('User') == 'User'

    def test_array_suffix(self):
        assert _clean_type_name('User[]') == 'User'

    def test_array_generic(self):
        assert _clean_type_name('Array<User>') == 'User'

    def test_partial_generic(self):
        assert _clean_type_name('Partial<User>') == 'User'

    def test_required_generic(self):
        assert _clean_type_name('Required<User>') == 'User'

    def test_readonly_generic(self):
        assert _clean_type_name('Readonly<User>') == 'User'

    def test_record_generic(self):
        assert _clean_type_name('Record<string, User>') == 'User'

    def test_whitespace_stripped(self):
        assert _clean_type_name('  User  ') == 'User'

    def test_generic_type_param_stripped(self):
        assert _clean_type_name('Response<Data>') == 'Response'


class TestExtractInterfaceFields(unittest.TestCase):
    """Tests for _extract_interface_fields helper."""

    def test_interface_required_and_optional(self):
        content = """
interface User {
  id: string;
  name: string;
  email: string;
  age?: number;
}
"""
        fields = _extract_interface_fields(content, 'User')
        assert fields is not None
        assert fields['id'] is True
        assert fields['name'] is True
        assert fields['email'] is True
        assert fields['age'] is False

    def test_type_alias_object(self):
        content = """
type Config = {
  host: string;
  port: number;
  debug?: boolean;
};
"""
        fields = _extract_interface_fields(content, 'Config')
        assert fields is not None
        assert fields['host'] is True
        assert fields['port'] is True
        assert fields['debug'] is False

    def test_exported_interface(self):
        content = """
export interface Product {
  id: string;
  title: string;
  price: number;
  description?: string;
}
"""
        fields = _extract_interface_fields(content, 'Product')
        assert fields is not None
        assert fields['id'] is True
        assert fields['title'] is True
        assert fields['price'] is True
        assert fields['description'] is False

    def test_readonly_field_is_required(self):
        content = """
interface Item {
  readonly id: string;
  name: string;
}
"""
        fields = _extract_interface_fields(content, 'Item')
        assert fields is not None
        assert fields['id'] is True
        assert fields['name'] is True

    def test_type_not_found_returns_none(self):
        content = "interface Other { x: number; }"
        assert _extract_interface_fields(content, 'Missing') is None

    def test_interface_with_extends(self):
        content = """
interface Admin extends User {
  role: string;
  permissions?: string[];
}
"""
        fields = _extract_interface_fields(content, 'Admin')
        assert fields is not None
        assert fields['role'] is True
        assert fields['permissions'] is False


class TestExtractMockObjectKeys(unittest.TestCase):
    """Tests for _extract_mock_object_keys helper."""

    def test_simple_object(self):
        content = """
export const mockUser: User = {
  name: 'John',
  email: 'john@example.com',
};
"""
        keys = _extract_mock_object_keys(content, 'mockUser')
        assert keys is not None
        assert 'name' in keys
        assert 'email' in keys

    def test_array_of_objects(self):
        content = """
export const mockUsers: User[] = [
  {
    name: 'John',
    email: 'john@example.com',
  },
];
"""
        keys = _extract_mock_object_keys(content, 'mockUsers')
        assert keys is not None
        assert 'name' in keys
        assert 'email' in keys

    def test_variable_not_found(self):
        content = "const other = {};"
        assert _extract_mock_object_keys(content, 'missing') is None

    def test_untyped_object(self):
        content = """
export const data = {
  foo: 1,
  bar: 'hello',
};
"""
        keys = _extract_mock_object_keys(content, 'data')
        assert keys is not None
        assert 'foo' in keys
        assert 'bar' in keys


class TestValidateMockDataShapes(unittest.TestCase):
    """Integration tests for validate_mock_data_shapes."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        # Create types file
        types_dir = os.path.join(self.tmpdir, 'src', 'types')
        os.makedirs(types_dir)
        with open(os.path.join(types_dir, 'index.ts'), 'w') as f:
            f.write(
                'export interface User {\n'
                '  id: string;\n'
                '  name: string;\n'
                '  email: string;\n'
                '  age?: number;\n'
                '}\n'
                '\n'
                'export interface Product {\n'
                '  id: string;\n'
                '  title: string;\n'
                '  price: number;\n'
                '  description?: string;\n'
                '}\n'
            )
        self.mock_dir = os.path.join(self.tmpdir, 'src', 'data')
        os.makedirs(self.mock_dir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir)

    def _write_mock(self, filename: str, content: str) -> str:
        filepath = os.path.join(self.mock_dir, filename)
        with open(filepath, 'w') as f:
            f.write(content)
        return f'src/data/{filename}'

    def test_typed_declaration_missing_field(self):
        rel = self._write_mock('mockUsers.ts', (
            "import { User } from '../types';\n"
            "\n"
            "export const mockUsers: User[] = [\n"
            "  {\n"
            "    id: '1',\n"
            "    name: 'John',\n"
            "  },\n"
            "];\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        assert len(issues) == 1
        assert issues[0].category == 'mock-data'
        assert issues[0].severity == 'warning'
        assert 'email' in issues[0].message

    def test_type_assertion_missing_field(self):
        rel = self._write_mock('mockProduct.ts', (
            "import { Product } from '../types';\n"
            "\n"
            "export const mockProduct = {\n"
            "  id: '1',\n"
            "  title: 'Widget',\n"
            "} as Product;\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        assert len(issues) == 1
        assert 'price' in issues[0].message

    def test_satisfies_all_fields_present(self):
        rel = self._write_mock('fixture.ts', (
            "import { User } from '../types';\n"
            "\n"
            "export const testUser = {\n"
            "  id: '1',\n"
            "  name: 'Test',\n"
            "  email: 'test@example.com',\n"
            "} satisfies User;\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        assert len(issues) == 0

    def test_all_required_fields_present_no_issues(self):
        rel = self._write_mock('complete.ts', (
            "import { User } from '../types';\n"
            "\n"
            "export const mockUser: User = {\n"
            "  id: '1',\n"
            "  name: 'John',\n"
            "  email: 'john@example.com',\n"
            "};\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        assert len(issues) == 0

    def test_optional_fields_not_flagged(self):
        rel = self._write_mock('noOptional.ts', (
            "import { User } from '../types';\n"
            "\n"
            "export const mockUser: User = {\n"
            "  id: '1',\n"
            "  name: 'John',\n"
            "  email: 'john@example.com',\n"
            "};\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        # age is optional, so no issues
        assert len(issues) == 0

    def test_nonexistent_file_skipped(self):
        issues = validate_mock_data_shapes(['src/data/nope.ts'], self.tmpdir)
        assert len(issues) == 0

    def test_non_ts_file_skipped(self):
        issues = validate_mock_data_shapes(['src/data/mock.json'], self.tmpdir)
        assert len(issues) == 0

    def test_local_interface_in_same_file(self):
        rel = self._write_mock('localMock.ts', (
            "interface Config {\n"
            "  host: string;\n"
            "  port: number;\n"
            "  debug?: boolean;\n"
            "}\n"
            "\n"
            "export const mockConfig: Config = {\n"
            "  host: 'localhost',\n"
            "};\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        assert len(issues) == 1
        assert 'port' in issues[0].message

    def test_multiple_missing_fields(self):
        rel = self._write_mock('sparse.ts', (
            "import { User } from '../types';\n"
            "\n"
            "export const sparseUser: User = {\n"
            "  id: '1',\n"
            "};\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        assert len(issues) == 2
        messages = [i.message for i in issues]
        assert any('email' in m for m in messages)
        assert any('name' in m for m in messages)

    def test_suggested_fix_present(self):
        rel = self._write_mock('fixable.ts', (
            "import { User } from '../types';\n"
            "\n"
            "export const mockUser: User = {\n"
            "  id: '1',\n"
            "  name: 'John',\n"
            "};\n"
        ))
        issues = validate_mock_data_shapes([rel], self.tmpdir)
        assert len(issues) == 1
        assert issues[0].suggested_fix is not None
        assert 'email' in issues[0].suggested_fix

    def test_empty_file_list(self):
        issues = validate_mock_data_shapes([], self.tmpdir)
        assert len(issues) == 0

    def test_multiple_files(self):
        rel1 = self._write_mock('mock1.ts', (
            "import { User } from '../types';\n"
            "\n"
            "export const user1: User = {\n"
            "  id: '1',\n"
            "  name: 'A',\n"
            "};\n"
        ))
        rel2 = self._write_mock('mock2.ts', (
            "import { Product } from '../types';\n"
            "\n"
            "export const prod1: Product = {\n"
            "  id: '1',\n"
            "};\n"
        ))
        issues = validate_mock_data_shapes([rel1, rel2], self.tmpdir)
        # mock1 missing email, mock2 missing title and price
        assert len(issues) == 3


if __name__ == '__main__':
    unittest.main()
