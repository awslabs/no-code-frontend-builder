# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""AST route discovery: nested URLs without changing the flat response schema."""

import json

import pytest

import route_parser_service as rps
from state import AppState


@pytest.fixture(autouse=True)
def _fresh_route_cache():
    rps.clear_route_cache()
    yield
    rps.clear_route_cache()


def _routes(tmp_path, source):
    src = tmp_path / 'src'
    src.mkdir(exist_ok=True)
    (src / 'App.tsx').write_text(source)
    state = AppState()
    state.set_project('project', {'path': str(tmp_path)})
    return rps.get_project_routes('project', state)['routes']


def test_nested_relative_index_pathless_and_absolute_routes(tmp_path):
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route element={<Shell />}>
    <Route index element={<Home />} />
    <Route path="admin" element={<AdminLayout />}>
      <Route index element={<Dashboard />} />
      <Route element={<AuthLayout />}>
        <Route path="users" element={<UsersLayout />}>
          <Route index={true} element={<Users />} />
          <Route path={":id"} element={<UserLayout />}>
            <Route path="edit" element={<UserEdit />} />
          </Route>
        </Route>
      </Route>
      <Route path="/admin/settings" element={<Settings />} />
    </Route>
    <Route path="about" element={<About />} />
  </Route>
</Routes>;
''')
    assert [(r['path'], r['component']) for r in routes] == [
        ('/', 'Home'),
        ('/about', 'About'),
        ('/admin', 'Dashboard'),
        ('/admin/settings', 'Settings'),
        ('/admin/users', 'Users'),
        ('/admin/users/:id', 'UserLayout'),
        ('/admin/users/:id/edit', 'UserEdit'),
    ]
    assert all(set(route) == {'path', 'component', 'label', 'redirect', 'sample'} for route in routes)
    assert routes[0]['label'] == 'Home'


def test_pathless_layout_does_not_invent_a_root_route(tmp_path):
    routes = _routes(tmp_path, '''
const App = () => <Routes><Route element={<Layout />}>
  <><Route path="orders"><Route path="" element={<Orders />} /></Route></>
</Route></Routes>;
''')
    assert [(r['path'], r['component']) for r in routes] == [('/orders', 'Orders')]


def test_attributes_are_bound_to_their_own_route_node(tmp_path):
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/no-component" />
  <Route element={<Next />} path="/next" />
  <Route path={"/reports"} handle={{text: "element={<Decoy/>}"}}
    element={<Reports title="x > y" />} />
</Routes>;
''')
    assert {r['path']: r['component'] for r in routes} == {
        '/no-component': None, '/next': 'Next', '/reports': 'Reports',
    }


@pytest.mark.parametrize('source', [
    """const example = '<Route path="/fake" element={<Fake />} />';""",
    'const example = `<Route path="/fake" element={<Fake />} />`;',
    'const example = `x${<Route path="/fake" element={<Fake />} />}`;',
    '// <Route path="/fake" element={<Fake />} />',
    '/* <Route path="/fake" element={<Fake />} /> */',
])
def test_strings_comments_and_templates_are_not_routes(tmp_path, source):
    assert _routes(tmp_path, source) == []


def test_dynamic_parent_and_spreads_do_not_fabricate_child_paths(tmp_path):
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path={prefix}><Route path="child" element={<Wrong />} /></Route>
  <Route path="/spread" {...props}><Route index element={<Wrong />} /></Route>
  <Route path="/known">
    <Route path={getPath()}><Route path="child" element={<Wrong />} /></Route>
    <Route path="/outside" element={<Wrong />} />
    <Route path="ok" Component={Known} />
  </Route>
