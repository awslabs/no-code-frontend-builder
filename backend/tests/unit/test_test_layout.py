# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Backend tests live under tests/, not beside the application modules.

backend/ used to mix 56 application modules with 67 test_*.py files and an
integration-tests/ directory. Tests are now tests/unit/ and
tests/integration/, with the shared fixtures in tests/conftest.py.
"""

from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]


def test_no_test_files_beside_the_application_modules():
    stray = sorted(p.name for p in BACKEND.glob('*.py') if p.name.startswith('test_') or p.name == 'conftest.py')
    assert stray == []
    assert not (BACKEND / 'integration-tests').exists()


def test_tests_are_split_into_unit_and_integration():
    assert (BACKEND / 'tests' / 'conftest.py').is_file()
    assert len(list((BACKEND / 'tests' / 'unit').glob('test_*.py'))) > 50
    assert len(list((BACKEND / 'tests' / 'integration').glob('test_*.py'))) > 10
