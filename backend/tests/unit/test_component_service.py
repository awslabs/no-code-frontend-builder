# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Component discovery, including the single-file apps Kiro often generates."""

import component_service as cs
from state import AppState


def _components(tmp_path, **files):
    src = tmp_path / 'src'
    src.mkdir(exist_ok=True)
    for name, text in files.items():
        (src / name.replace('__', '/')).write_text(text)
    state = AppState()
    state.set_project('project', {'path': str(tmp_path)})
    result = cs.get_project_components('project', state)
    assert result is not None, 'the project path should exist'
    return result['components']


def _names(tmp_path, **files):
    return [c['name'] for c in _components(tmp_path, **files)]


# --- existing behaviour, pinned so widening cannot silently drop it ---------

def test_exported_function_and_const_components_are_found(tmp_path):
    assert _names(tmp_path, **{'Card.tsx': '''
export function Card() { return <div /> }
export const Badge = () => <span />
export default function Panel() { return <div /> }
'''}) == ['Badge', 'Card', 'Panel']


def test_named_export_list_is_found(tmp_path):
    assert _names(tmp_path, **{'ui.tsx': '''
function Chip() { return <i /> }
export { Chip as Tag }
'''}) == ['Chip', 'Tag']


def test_app_and_other_scaffolding_names_are_skipped(tmp_path):
    assert _names(tmp_path, **{'App.tsx': '''
export default function App() { return <div /> }
export function Router() { return <div /> }
'''}) == []


# --- single-file apps: components declared but never exported --------------

def test_unexported_function_components_in_a_single_file_app_are_found(tmp_path):
    # The shape Kiro generates: every page lives inside App.tsx and only App
    # is exported, so requiring `export` discovered nothing at all.
    assert _names(tmp_path, **{'App.tsx': '''
function DashboardPage({ batches }) { return <div /> }
function InventoryPage({ query }) { return <div /> }
function PageHeader({ title }) { return <h1>{title}</h1> }
export default function App() { return <DashboardPage batches={[]} /> }
'''}) == ['DashboardPage', 'InventoryPage', 'PageHeader']


def test_unexported_arrow_components_are_found(tmp_path):
    assert _names(tmp_path, **{'App.tsx': '''
const StatCard = ({ label }) => <div>{label}</div>
const AsyncThing = async () => <div />
'''}) == ['AsyncThing', 'StatCard']


def test_unexported_non_function_constants_are_not_components(tmp_path):
    # A local lookup table is not a screen; only function-shaped declarations
    # qualify when there is no `export` to vouch for them.
    assert _names(tmp_path, **{'App.tsx': '''
const Colors = { primary: '#fff' }
const Limit = 25
function RealOne() { return <div /> }
'''}) == ['RealOne']


def test_all_caps_names_are_not_components(tmp_path):
    # `const PAGE = 20` is a constant; PascalCase matching alone accepted it.
    assert _names(tmp_path, **{'App.tsx': '''
const PAGE = 20
const SIZE = 10
function Row() { return <tr /> }
'''}) == ['Row']


def test_a_declaration_reported_once_even_if_also_exported(tmp_path):
    assert _names(tmp_path, **{'App.tsx': '''
export function Card() { return <div /> }
'''}) == ['Card']


def test_file_is_reported_relative_to_the_project(tmp_path):
    comps = _components(tmp_path, **{'App.tsx': 'function Row() { return <tr /> }\n'})
    assert comps == [{'name': 'Row', 'file': 'src/App.tsx'}]
