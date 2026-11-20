# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Every backend source and test file, and every script in the generated-project
template, carries the project's license header."""

from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
HEADER = (
    '# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n'
    '# SPDX-License-Identifier: Apache-2.0\n'
)


def test_every_python_file_starts_with_the_license_header():
    missing = [
        str(p.relative_to(BACKEND))
        for p in sorted(BACKEND.rglob('*.py'))
        if '.venv' not in p.parts and '__pycache__' not in p.parts
        and not p.read_text(encoding='utf-8').startswith(HEADER)
    ]
    assert missing == [], 'missing the two-line license header:\n' + '\n'.join(missing)


TEMPLATE = BACKEND.parent / 'template' / 'frontend-template'
JS_HEADER = (
    '// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n'
    '// SPDX-License-Identifier: Apache-2.0\n'
)


def test_every_template_script_starts_with_the_license_header():
    """The template's TypeScript and JavaScript are copied into every generated
    project; the license-header scan requires the header on them."""
    files = [
        p for ext in ('*.ts', '*.tsx', '*.js', '*.mjs') for p in TEMPLATE.rglob(ext)
        if 'node_modules' not in p.parts and 'dist' not in p.parts
    ]
    assert len(files) >= 10, files
    missing = sorted(str(p.relative_to(TEMPLATE)) for p in files
                     if not p.read_text(encoding='utf-8').startswith(JS_HEADER))
    assert missing == [], 'missing the two-line license header:\n' + '\n'.join(missing)


def test_template_ships_the_repository_license_scoped_to_its_files():
    """Every generated project gets a copy of the license with the template's
    files (Apache-2.0 section 4(a)). The preamble keeps it off the user's code."""
    text = (TEMPLATE / 'LICENSE').read_text(encoding='utf-8')
    assert text.endswith((BACKEND.parent / 'LICENSE').read_text(encoding='utf-8')), \
        'template/frontend-template/LICENSE must end with the repository LICENSE, unchanged'
    preamble = ' '.join(text.split('Apache License\n\nVersion 2.0, January 2004')[0].split())
    assert preamble.startswith('No-Code Frontend Builder project template '
                               'Copyright 2026 Amazon.com, Inc. or its affiliates.'), preamble
    assert 'The license does not cover code you add to the project.' in preamble, preamble
