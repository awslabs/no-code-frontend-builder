# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Code Validator: read-only diagnostic suite for the code generation pipeline.

Runs a 5-check diagnostic suite on modified files and returns a structured
CriticVerdict. Never creates, modifies, or deletes files on disk.

The package is organised by check, mirroring its test files:

- ``models``        shared dataclasses and ModifiedFileTracker
- ``tsc``           TypeScript compile with the project's installed compiler
- ``imports``       import/export consistency and module resolution helpers
- ``routes``        React Router route definitions
- ``mock_data``     mock object shapes versus declared types
- ``stub_handlers`` stub / empty event handlers
- ``reflection``    run_code_validation and the generate → validate → fix loop

Only the two names below are used outside the package (kiro_integration);
everything else is imported from its own module.
"""

from code_validator.models import ModifiedFileTracker
from code_validator.reflection import run_reflection_loop

__all__ = ['ModifiedFileTracker', 'run_reflection_loop']
