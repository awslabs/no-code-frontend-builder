# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for detect_stub_handlers() in code_validator/stub_handlers.py."""

import os
import pytest

from code_validator.stub_handlers import detect_stub_handlers


@pytest.fixture
def project_dir(tmp_path):
    """Create a temporary project directory."""
    return str(tmp_path)


def _write_file(project_dir: str, rel_path: str, content: str) -> str:
    """Write a file and return its relative path."""
    full = os.path.join(project_dir, rel_path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, 'w') as f:
        f.write(content)
    return rel_path


# ---------------------------------------------------------------------------
# Empty handler bodies
# ---------------------------------------------------------------------------

class TestEmptyHandlers:
    def test_empty_onclick_arrow(self, project_dir):
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = () => (
  <button onClick={() => {}}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert issues[0].category == 'stub-handler'
        assert issues[0].severity == 'warning'
        assert 'onClick' in issues[0].message
        assert 'empty' in issues[0].message.lower()

    def test_empty_onchange(self, project_dir):
        path = _write_file(project_dir, 'src/Input.tsx', '''
const Input = () => (
  <input onChange={() => {}} />
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'onChange' in issues[0].message

    def test_onclick_undefined(self, project_dir):
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = () => (
  <button onClick={() => undefined}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'undefined' in issues[0].message.lower() or 'stub' in issues[0].message.lower()


# ---------------------------------------------------------------------------
# Console-only handlers
# ---------------------------------------------------------------------------

class TestConsoleOnlyHandlers:
    def test_console_log_only(self, project_dir):
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = () => (
  <button onClick={() => console.log("clicked")}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'console' in issues[0].message.lower()

    def test_console_log_in_braces(self, project_dir):
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = () => (
  <button onClick={() => { console.log("clicked"); }}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'console' in issues[0].message.lower()


# ---------------------------------------------------------------------------
# preventDefault-only onSubmit
# ---------------------------------------------------------------------------

class TestPreventDefaultOnly:
    def test_onsubmit_prevent_default_only(self, project_dir):
        path = _write_file(project_dir, 'src/Form.tsx', '''
const Form = () => (
  <form onSubmit={(e) => { e.preventDefault(); }}>
    <button type="submit">Submit</button>
  </form>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'onSubmit' in issues[0].message
        assert 'preventDefault' in issues[0].message


# ---------------------------------------------------------------------------
# TODO/FIXME-only handlers
# ---------------------------------------------------------------------------

class TestTodoFixmeHandlers:
    def test_todo_only_handler(self, project_dir):
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = () => (
  <button onClick={() => { // TODO: implement click handler
  }}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'TODO' in issues[0].message or 'stub' in issues[0].message.lower()

    def test_fixme_only_handler(self, project_dir):
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = () => (
  <button onClick={() => {
    // FIXME: wire up click handler
  }}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1


# ---------------------------------------------------------------------------
# Standalone handler declarations (handleX / onX)
# ---------------------------------------------------------------------------

class TestStandaloneHandlers:
    def test_empty_const_handle_click(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
const handleClick = () => {};
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'handleClick' in issues[0].message

    def test_empty_function_handle_submit(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
function handleSubmit(e: React.FormEvent) {
}
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'handleSubmit' in issues[0].message

    def test_console_only_handle_change(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
const handleChange = (e: React.ChangeEvent) => {
  console.log(e.target.value);
};
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'console' in issues[0].message.lower()

    def test_bare_return_handler(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
function handleClick() {
  return;
}
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'return' in issues[0].message.lower()


# ---------------------------------------------------------------------------
# Handlers that should NOT be flagged
# ---------------------------------------------------------------------------

class TestNonStubHandlers:
    def test_handler_calls_function(self, project_dir):
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = ({ onAction }) => (
  <button onClick={() => onAction()}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 0

    def test_handler_updates_state(self, project_dir):
        path = _write_file(project_dir, 'src/Counter.tsx', '''
const Counter = () => {
  const [count, setCount] = useState(0);
  return <button onClick={() => setCount(count + 1)}>+</button>;
};
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 0

    def test_handler_dispatches(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
const Component = () => (
  <button onClick={() => { dispatch(increment()); }}>+</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 0

    def test_handler_navigates(self, project_dir):
        path = _write_file(project_dir, 'src/Nav.tsx', '''
const Nav = () => (
  <button onClick={() => navigate('/home')}>Home</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 0

    def test_standalone_handler_with_logic(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
const handleClick = () => {
  setLoading(true);
  fetchData();
};
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 0

    def test_onsubmit_with_real_logic(self, project_dir):
        path = _write_file(project_dir, 'src/Form.tsx', '''
const Form = () => (
  <form onSubmit={(e) => {
    e.preventDefault();
    submitForm(formData);
  }}>
    <button type="submit">Submit</button>
  </form>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 0

    def test_function_handler_with_state(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
function handleChange(e: React.ChangeEvent<HTMLInputElement>) {
  setName(e.target.value);
}
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 0


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

class TestEdgeCases:
    def test_empty_file_list(self, project_dir):
        issues = detect_stub_handlers([], project_dir)
        assert issues == []

    def test_nonexistent_file(self, project_dir):
        issues = detect_stub_handlers(['nonexistent.tsx'], project_dir)
        assert issues == []

    def test_non_ts_file_skipped(self, project_dir):
        """Files that don't end in .ts/.tsx should still be processed if passed."""
        path = _write_file(project_dir, 'src/Button.tsx', '''
const Button = () => (
  <button onClick={() => {}}>Click</button>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1

    def test_multiple_stubs_in_one_file(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
const Component = () => (
  <div>
    <button onClick={() => {}}>A</button>
    <input onChange={() => console.log("change")} />
  </div>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 2

    def test_mixed_stub_and_real(self, project_dir):
        path = _write_file(project_dir, 'src/Component.tsx', '''
const Component = () => (
  <div>
    <button onClick={() => {}}>Stub</button>
    <button onClick={() => doSomething()}>Real</button>
  </div>
);
''')
        issues = detect_stub_handlers([path], project_dir)
        assert len(issues) == 1
        assert 'empty' in issues[0].message.lower()
