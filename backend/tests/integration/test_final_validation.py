# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Final validation tests for Design System Theme Follow-Through feature.

Covers:
  10.1 End-to-end build test (MUI + brand colors + light mode)
  10.2 End-to-end chat test (Chakra project with brand colors)
  10.3 Backward compatibility test (missing metadata fields)
  10.4 Regression test (existing integration tests pass — handled by running the full suite)
"""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

# Ensure backend/ is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from kiro_integration import _format_brand_colors, _get_chat_context_prefix, load_prompt
from process_manager import _infer_component_lib
from state import AppState


# ---------------------------------------------------------------------------
# 10.1 End-to-end build test
# ---------------------------------------------------------------------------
class TestEndToEndBuild:
    """Verify that a build with component_lib='mui', brand_colors set, and
    theme_mode='light' produces a prompt with the correct MUI-specific content
    and does NOT contain Tailwind syntax."""

    @pytest.fixture
    def mui_brand_colors(self):
        return {'primary': '#1976d2', 'secondary': '#dc004e', 'accent': '#ff9800'}

    def test_brand_colors_contain_mui_syntax(self, mui_brand_colors):
        """Req 1.3: MUI brand colors use createTheme/palette syntax."""
        result = _format_brand_colors(mui_brand_colors, 'mui')
        assert 'createTheme' in result
        assert 'palette' in result
        assert '#1976d2' in result

    def test_brand_colors_no_tailwind_for_mui(self, mui_brand_colors):
        """Req 1.7: MUI brand colors do NOT contain Tailwind syntax."""
        result = _format_brand_colors(mui_brand_colors, 'mui')
        assert 'bg-[' not in result
        assert 'text-[' not in result
        assert 'from-[' not in result

    def test_build_prompt_contains_theme_mode(self):
        """Req 3.3: Build prompt states the default colour scheme and the dual-theme contract."""
        prompt_template = load_prompt('kiro_build')
        # Format with light mode
        prompt = prompt_template.format(
            requirements='Test app',
            component_lib='mui',
            build_scope='ui-only',
            build_scope_instructions='',
            brand_colors_instructions=_format_brand_colors(
                {'primary': '#1976d2', 'secondary': '#dc004e', 'accent': '#ff9800'}, 'mui'
            ),
            theme_mode='light',
        )
        assert 'COLOR SCHEME: light by default' in prompt
        assert 'MUST support both light and dark' in prompt

    def test_build_prompt_contains_mui_theme_setup(self):
        """Req 2.2: Build prompt includes THEME SETUP for MUI."""
        prompt_template = load_prompt('kiro_build')
        prompt = prompt_template.format(
            requirements='Test app',
            component_lib='mui',
            build_scope='ui-only',
            build_scope_instructions='',
            brand_colors_instructions=_format_brand_colors({}, 'mui'),
            theme_mode='light',
        )
        assert 'THEME SETUP' in prompt
        assert 'createTheme()' in prompt
        assert 'ThemeProvider' in prompt

    def test_build_prompt_contains_library_guidance_for_mui(self):
        """Req 5.2: Build prompt includes library-specific guidance for MUI."""
        prompt_template = load_prompt('kiro_build')
        prompt = prompt_template.format(
            requirements='Test app',
            component_lib='mui',
            build_scope='ui-only',
            build_scope_instructions='',
            brand_colors_instructions='',
            theme_mode='dark',
        )
        assert 'MUI' in prompt or 'mui' in prompt
        assert 'ThemeProvider' in prompt or 'createTheme' in prompt
        assert 'palette' in prompt

    def test_full_mui_build_prompt_no_tailwind_syntax(self):
        """Combined check: full MUI prompt has no Tailwind arbitrary-value syntax."""
        prompt_template = load_prompt('kiro_build')
        brand_instructions = _format_brand_colors(
            {'primary': '#1976d2', 'secondary': '#dc004e', 'accent': '#ff9800'}, 'mui'
        )
        prompt = prompt_template.format(
            requirements='Build a dashboard',
            component_lib='mui',
            build_scope='ui-only',
            build_scope_instructions='',
            brand_colors_instructions=brand_instructions,
            theme_mode='light',
        )
        # The brand_colors_instructions section should not have Tailwind syntax
        assert 'bg-[#1976d2]' not in prompt
        assert 'text-[#1976d2]' not in prompt


# ---------------------------------------------------------------------------
# 10.2 End-to-end chat test
# ---------------------------------------------------------------------------
class TestEndToEndChat:
    """Verify that chatting with a Chakra project injects the correct
    design system context prefix."""

    @pytest.fixture
    def chakra_project(self, tmp_path, monkeypatch):
        import kiro_integration
        import project_files
        for module in (project_files, kiro_integration):
            monkeypatch.setattr(module, 'PROJECTS_DIR', tmp_path)
        (tmp_path / 'test-chakra').mkdir()
        return {
            'id': 'test-chakra',
            'name': 'Test Chakra',
            'path': str(tmp_path / 'test-chakra'),
            'status': 'built',
            'component_lib': 'chakra',
            'theme_mode': 'dark',
            'brand_colors': {'primary': '#805ad5', 'secondary': '#d53f8c', 'accent': '#38b2ac'},
            'has_conversation': True,
        }

    def test_chat_context_contains_design_system_header(self, chakra_project):
        """Req 4.1: Chat context includes [CONTEXT: Design System]."""
        prefix = _get_chat_context_prefix(chakra_project)
        assert '[CONTEXT: Design System]' in prefix

    def test_chat_context_contains_chakra_lib(self, chakra_project):
        """Req 4.2: Chat context includes chakra as the component library."""
        prefix = _get_chat_context_prefix(chakra_project)
        assert 'chakra' in prefix

    def test_chat_context_contains_chakra_brand_colors(self, chakra_project):
        """Req 4.3: Chat context includes brand colors in Chakra syntax."""
        prefix = _get_chat_context_prefix(chakra_project)
        assert 'extendTheme' in prefix
        assert '#805ad5' in prefix
        assert 'Do NOT use Tailwind' in prefix

    def test_chat_context_contains_do_not_switch(self, chakra_project):
        """Req 4.6: Chat context includes 'Do NOT switch' directive."""
        prefix = _get_chat_context_prefix(chakra_project)
        assert 'Do NOT switch' in prefix

    def test_chat_message_gets_context_injected(self, chakra_project, tmp_path):
        """Verify chat_with_project injects the design system context into the message."""
        app_state = AppState()
        app_state.set_project('test-chakra', chakra_project)

        captured_messages = []

        def mock_run_kiro_stream(prompt, cwd, app_state_arg=None, resume=False, **kwargs):
            captured_messages.append(prompt)
            yield 'data: {"status": "complete"}\n\n'

        with patch('kiro_integration.run_kiro_stream', side_effect=mock_run_kiro_stream), \
             patch('kiro_integration.PROJECTS_DIR', tmp_path), \
             patch('snapshot_service.create_version', return_value={'version': 1, 'kind': 'edit'}):

            from kiro_integration import chat_with_project
            result = chat_with_project('test-chakra', {'message': 'Add a navbar'}, app_state)

            if callable(result):
                # Consume the generator
                for _ in result():
                    pass

            assert len(captured_messages) == 1
            msg = captured_messages[0]
            assert '[CONTEXT: Design System]' in msg
            assert 'chakra' in msg
            assert 'Do NOT switch' in msg
            assert 'Add a navbar' in msg


# ---------------------------------------------------------------------------
# 10.3 Backward compatibility test
# ---------------------------------------------------------------------------
class TestBackwardCompatibility:
    """Verify that projects with missing component_lib, brand_colors, or
    theme_mode in metadata work without errors using defaults."""

    def test_empty_project_metadata_defaults(self, tmp_path):
        """Req 7.1, 7.2, 7.3: Missing fields use safe defaults."""
        project = {'id': 'old-project', 'path': str(tmp_path), 'status': 'built'}
        prefix = _get_chat_context_prefix(project)
        # Should default to cloudscape and dark
        assert 'cloudscape' in prefix
        assert 'dark' in prefix
        assert '[CONTEXT: Design System]' in prefix

    def test_missing_brand_colors_omits_color_instructions(self):
        """Req 7.4: Missing brand_colors omits color instructions."""
        project = {'id': 'old-project', 'component_lib': 'mui', 'theme_mode': 'light'}
        prefix = _get_chat_context_prefix(project)
        # Should NOT contain brand color formatting since brand_colors is absent
        assert 'createTheme' not in prefix
        assert 'extendTheme' not in prefix
        # But should still have the library context
        assert 'mui' in prefix.lower() or 'MUI' in prefix

    def test_missing_component_lib_defaults_to_cloudscape(self):
        """Req 7.3: Missing component_lib defaults to cloudscape."""
        project = {'id': 'old-project', 'theme_mode': 'dark'}
        prefix = _get_chat_context_prefix(project)
        assert 'cloudscape' in prefix

    def test_missing_theme_mode_defaults_to_dark(self):
        """Req 7.2: Missing theme_mode defaults to dark."""
        project = {'id': 'old-project', 'component_lib': 'shadcn'}
        prefix = _get_chat_context_prefix(project)
        assert 'dark' in prefix

    def test_format_brand_colors_with_none(self):
        """Req 7.1: _format_brand_colors handles None gracefully."""
        result = _format_brand_colors(None, 'mui')
        assert 'violet' in result.lower() or 'purple' in result.lower()

    def test_format_brand_colors_with_empty_dict(self):
        """_format_brand_colors handles empty dict gracefully."""
        result = _format_brand_colors({}, 'chakra')
        assert 'violet' in result.lower() or 'purple' in result.lower()

    def test_infer_component_lib_nonexistent_path(self):
        """Req 7.6: _infer_component_lib returns cloudscape for missing path."""
        result = _infer_component_lib(Path('/nonexistent/path'))
        assert result == 'cloudscape'

    def test_infer_component_lib_with_mui(self):
        """Req 7.5: _infer_component_lib detects MUI from package.json."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pkg = {'dependencies': {'@mui/material': '^5.0.0', 'react': '^18.0.0'}}
            Path(tmpdir, 'package.json').write_text(json.dumps(pkg))
            result = _infer_component_lib(Path(tmpdir))
            assert result == 'mui'

    def test_infer_component_lib_with_chakra(self):
        """Req 7.5: _infer_component_lib detects Chakra from package.json."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pkg = {'dependencies': {'@chakra-ui/react': '^2.0.0'}}
            Path(tmpdir, 'package.json').write_text(json.dumps(pkg))
            result = _infer_component_lib(Path(tmpdir))
            assert result == 'chakra'

    def test_chat_with_legacy_project_no_errors(self, tmp_path):
        """Req 7.1-7.4: chat_with_project works for a legacy project with no
        component_lib, brand_colors, or theme_mode."""
        app_state = AppState()
        # Minimal legacy project — no component_lib, brand_colors, or theme_mode
        app_state.set_project('legacy-proj', {
            'id': 'legacy-proj',
            'path': str(tmp_path),
            'status': 'built',
            'has_conversation': False,
        })

        captured_messages = []

        def mock_run_kiro_stream(prompt, cwd, app_state_arg=None, resume=False, **kwargs):
            captured_messages.append(prompt)
            yield 'data: {"status": "complete"}\n\n'

        with patch('kiro_integration.run_kiro_stream', side_effect=mock_run_kiro_stream), \
             patch('kiro_integration.PROJECTS_DIR', tmp_path), \
             patch('snapshot_service.create_version', return_value={'version': 1, 'kind': 'edit'}):

            from kiro_integration import chat_with_project
            result = chat_with_project('legacy-proj', {'message': 'Fix the header'}, app_state)

            if callable(result):
                for _ in result():
                    pass

            assert len(captured_messages) == 1
            msg = captured_messages[0]
            # Should use defaults without errors
            assert '[CONTEXT: Design System]' in msg
            assert 'cloudscape' in msg
            assert 'dark' in msg
            assert 'Fix the header' in msg