</Routes>;
''')
    assert [(r['path'], r['component']) for r in routes] == [
        ('/known', None), ('/known/ok', 'Known'),
    ]


def test_invalid_source_fails_closed(tmp_path):
    assert _routes(tmp_path, 'const App = () => <Route path="/broken"') == []


def test_missing_parser_has_no_regex_fallback(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise rps.ParserUnavailable()
    monkeypatch.setattr(rps, 'parse_routes_batch', unavailable)
    assert _routes(tmp_path, 'const App = () => <Route path="/fake" />;') == []


def test_jsx_files_and_excluded_linked_files(tmp_path):
    _routes(tmp_path, 'const App = () => <Route path="/" element={<Home />} />;')
    src = tmp_path / 'src'
    (src / 'Other.jsx').write_text('const Other = () => <Route path="other" element={<Other />} />;')
    external = tmp_path / 'outside.tsx'
    external.write_text('const External = () => <Route path="/excluded" />;')
    (src / 'Alias.tsx').symlink_to(external)
    state = AppState()
    state.set_project('project', {'path': str(tmp_path)})
    assert [r['path'] for r in rps.get_project_routes('project', state)['routes']] == ['/', '/other']


# ---------------------------------------------------------------------------
# Batching and caching (review regression: one Node process per source file)
# ---------------------------------------------------------------------------

def _project(tmp_path, files):
    src = tmp_path / 'src'
    src.mkdir(exist_ok=True)
    for name, text in files.items():
        (src / name).write_text(text)
    state = AppState()
    state.set_project('project', {'path': str(tmp_path)})
    return state


@pytest.fixture
def parser_runs(monkeypatch):
    import trusted_source_parser
    calls = []
    real_run = trusted_source_parser.subprocess.run

    def counting_run(*args, **kwargs):
        calls.append(args[0])
        return real_run(*args, **kwargs)

    monkeypatch.setattr(trusted_source_parser.subprocess, 'run', counting_run)
    return calls


def test_many_files_parse_in_one_process_and_warm_calls_parse_none(tmp_path, parser_runs):
    import time
    files = {f'Widget{i}.tsx': f'export const Widget{i} = () => <p>{i}</p>;' for i in range(100)}
    files['App.tsx'] = 'const App = () => <Route path="/" element={<Home />} />;'
    state = _project(tmp_path, files)

    started = time.monotonic()
    cold = rps.get_project_routes('project', state)['routes']
    cold_elapsed = time.monotonic() - started
    assert [r['path'] for r in cold] == ['/']
    assert len(parser_runs) == 1, 'all 101 files must share one parser process'

    started = time.monotonic()
    warm = rps.get_project_routes('project', state)['routes']
    warm_elapsed = time.monotonic() - started
    assert warm == cold
    assert len(parser_runs) == 1, 'unchanged files must not be reparsed'
    # Per-file launches took 5-8 s for this fixture; one launch is well under.
    assert cold_elapsed < 3, cold_elapsed
    assert warm_elapsed < 0.5, warm_elapsed


def test_a_syntax_error_does_not_hide_other_files(tmp_path, parser_runs):
    state = _project(tmp_path, {
        'App.tsx': 'const App = () => <Route path="/ok" element={<Ok />} />;',
        'Broken.tsx': 'const Broken = () => <Route path="/broken"',
    })
    assert [r['path'] for r in rps.get_project_routes('project', state)['routes']] == ['/ok']
    assert len(parser_runs) == 1


def test_cache_follows_edits_additions_and_deletions(tmp_path, parser_runs):
    state = _project(tmp_path, {'App.tsx': 'const A = () => <Route path="/one" />;'})
    src = tmp_path / 'src'
    def paths():
        return [r['path'] for r in rps.get_project_routes('project', state)['routes']]
    assert paths() == ['/one']

    (src / 'App.tsx').write_text('const A = () => <Route path="/two" />;')
    assert paths() == ['/two']
    (src / 'Extra.tsx').write_text('const B = () => <Route path="/extra" />;')
    assert paths() == ['/extra', '/two']
    (src / 'Extra.tsx').unlink()
    assert paths() == ['/two']
    # Only the changed/new content was parsed each time; the rest hit the cache.
    assert len(parser_runs) == 3


def test_cache_is_invalidated_by_a_parser_change(tmp_path, parser_runs, monkeypatch):
    state = _project(tmp_path, {'App.tsx': 'const A = () => <Route path="/" />;'})
    rps.get_project_routes('project', state)
    monkeypatch.setattr(rps, 'parser_revision', lambda: ('new-parser',))
    rps.get_project_routes('project', state)
    assert len(parser_runs) == 2


def test_parser_failure_is_not_cached_as_no_routes(tmp_path, monkeypatch):
    state = _project(tmp_path, {'App.tsx': 'const A = () => <Route path="/later" />;'})
    real = rps.parse_routes_batch

    def unavailable(*args, **kwargs):
        raise rps.ParserUnavailable()

    monkeypatch.setattr(rps, 'parse_routes_batch', unavailable)
    assert rps.get_project_routes('project', state)['routes'] == []
    monkeypatch.setattr(rps, 'parse_routes_batch', real)
    assert [r['path'] for r in rps.get_project_routes('project', state)['routes']] == ['/later']


def test_identical_content_in_two_projects_resolves_independently(tmp_path):
    first, second = tmp_path / 'a', tmp_path / 'b'
    first.mkdir()
    second.mkdir()
    shared = 'const A = () => <Route path="/shared" />;'
    for root, extra in ((first, '/only-a'), (second, '/only-b')):
        (root / 'src').mkdir()
        (root / 'src' / 'App.tsx').write_text(shared)
        (root / 'src' / 'More.tsx').write_text(f'const M = () => <Route path="{extra}" />;')
    state = AppState()
    state.set_project('a', {'path': str(first)})
    state.set_project('b', {'path': str(second)})
    assert [r['path'] for r in rps.get_project_routes('a', state)['routes']] == ['/only-a', '/shared']
    assert [r['path'] for r in rps.get_project_routes('b', state)['routes']] == ['/only-b', '/shared']


def test_large_projects_are_split_into_bounded_batches(monkeypatch):
    import trusted_source_parser as tsp
    seen = []

    def fake_run(request, timeout):
        seen.append(len(request['sources']))
        return {'ok': True, 'results': [{'ok': True, 'routes': []} for _ in request['sources']]}

    monkeypatch.setattr(tsp, '_run', fake_run)
    monkeypatch.setattr(tsp, 'MAX_BATCH_FILES', 3)
    assert tsp.parse_routes_batch(['x'] * 7) == [[]] * 7
    assert seen == [3, 3, 1]


# ---------------------------------------------------------------------------
# Redirect routes
#
# A catch-all that renders <Navigate> has no page of its own: visiting it
# bounces elsewhere. It must still appear in the route list, because
# match_route needs it to resolve links to unknown paths, but consumers that
# draw screens must be able to tell it apart.
# ---------------------------------------------------------------------------

def test_catch_all_rendering_navigate_is_flagged_as_a_redirect(tmp_path):
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/" element={<Dashboard />} />
  <Route path="*" element={<Navigate to="/" replace />} />
</Routes>
''')
    by_path = {r['path']: r for r in routes}
    assert by_path['/*']['redirect'] is True
    assert by_path['/']['redirect'] is False


