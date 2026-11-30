# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Parse React Router route definitions — and the links between them — from a project's source.

Routes come from ``<Route path=... element={<Comp/>}>``. Edges (for the screen
flow map) come from static analysis only: ``<Link to>``, ``<NavLink to>``,
``navigate('/x')`` and ``<a href="/x">``; template literals are reduced to
their static prefix (``/orders/${id}`` → ``/orders/:param``). Anything dynamic
is counted as unresolved rather than guessed.
"""

import hashlib
import json
import re
import threading
from collections import OrderedDict
from pathlib import Path

from config import logger
from screenshot_service import route_thumbnails
from trusted_source_parser import MAX_SOURCE_BYTES, ParserUnavailable, parse_routes_batch, parser_revision
from validation import validate_unlinked_project_path
from project_files import authorized_project_root

# Parsed routes keyed by (parser revision, SHA-256 of the file's bytes). Keying
# on content rather than path or mtime means edits, renames, additions and
# deletions can never serve a stale answer, and identical content in two
# projects is still parsed correctly. Only successful parses are stored:
# a parser/runtime failure is retried on the next request.
_ROUTE_CACHE_LIMIT = 4096
_route_cache: OrderedDict = OrderedDict()
_route_cache_lock = threading.Lock()

# Elements that navigate instead of rendering a screen: react-router v6's
# <Navigate> and v5's <Redirect>. A route rendering one of these has no page of
# its own — visiting it bounces somewhere else — so anything that draws or
# photographs screens must skip it, or a catch-all redirect to "/" shows up as a
# second copy of the home page. The route is still reported, because
# match_route() needs it to resolve links that point at unknown paths.
_REDIRECT_COMPONENTS = frozenset({'Navigate', 'Redirect'})


def clear_route_cache():
    with _route_cache_lock:
        _route_cache.clear()


def _label(route_path: str) -> str:
    return route_path.strip('/').replace('-', ' ').replace('/', ' › ').title() or 'Home'


def _read_source(path: Path) -> str | None:
    try:
        with path.open('rb') as source:
            raw = source.read(MAX_SOURCE_BYTES + 1)
        if len(raw) > MAX_SOURCE_BYTES:
            return None
        return raw.decode('utf-8')
    except (OSError, UnicodeError):
        return None


def _parse_files(files: list[Path]) -> list[list[dict]]:
    """Routes per file, parsing only content the cache has not seen, in one
    parser process per bounded batch rather than one per file."""
    revision = parser_revision()
    sources = [_read_source(f) for f in files]
    keys = [(revision, hashlib.sha256(s.encode('utf-8')).hexdigest()) if s is not None else None
            for s in sources]
    results: list[list[dict]] = [[] for _ in files]
    pending: dict[tuple, list[int]] = {}
    with _route_cache_lock:
        for index, key in enumerate(keys):
            if key is None:
                continue
            if key in _route_cache:
                _route_cache.move_to_end(key)
                results[index] = _route_cache[key]
            else:
                pending.setdefault(key, []).append(index)
    if not pending:
        return results

    misses = list(pending)
    try:
        miss_sources: list[str] = []
        for key in misses:
            source = sources[pending[key][0]]
            if source is None:  # pragma: no cover - pending holds readable sources only
                raise RuntimeError(f'unreadable source queued for parsing: {key}')
            miss_sources.append(source)
        parsed = parse_routes_batch(miss_sources)
    except ParserUnavailable:
        logger.warning('Route discovery unavailable: trusted source parser could not run')
        return results
    with _route_cache_lock:
        for key, entries in zip(misses, parsed, strict=True):
            # An invalid file has no routes; that is a property of its content.
            routes = [{'path': e['path'], 'component': e['component'], 'label': _label(e['path']),
                       'redirect': e['component'] in _REDIRECT_COMPONENTS}
                      for e in (entries or [])]
            _route_cache[key] = routes
            for index in pending[key]:
                results[index] = routes
        while len(_route_cache) > _ROUTE_CACHE_LIMIT:
            _route_cache.popitem(last=False)
    return results


def get_project_routes(project_id: str, app_state) -> dict | None:
    """Return all discovered React Router routes for a project."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)

    if project_path is None:
        return None  # caller handles 404
    return _project_routes_at(project_path)


