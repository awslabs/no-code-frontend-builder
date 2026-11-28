# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Generated apps are dual-theme: the dark class on <html> is the contract."""

from pathlib import Path

from kiro_integration import set_initial_color_scheme

TEMPLATE = Path(__file__).resolve().parents[3] / 'template' / 'frontend-template'
PROMPT = Path(__file__).resolve().parents[3] / 'prompt' / 'kiro_build.txt'


def _project(tmp_path, html='<!doctype html>\n<html lang="en">\n<body></body>\n</html>\n'):
    (tmp_path / 'index.html').write_text(html)
    return tmp_path


def test_dark_default_puts_the_class_on_html(tmp_path):
    set_initial_color_scheme(_project(tmp_path), 'dark')
    assert '<html lang="en" class="dark">' in (tmp_path / 'index.html').read_text()


def test_light_default_leaves_html_without_the_class(tmp_path):
    set_initial_color_scheme(_project(tmp_path), 'light')
    assert '<html lang="en">' in (tmp_path / 'index.html').read_text()
    assert 'class=' not in (tmp_path / 'index.html').read_text()


def test_existing_class_is_replaced_not_duplicated(tmp_path):
    set_initial_color_scheme(_project(tmp_path, '<html class="dark" lang="en"></html>'), 'light')
    assert (tmp_path / 'index.html').read_text() == '<html lang="en"></html>'
    set_initial_color_scheme(tmp_path, 'dark')
    assert (tmp_path / 'index.html').read_text() == '<html lang="en" class="dark"></html>'


def test_missing_index_is_ignored(tmp_path):
    set_initial_color_scheme(tmp_path, 'dark')  # no exception


def test_template_ships_the_contract():
    css = (TEMPLATE / 'src' / 'index.css').read_text()
    assert ':root {' in css and '.dark {' in css
    for token in ('--background', '--foreground', '--surface', '--border', '--primary'):
        assert css.count(token + ':') == 2, f'{token} needs a light and a dark value'
    hook = (TEMPLATE / 'src' / 'hooks' / 'useColorScheme.ts').read_text()
    assert 'MutationObserver' in hook and "classList.contains('dark')" in hook
    assert 'class="dark"' not in (TEMPLATE / 'index.html').read_text(), 'template defaults to light'


def test_prompt_states_the_contract_for_every_library():
    prompt = PROMPT.read_text()
    assert 'MUST support both light and dark' in prompt
    assert 'useColorScheme()' in prompt
    assert '@custom-variant dark' in prompt
    for lib_hint in ('palette.mode to scheme', 'theme.darkAlgorithm : theme.defaultAlgorithm', 'applyMode(scheme'):
        assert lib_hint in prompt, lib_hint
    assert 'Generate the application in {theme_mode} mode' not in prompt