def test_redirect_flag_is_not_limited_to_catch_alls(tmp_path):
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/new" element={<New />} />
  <Route path="/old" element={<Navigate to="/new" replace />} />
</Routes>
''')
    by_path = {r['path']: r for r in routes}
    assert by_path['/old']['redirect'] is True
    assert by_path['/new']['redirect'] is False


def test_react_router_v5_redirect_component_is_flagged(tmp_path):
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/" element={<Home />} />
  <Route path="*" element={<Redirect to="/" />} />
</Routes>
''')
    assert {r['path']: r['redirect'] for r in routes} == {'/': False, '/*': True}


def test_redirect_routes_stay_available_for_link_matching(tmp_path):
    # Dropping the catch-all would make every link to an unknown path report
    # as unresolvable, which is worse than the duplicate screen it caused.
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/" element={<Home />} />
  <Route path="*" element={<Navigate to="/" replace />} />
</Routes>
''')
    assert rps.match_route('/no-such-page', routes) == '/*'


def test_navigation_map_omits_redirect_routes_as_screens(tmp_path):
    # The screen flow draws one node per entry in 'routes'. A redirect has no
    # screen, so including it drew a second, blank copy of the page it points at.
    src = tmp_path / 'src'
    src.mkdir(exist_ok=True)
    (src / 'App.tsx').write_text('''