def _project_routes_at(project_path: Path) -> dict:
    src_dir = project_path / 'src'
    if not src_dir.exists() or not validate_unlinked_project_path(src_dir, project_path):
        return {'routes': []}

    all_routes: list[dict] = []
    seen_paths: set[str] = set()

    for routes in _parse_files(list(_source_files(src_dir))):
        for route in routes:
            if route['path'] not in seen_paths:
                seen_paths.add(route['path'])
                all_routes.append(dict(route))

    # Sort: root first, then alphabetically
    all_routes.sort(key=lambda r: (r['path'] != '/', r['path']))

    attach_sample_paths(all_routes, project_path)
    return {'routes': all_routes}


# --- sample paths for parameterised routes -----------------------------------
#
# Capture-all and the deck visit every page, but /patients/:patientId renders
# nothing without an id. The project's own demo data — data/*.json, one table
# per entity, every row carrying an id — supplies one. The param name
# (patientId -> patient) or, for a bare :id, the preceding static segment
# (customers) names the entity; the first row with a usable id fills the slot.
# No candidate means `sample` is None and the UI says the route was skipped.

_SAMPLE_ID_KEYS = ('id', 'slug', 'key', 'uuid')
# A sample id becomes one URL segment the capture validators must accept.
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~!$&'()*+,;=@%-]{1,120}$")
_MAX_DATA_BYTES = 2 * 1024 * 1024


def _entity_names(param: str, prev_segment: str | None) -> list[str]:
    """Candidate table stems for a route param, most specific first."""
    names: list[str] = []
    stem = re.sub(r'(?i)(_?id|_?slug|_?key|_?uuid)$', '', param)
    if stem and stem.lower() != param.lower():
        names.append(stem)
    if prev_segment and not prev_segment.startswith(':'):
        names.append(prev_segment)
    if not names and param:
        names.append(param)
    return names


def _table_variants(name: str) -> set[str]:
    """Spellings a data table might use for an entity: case, kebab/snake, plural."""
    kebab = re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '-', name).lower().replace('_', '-')
    base = {kebab, kebab.replace('-', '_'), kebab.replace('-', '')}
    out = set()
    for b in base:
        out.add(b)
        if b.endswith('s'):
            out.add(b[:-1])
            if b.endswith('ies'):
                out.add(b[:-3] + 'y')
        else:
            out.add(b + 's')
            if b.endswith('y'):
                out.add(b[:-1] + 'ies')
    return out


def _first_id(rows) -> str | None:
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in _SAMPLE_ID_KEYS:
            value = row.get(key)
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, (int, str)):
                text = str(value)
                if _SAFE_SEGMENT_RE.match(text):
                    return text
    return None


