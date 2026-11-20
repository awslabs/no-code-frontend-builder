# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for validate_route_definitions() in code_validator/routes.py."""

import tempfile
from pathlib import Path


from code_validator.routes import validate_route_definitions


class TestValidateRouteDefinitions:
    """Tests for the route definition validator."""

    def _make_project(self, files: dict[str, str]) -> str:
        """Create a temp project directory with the given files."""
        tmpdir = tempfile.mkdtemp()
        for rel_path, content in files.items():
            full = Path(tmpdir) / rel_path
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding='utf-8')
        return tmpdir

    # ----- No issues cases -----

    def test_empty_file_list(self, tmp_path):
        issues = validate_route_definitions([], str(tmp_path))
        assert issues == []

    def test_valid_jsx_routes(self):
        project = self._make_project({
            'src/pages/Home.tsx': 'export default function Home() { return null; }\n',
            'src/pages/About.tsx': 'export default function About() { return null; }\n',
            'src/App.tsx': (
                "import Home from './pages/Home';\n"
                "import About from './pages/About';\n"
                "\n"
                "function App() {\n"
                "  return (\n"
                "    <Routes>\n"
                '      <Route path="/" element={<Home />} />\n'
                '      <Route path="/about" element={<About />} />\n'
                "    </Routes>\n"
                "  );\n"
                "}\n"
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert issues == []

    def test_valid_create_browser_router(self):
        project = self._make_project({
            'src/pages/Home.tsx': 'export default function Home() { return null; }\n',
            'src/pages/Dashboard.tsx': 'export default function Dashboard() { return null; }\n',
            'src/router.tsx': (
                "import Home from './pages/Home';\n"
                "import Dashboard from './pages/Dashboard';\n"
                "\n"
                "const router = createBrowserRouter([\n"
                '  { path: "/", element: <Home /> },\n'
                '  { path: "/dashboard", element: <Dashboard /> },\n'
                "]);\n"
            ),
        })
        issues = validate_route_definitions(['src/router.tsx'], project)
        assert issues == []

    def test_external_library_component_not_flagged(self):
        """Components from node_modules should not be deeply checked."""
        project = self._make_project({
            'src/App.tsx': (
                "import Layout from 'some-library';\n"
                "\n"
                '<Route path="/" element={<Layout />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert issues == []

    def test_nonexistent_route_file_skipped(self):
        issues = validate_route_definitions(['src/ghost.tsx'], tempfile.mkdtemp())
        assert issues == []

    # ----- Undefined component reference cases -----

    def test_component_not_imported(self):
        """Route references a component that is not imported."""
        project = self._make_project({
            'src/App.tsx': (
                "import Home from './pages/Home';\n"
                "\n"
                '<Route path="/" element={<Home />} />\n'
                '<Route path="/settings" element={<SettingsPage />} />\n'
            ),
            'src/pages/Home.tsx': 'export default function Home() { return null; }\n',
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert len(issues) == 1
        assert issues[0].category == 'route'
        assert issues[0].severity == 'error'
        assert 'SettingsPage' in issues[0].message
        assert 'not imported' in issues[0].message

    def test_component_imported_but_module_not_found(self):
        """Component is imported but the source module doesn't exist."""
        project = self._make_project({
            'src/App.tsx': (
                "import Missing from './pages/Missing';\n"
                "\n"
                '<Route path="/missing" element={<Missing />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert len(issues) == 1
        assert issues[0].category == 'route'
        assert issues[0].severity == 'error'
        assert 'cannot be resolved' in issues[0].message

    def test_component_imported_but_not_exported(self):
        """Component is imported but the source module doesn't export it."""
        project = self._make_project({
            'src/pages/Settings.tsx': (
                '// No exports at all\n'
                'function Settings() { return null; }\n'
            ),
            'src/App.tsx': (
                "import Settings from './pages/Settings';\n"
                "\n"
                '<Route path="/settings" element={<Settings />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert len(issues) == 1
        assert issues[0].category == 'route'
        assert issues[0].severity == 'error'
        assert 'not exported' in issues[0].message

    # ----- Duplicate route path cases -----

    def test_duplicate_route_paths(self):
        project = self._make_project({
            'src/pages/Home.tsx': 'export default function Home() { return null; }\n',
            'src/pages/Home2.tsx': 'export default function Home2() { return null; }\n',
            'src/App.tsx': (
                "import Home from './pages/Home';\n"
                "import Home2 from './pages/Home2';\n"
                "\n"
                '<Route path="/" element={<Home />} />\n'
                '<Route path="/" element={<Home2 />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert len(issues) == 1
        assert issues[0].category == 'route'
        assert issues[0].severity == 'error'
        assert 'Duplicate' in issues[0].message
        assert issues[0].suggested_fix is not None

    def test_duplicate_paths_in_create_browser_router(self):
        project = self._make_project({
            'src/pages/Home.tsx': 'export default function Home() { return null; }\n',
            'src/pages/Alt.tsx': 'export default function Alt() { return null; }\n',
            'src/router.tsx': (
                "import Home from './pages/Home';\n"
                "import Alt from './pages/Alt';\n"
                "\n"
                "const router = createBrowserRouter([\n"
                '  { path: "/home", element: <Home /> },\n'
                '  { path: "/home", element: <Alt /> },\n'
                "]);\n"
            ),
        })
        issues = validate_route_definitions(['src/router.tsx'], project)
        assert len(issues) == 1
        assert 'Duplicate' in issues[0].message

    # ----- Named export component cases -----

    def test_named_export_component_valid(self):
        project = self._make_project({
            'src/pages/Dashboard.tsx': 'export const Dashboard = () => null;\n',
            'src/App.tsx': (
                "import { Dashboard } from './pages/Dashboard';\n"
                "\n"
                '<Route path="/dashboard" element={<Dashboard />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert issues == []

    def test_named_export_component_missing(self):
        project = self._make_project({
            'src/pages/Dashboard.tsx': 'export const OtherThing = () => null;\n',
            'src/App.tsx': (
                "import { Dashboard } from './pages/Dashboard';\n"
                "\n"
                '<Route path="/dashboard" element={<Dashboard />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert len(issues) == 1
        assert 'not exported' in issues[0].message

    # ----- Multiple issues -----

    def test_multiple_issues_combined(self):
        """Multiple issues: undefined component + duplicate path."""
        project = self._make_project({
            'src/pages/Home.tsx': 'export default function Home() { return null; }\n',
            'src/App.tsx': (
                "import Home from './pages/Home';\n"
                "\n"
                '<Route path="/" element={<Home />} />\n'
                '<Route path="/" element={<Ghost />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        # Should have: 1 duplicate path + 1 undefined component
        assert len(issues) == 2
        categories = {i.message for i in issues}
        assert any('Duplicate' in m for m in categories)
        assert any('Ghost' in m for m in categories)

    # ----- Suggested fix present -----

    def test_suggested_fix_for_not_imported(self):
        project = self._make_project({
            'src/App.tsx': '<Route path="/x" element={<Foo />} />\n',
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert len(issues) == 1
        assert issues[0].suggested_fix is not None
        assert 'import' in issues[0].suggested_fix.lower()

    def test_suggested_fix_for_not_exported(self):
        project = self._make_project({
            'src/pages/Foo.tsx': 'const Foo = () => null;\n',
            'src/App.tsx': (
                "import Foo from './pages/Foo';\n"
                '<Route path="/foo" element={<Foo />} />\n'
            ),
        })
        issues = validate_route_definitions(['src/App.tsx'], project)
        assert len(issues) == 1
        assert issues[0].suggested_fix is not None
        assert 'export' in issues[0].suggested_fix.lower()