const App = () => <Routes>
  <Route path="/" element={<Dashboard />} />
  <Route path="/orders" element={<Orders />} />
  <Route path="*" element={<Navigate to="/" replace />} />
</Routes>
''')
    state = AppState()
    state.set_project('project', {'path': str(tmp_path)})
    nav = rps.get_navigation_map('project', state)
    assert [r['path'] for r in nav['routes']] == ['/', '/orders']


def test_navigation_map_still_resolves_links_through_a_redirect(tmp_path):
    # Edge resolution must see the catch-all even though it is not drawn, or a
    # link to an unknown path would be counted as unresolvable.
    src = tmp_path / 'src'
    src.mkdir(exist_ok=True)
    (src / 'App.tsx').write_text('''
const App = () => <Routes>
  <Route path="/" element={<Home />} />
  <Route path="*" element={<Navigate to="/" replace />} />
</Routes>
''')
    (src / 'Home.tsx').write_text('''
export function Home() { return <Link to="/gone">gone</Link> }
''')
    state = AppState()
    state.set_project('project', {'path': str(tmp_path)})
    nav = rps.get_navigation_map('project', state)
    assert nav['unresolved'] == 0, 'the catch-all should still absorb unknown targets'


# --- link-target extraction: bounded regex work --------------------------------

def test_unclosed_brace_in_link_target_is_linear(monkeypatch):
    """Regression: `\\{\\s*(...|([^}]*))\\s*\\}` let three
    quantifiers share the same whitespace, so `<Link to={` + N spaces with no
    closing brace backtracked ~8x per doubling (1.8 s at 1,600 chars, hours at
    20,000). The braced form is now a single bounded capture."""
    import time
    match = rps._LINK_TAG_RE.search('<Link to={' + ' ' * 25_600 + '>x')
    assert match is not None
    attrs = match.group(2)
    started = time.perf_counter()
    rps._TO_ATTR_RE.search(attrs)
    assert time.perf_counter() - started < 0.05
    # The length bound also stops a never-closed brace from matching at all.
    assert rps._TO_ATTR_RE.search('to={' + 'a' * 2_001 + '}') is None


@pytest.mark.parametrize('attr, expected', [
    ('to="/a"', '/a'),
    ("to='/b'", '/b'),
    ('to={"/c"}', '/c'),
    ("to={'/d'}", '/d'),
    ('to={`/e`}', '/e'),
    ('to={ "/f" }', '/f'),              # whitespace inside the braces
    ('to={`/x/${id}`}', '/x/${id}'),   # interpolation survives for _TEMPLATE_EXPR_RE
    ('href="/g"', '/g'),
    ('to={path}', None),               # bare expression -> dynamic
    ('to={buildPath(id)}', None),
])
def test_link_target_forms_still_resolve(attr, expected):
    match = rps._TO_ATTR_RE.search(attr)
    assert match is not None
    assert rps._link_target(match) == expected


def test_oversized_source_files_are_skipped_by_edge_extraction(tmp_path):
    src = tmp_path / 'src'
    src.mkdir()
    (src / 'App.tsx').write_text('''
const App = () => <Routes>
  <Route path="/" element={<Home />} />
  <Route path="/about" element={<About />} />