def _load_data_tables(project_path: Path) -> dict[str, str | None]:
    """Table stem (lower-case, as on disk) -> first usable id. Unreadable or
    non-JSON files map to None; a missing data dir yields an empty map."""
    data_dir = project_path / 'data'
    tables: dict[str, str | None] = {}
    if not data_dir.is_dir() or not validate_unlinked_project_path(data_dir, project_path):
        return tables
    for f in sorted(data_dir.glob('*.json')):
        try:
            if f.is_symlink() or not f.is_file() or f.stat().st_size > _MAX_DATA_BYTES:
                continue
            rows = json.loads(f.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            logger.debug('sample paths: ignoring %s: %s', f.name, exc)
            tables[f.stem.lower()] = None
            continue
        if isinstance(rows, dict):
            # {"items": [...]} style: use the first list value.
            rows = next((v for v in rows.values() if isinstance(v, list)), None)
        tables[f.stem.lower()] = _first_id(rows)
    return tables


def sample_path(route_path: str, tables: dict[str, str | None]) -> str | None:
    """A visitable path for a parameterised route, or None."""
    if ':' not in route_path or '*' in route_path:
        return None
    segments = route_path.split('/')
    for i, seg in enumerate(segments):
        if not seg.startswith(':'):
            continue
        param = seg[1:].rstrip('?')
        prev = segments[i - 1] if i > 0 else None
        value = None
        for entity in _entity_names(param, prev):
            for variant in _table_variants(entity):
                if tables.get(variant):
                    value = tables[variant]
                    break
            if value:
                break
        if value is None:
            return None
        segments[i] = value
    return '/'.join(segments)


def attach_sample_paths(routes: list[dict], project_path: Path) -> None:
    """Set routes[i]['sample'] for every route (None when not parameterised or
    no demo data supplies a value). Reads data/ once per call."""
    tables: dict[str, str | None] | None = None
    for r in routes:
        if ':' not in r['path'] or '*' in r['path']:
            r['sample'] = None
            continue
        if tables is None:
            tables = _load_data_tables(project_path)
        r['sample'] = sample_path(r['path'], tables)


# ---------------------------------------------------------------------------
# Edges
# ---------------------------------------------------------------------------

_SOURCE_GLOBS = ('*.tsx', '*.jsx')

# function Name(  |  const Name = (  |  export default function Name(
_COMPONENT_DEF_RE = re.compile(
    r'(?:export\s+default\s+)?(?:function\s+([A-Z][A-Za-z0-9]*)\s*\(|(?:const|let)\s+([A-Z][A-Za-z0-9]*)\s*[:=])'
)
# The earlier `import\s+[^;]*?\s+from\s+` let both `\s+` runs and the lazy
# `[^;]*?` take the same whitespace, so `import` followed by a long run with no
# `from` backtracked cubically (160 s at 8,000 spaces). The clause between
# `import` and `from` now cannot contain quotes, `;`, or another `import`
# keyword, so each attempt stops at the next statement and total work is linear.
_RELATIVE_IMPORT_RE = re.compile(
    r'\bimport\b(?:[^;\'"i]|i(?!mport\b)){0,4000}?\bfrom\s*[\'"](\.{1,2}/[^\'"\n]{1,1000})[\'"]'
)

# <Link|NavLink|a ...attrs...>Label   (attrs must contain to=/href=)
# The attribute run excludes `<` as well as `>`: with `[^>]*?` a run of `<a `
# with no `>` rescanned to end of file from every opening, which is quadratic
# (1.4 s at 8,000 openings). Stopping at the next `<` makes the scan linear.
_LINK_TAG_RE = re.compile(r'<(Link|NavLink|a)\b([^<>]*?)(?<!/)>(?P<label>[^<{]*)', re.DOTALL)
# The braced form is captured as one bounded `[^{}]` run and classified in
# Python by _braced_target. The earlier pattern
# `\{\s*(?:"..."|'...'|`...`|([^}]*))\s*\}` let `\s*`, `[^}]*` and `\s*` all
# match the same whitespace, so a `to={` with no closing brace backtracked
# super-linearly (8x per doubling; ~2 min at 6,400 chars). The length bound
# also caps the work for a brace that is never closed.
_TO_ATTR_RE = re.compile(
    r'\b(?:to|href)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|\{((?:[^{}]|\$\{[^{}]*\}){0,2000})\})',
    re.DOTALL,
)
_BRACED_LITERAL_RE = re.compile(r'^(?:"([^"]*)"|\'([^\']*)\'|`([^`]*)`)$', re.DOTALL)
# Same defect class as _TO_ATTR_RE above: in the old form the leading `\s*`,
# the lazy `[^)]*?` and the trailing `\s*` could all take the same whitespace,
# so `navigate(` followed by a long run with no `,`/`)` backtracked
# super-linearly (~8x per doubling; 6.8 s at 1,600 spaces). Whitespace is now
# consumed only inside the quoted branch, the dynamic branch is a single
# `[^,)]` run, and every run is bounded.
# The dynamic branch matches empty: anything that is not a single quoted
# literal followed by `,`/`)` is a dynamic target, and its text is never used.
# Consuming it (`[^,)]{0,2000}`) made a run of `navigate(` quadratic.
_NAVIGATE_RE = re.compile(
    r'\bnavigate\s*\((?:\s*(?:"([^"]{0,2000})"|\'([^\']{0,2000})\'|`([^`]{0,2000})`)\s*[,)]'
    r'|())',
    re.DOTALL,
)
_TEMPLATE_EXPR_RE = re.compile(r'\$\{[^}]*\}')
# Files larger than trusted_source_parser.MAX_SOURCE_BYTES are skipped by the
# regex edge scan too, bounding regex work per file.


def _link_target(match: 're.Match[str]') -> str | None:
    """Raw link target from a _TO_ATTR_RE match, or None for a dynamic expression."""
    dq, sq, braced = match.groups()
    if dq is not None:
        return dq
    if sq is not None:
        return sq
    literal = _BRACED_LITERAL_RE.match((braced or '').strip())
    if literal is None:
        return None  # bare expression such as {path} -> dynamic
    return next(g for g in literal.groups() if g is not None)


def _source_files(src_dir: Path):
    for pattern in _SOURCE_GLOBS:
        for f in sorted(src_dir.rglob(pattern)):
            if 'node_modules' in f.parts or '__pycache__' in f.parts:
                continue
            if not validate_unlinked_project_path(f, src_dir.parent):
                continue
            yield f


def _component_files(src_dir: Path) -> dict[str, Path]:
    """Map component name → file that defines it (first definition wins)."""
    found: dict[str, Path] = {}
    for f in _source_files(src_dir):
        try:
            if f.stat().st_size > MAX_SOURCE_BYTES:
                logger.debug('route parser: skipping oversized %s', f)
                continue
            text = f.read_text(encoding='utf-8', errors='replace')
        except OSError as exc:
            logger.debug('_component_files: ignoring %s', exc, exc_info=True)
            continue
        for m in _COMPONENT_DEF_RE.finditer(text):
            name = m.group(1) or m.group(2)
            if name and name not in found:
                found[name] = f
    return found


def _resolve_relative_import(from_file: Path, spec: str, src_dir: Path) -> Path | None:
    base = (from_file.parent / spec).resolve()
    candidates = [base] + [base.with_suffix(ext) for ext in ('.tsx', '.jsx')] \
        + [base / f'index{ext}' for ext in ('.tsx', '.jsx')]
    for c in candidates:
        if c.is_file() and c.suffix in ('.tsx', '.jsx'):
            try:
                c.relative_to(src_dir.resolve())
            except ValueError:
                return None
            return c
    return None


def normalize_link_target(raw: str | None) -> str | None:
    """Static route path for a link target, or None when dynamic/external/relative."""
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    if _TEMPLATE_EXPR_RE.search(value):
        prefix = value.split('${', 1)[0]
        if not prefix.startswith('/'):
            return None
        value = prefix if prefix.endswith('/') else prefix.rstrip('/') + '/'
        value += ':param'
    if not value.startswith('/'):
        return None
    value = value.split('?', 1)[0].split('#', 1)[0]
    if len(value) > 1:
        value = value.rstrip('/')
    return value or '/'


def _route_matcher(route_path: str) -> re.Pattern:
    segments = [seg for seg in route_path.strip('/').split('/') if seg]
    parts = []
    for index, seg in enumerate(segments):
        if seg.startswith(':'):
            parts.append('[^/]+')
        elif seg == '*':
            # React Router only treats a trailing `*` as a splat. A mid-path
            # `.*` let several splats share the same characters, which is
            # cubic (8 s for `/*/*/*/z` against 2,000 slashes); a mid-path
            # star matches a single segment instead.
            parts.append('.*' if index == len(segments) - 1 else '[^/]+')
        else:
            parts.append(re.escape(seg))
    return re.compile('^/' + '/'.join(parts) + '$')


def match_route(target: str | None, routes: list[dict]) -> str | None:
    if not target:
        return None
    for r in routes:
        if r['path'] == target:
            return r['path']
    for r in routes:
        if ':' in r['path'] or '*' in r['path']:
            if _route_matcher(r['path']).match(target):
                return r['path']
    return None


def _extract_targets(text: str) -> list[tuple[str | None, str]]:
    """(raw_target_or_None, label) for every link/navigate call; None = dynamic."""
    found: list[tuple[str | None, str]] = []
    for m in _LINK_TAG_RE.finditer(text):
        to = _TO_ATTR_RE.search(m.group(2))
        if not to:
            continue
        raw = _link_target(to)  # None = dynamic expression
        label = ' '.join(m.group('label').split())[:60]
        found.append((raw, label))
    for m in _NAVIGATE_RE.finditer(text):
        groups = m.groups()
        raw = next((g for g in groups[:3] if g is not None), None)
        found.append((raw, ''))
    return found


def _files_for_route(route: dict, comp_files: dict[str, Path], src_dir: Path) -> list[Path]:
    comp = route.get('component')
    if not comp or comp not in comp_files:
        return []
    root = comp_files[comp]
    files = [root]
    try:
        text = root.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return files
    for m in _RELATIVE_IMPORT_RE.finditer(text):
        dep = _resolve_relative_import(root, m.group(1), src_dir)
        if dep and dep not in files:
            files.append(dep)
    return files


def extract_edges(src_dir: Path, routes: list[dict]) -> tuple[list[dict], int]:
    """Return (edges, unresolved_count) for the screen flow map.

    Links found in files owned by a route's component (or its direct relative
    imports) become edges from that route. Links in files not owned by any
    route (e.g. an app-level nav around <Routes>) are attributed to the root.
    """
    if not routes:
        return [], 0
    comp_files = _component_files(src_dir)
    owned: dict[Path, str] = {}
    for r in routes:
        for f in _files_for_route(r, comp_files, src_dir):
            owned.setdefault(f, r['path'])

    root_path = '/' if any(r['path'] == '/' for r in routes) else routes[0]['path']
    edges: dict[tuple[str, str], str] = {}
    unresolved = 0
    for f in _source_files(src_dir):
        try:
            if f.stat().st_size > MAX_SOURCE_BYTES:
                logger.debug('route parser: skipping oversized %s', f)
                continue
            text = f.read_text(encoding='utf-8', errors='replace')
        except OSError as exc:
            logger.debug('extract_edges: ignoring %s', exc, exc_info=True)
            continue
        source = owned.get(f, root_path)
        for raw, label in _extract_targets(text):
            matched = match_route(normalize_link_target(raw), routes)
            if matched is None:
                unresolved += 1
                continue
            if matched == source:
                continue
            key = (source, matched)
            if key not in edges or (not edges[key] and label):
                edges[key] = label
    edge_list = [{'from': a, 'to': b, 'label': lbl} for (a, b), lbl in edges.items()]
    edge_list.sort(key=lambda e: (e['from'] != root_path, e['from'], e['to']))
    return edge_list, unresolved


def get_navigation_map(project_id: str, app_state) -> dict | None:
    """Routes plus edges, unresolved link count, and route → thumbnail filename."""
    project = app_state.get_project(project_id)
    project_path = authorized_project_root(project_id, project)
    if project_path is None:
        return None
    # One root for the routes, the edges and the thumbnails.
    base = _project_routes_at(project_path)
    src_dir = project_path / 'src'
    # Edges resolve against every route, redirects included: the catch-all is
    # what absorbs links to paths no concrete route claims. Only the node list
    # drops them, because a redirect has no screen to draw.
    edges, unresolved = extract_edges(src_dir, base['routes']) if src_dir.exists() else ([], 0)
    return {
        'routes': [r for r in base['routes'] if not r['redirect']],
        'edges': edges,
        'unresolved': unresolved,
        'thumbnails': route_thumbnails(project_path),
    }
