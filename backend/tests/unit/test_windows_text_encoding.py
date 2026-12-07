# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Text I/O must not depend on the platform's default encoding.

On Windows, ``open()``, ``Path.read_text()`` and ``subprocess.run(text=True)``
without an ``encoding`` use the ANSI code page (cp1252), not UTF-8. Project
files, generated Markdown and npm/tsc output are UTF-8, so those calls fail
or garble text there. The desktop app also runs the backend in UTF-8 mode
(``PYTHONUTF8=1``); these tests keep the code correct without relying on it.

The behaviour test reproduces the Windows failure on any OS by running the
code under a Latin-1 locale with UTF-8 mode off.
"""

import ast
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
# Outside Latin-1 and cp1252 (→, Ω, ≤), inside what the documentation's
# emoji filter keeps.
TEXT = 'Flow → café Ω ≤ 5'


def _encoding_missing(call: ast.Call) -> str | None:
    """Return a description if this call does text I/O without encoding=."""
    kw = {k.arg for k in call.keywords}
    if 'encoding' in kw:
        return None
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ''
    if name in ('read_text', 'write_text'):
        return name
    if name in ('open', 'fdopen'):
        # Mode is the 2nd positional for open()/os.fdopen(), the 1st for Path.open().
        receiver = func.value if isinstance(func, ast.Attribute) else None
        module_call = isinstance(receiver, ast.Name) and receiver.id in ('os', 'io', 'builtins')
        if name == 'open' and isinstance(receiver, ast.Name) and receiver.id == 'os':
            return None  # os.open() returns a raw file descriptor: no text, no encoding
        positional_mode_index = 0 if receiver is not None and name == 'open' and not module_call else 1
        mode = None
        if len(call.args) > positional_mode_index:
            arg = call.args[positional_mode_index]
            if isinstance(arg, ast.Constant):
                mode = arg.value
        for k in call.keywords:
            if k.arg == 'mode' and isinstance(k.value, ast.Constant):
                mode = k.value.value
        if isinstance(mode, str) and 'b' in mode:
            return None
        return f'{name}() in text mode'
    if name in ('run', 'Popen', 'check_output'):
        for k in call.keywords:
            if k.arg in ('text', 'universal_newlines') and isinstance(k.value, ast.Constant) and k.value.value:
                return f'subprocess {name}(text=True)'
    return None


def _backend_sources():
    for path in sorted(BACKEND.rglob('*.py')):
        rel = path.relative_to(BACKEND)
        if rel.parts[0] in ('tests', '.venv') or path.name.startswith('test_') or path.name == 'conftest.py':
            continue
        yield rel, path


def test_backend_text_io_always_names_an_encoding():
    offenders = []
    for rel, path in _backend_sources():
        tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                what = _encoding_missing(node)
                if what:
                    offenders.append(f'{rel}:{node.lineno} {what}')
    assert offenders == [], 'text I/O without encoding= (cp1252 on Windows):\n' + '\n'.join(offenders)


def test_the_guard_recognises_each_form():
    def check(src):
        stmt = ast.parse(src).body[0]
        assert isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
        return _encoding_missing(stmt.value)
    assert check("p.read_text()") == 'read_text'
    assert check("p.write_text(s)") == 'write_text'
    assert check("open(f)") and check("open(f, 'w')") and check("p.open()")
    assert check("subprocess.run(c, text=True)")
    assert check("p.read_text(encoding='utf-8')") is None
    assert check("open(f, 'rb')") is None and check("p.open('rb')") is None
    assert check("os.open(path, os.O_RDONLY)") is None
    assert check("os.fdopen(fd, 'w')") and check("io.open(f)")
    assert check("subprocess.run(c, capture_output=True)") is None


SCRIPT = textwrap.dedent('''
    import json, locale, sys
    from pathlib import Path
    assert locale.getpreferredencoding(False).upper().replace('-', '') in ('ISO88591', 'LATIN1'), locale.getpreferredencoding(False)
    assert not sys.flags.utf8_mode
    import architecture_service as svc, project_files, project_service
    from state import AppState
    root = Path(sys.argv[1]); text = sys.argv[2]
    project_files.PROJECTS_DIR = root.parent
    state = AppState(); state.set_project('proj', {'id': 'proj', 'path': str(root)})
    out = {}
    def fake_stream(prompt, cwd, app_state, settings=None, **kwargs):
        yield '# Documentation'
        yield text
    svc.run_kiro_stream = fake_stream
    events = [json.loads(l[6:]) for chunk in svc.generate_architecture('proj', {'force': True}, state)()
              for l in chunk.splitlines() if l.startswith('data: ')]
    out['generate_errors'] = [e['error'] for e in events if 'error' in e]
    out['saved'] = (root / svc.DOC_FILENAME).read_bytes().decode('utf-8') if (root / svc.DOC_FILENAME).exists() else None
    out['read'] = svc.get_architecture('proj', state)
    cached = [json.loads(l[6:]) for chunk in svc.generate_architecture('proj', {}, state)()
              for l in chunk.splitlines() if l.startswith('data: ')]
    out['cached'] = cached[0].get('text')
    (root / 'package.json').write_bytes(json.dumps({'description': text, 'scripts': {'dev': 'vite'}}).encode('utf-8'))
    out['detected'] = (project_service.fallback_project_detection(root) or {}).get('description')
    print('RESULT ' + json.dumps(out))
''')


@pytest.mark.skipif(sys.platform == 'win32', reason='reproduces the Windows code page on POSIX')
def test_documentation_and_import_survive_a_non_utf8_locale(tmp_path):
    root = tmp_path / 'proj'
    (root / 'src').mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(('LC_', 'LANG', 'PYTHONUTF8'))}
    env.update(LC_ALL='en_US.ISO8859-1', PYTHONUTF8='0', PYTHONPATH=str(BACKEND))
    probe = subprocess.run([sys.executable, '-X', 'utf8=0', '-c', 'import locale; print(locale.getpreferredencoding(False))'],
                           env=env, capture_output=True, text=True, encoding='utf-8', timeout=30)
    if 'ISO8859' not in probe.stdout.upper().replace('-', '') and 'LATIN' not in probe.stdout.upper():
        pytest.skip(f'no Latin-1 locale on this machine ({probe.stdout.strip()})')
    result = subprocess.run([sys.executable, '-X', 'utf8=0', '-c', SCRIPT, str(root), TEXT],
                            cwd=BACKEND, env=env, capture_output=True, timeout=120)
    stderr = result.stderr.decode('utf-8', 'replace')
    assert result.returncode == 0, stderr[-3000:]
    line = [ln for ln in result.stdout.decode('ascii', 'replace').splitlines() if ln.startswith('RESULT ')][-1]
    out = json.loads(line[len('RESULT '):])
    assert out['generate_errors'] == []
    assert out['saved'] is not None and TEXT in out['saved'], 'the generated document was saved as UTF-8'
    assert TEXT in out['read']
    assert TEXT in out['cached']
    assert out['detected'] == TEXT, 'package.json is read as UTF-8 on import'