</Routes>
''')
    (src / 'Home.tsx').write_text('const Home = () => <Link to="/about">About</Link>')
    huge = src / 'Huge.tsx'
    huge.write_text('const Huge = () => <Link to="/about">x</Link>' + ' ' * (rps.MAX_SOURCE_BYTES + 1))
    state = AppState()
    state.set_project('project', {'path': str(tmp_path)})

    nav = rps.get_navigation_map('project', state)

    edges = {(e['from'], e['to']) for e in nav['edges']}
    assert ('/', '/about') in edges  # the normal file still contributes


# --- sample paths for parameterised routes -----------------------------------
#
# Capture-all and the deck visit every page, but a route like /patients/:patientId
# renders nothing without an id. The project's own demo data (data/*.json, one
# table per entity, every row with an id) supplies one: the param name or the
# preceding static segment names the entity, the first row's id fills the slot.

def _write_data(tmp_path, name, rows):
    data = tmp_path / 'data'
    data.mkdir(exist_ok=True)
    (data / f'{name}.json').write_text(json.dumps(rows))


def test_sample_path_fills_a_param_from_the_matching_data_table(tmp_path):
    _write_data(tmp_path, 'patients', [{'id': 'pt-001', 'firstName': 'Olivia'}, {'id': 'pt-002'}])
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/patients" element={<Patients />} />
  <Route path="/patients/:patientId" element={<Patient />} />
</Routes>
''')
    by_path = {r['path']: r for r in routes}
    assert by_path['/patients/:patientId']['sample'] == '/patients/pt-001'
    # Concrete routes have no sample: there is nothing to fill.
    assert 'sample' not in by_path['/patients'] or by_path['/patients']['sample'] is None


def test_sample_path_uses_the_preceding_segment_when_the_param_is_just_id(tmp_path):
    _write_data(tmp_path, 'customers', [{'id': 42, 'name': 'Acme'}])
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/customers/:id" element={<Customer />} />
</Routes>
''')
    assert routes[0]['sample'] == '/customers/42'


def test_sample_path_matches_kebab_and_singular_table_names(tmp_path):
    # 'productId' -> product -> products.json; 'orderEventId' -> order-events.json
    _write_data(tmp_path, 'products', [{'id': 'sku-1'}])
    _write_data(tmp_path, 'order-events', [{'id': 'ev-9'}])
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/products/:productId/edit" element={<Edit />} />
  <Route path="/events/:orderEventId" element={<Ev />} />
</Routes>
''')
    by_path = {r['path']: r for r in routes}
    assert by_path['/products/:productId/edit']['sample'] == '/products/sku-1/edit'
    assert by_path['/events/:orderEventId']['sample'] == '/events/ev-9'


def test_sample_path_is_none_when_no_table_can_supply_the_param(tmp_path):
    _write_data(tmp_path, 'unrelated', [{'id': 'x'}])
    routes = _routes(tmp_path, '''
const App = () => <Routes>
  <Route path="/watch/:videoId" element={<Watch />} />
  <Route path="/files/*" element={<Files />} />
</Routes>
''')
    by_path = {r['path']: r for r in routes}
    assert by_path['/watch/:videoId']['sample'] is None
    # A prefix splat is not a param and never gets a sample.
    assert by_path['/files/*']['sample'] is None


def test_sample_path_skips_rows_without_a_usable_id_and_rejects_unsafe_values(tmp_path):
    _write_data(tmp_path, 'posts', [{'title': 'no id'}, {'id': ''}, {'id': 'a/b?c'}, {'id': 'post-7'}])
    routes = _routes(tmp_path, '''
const App = () => <Routes><Route path="/posts/:postId" element={<Post />} /></Routes>
''')
    assert routes[0]['sample'] == '/posts/post-7'


def test_sample_path_survives_a_broken_data_file(tmp_path):
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'items.json').write_text('{not json')
    routes = _routes(tmp_path, '''
const App = () => <Routes><Route path="/items/:itemId" element={<Item />} /></Routes>
''')
    assert routes[0]['sample'] is None
