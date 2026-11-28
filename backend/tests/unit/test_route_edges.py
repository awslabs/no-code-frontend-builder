# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for screen-flow edge extraction in route_parser_service."""

from pathlib import Path

import pytest

import project_files
import route_parser_service as rps
from state import AppState

APP = """import { Routes, Route, Link, NavLink } from 'react-router-dom'
import Home from './pages/Home'
import Orders from './pages/Orders'
import OrderDetail from './pages/OrderDetail'
import Settings from './pages/Settings'

export default function App() {
  return (
    <>
      <nav>
        <NavLink to="/">Home</NavLink>
        <NavLink to="/orders">Orders</NavLink>
        <a href="https://example.com">Docs</a>
      </nav>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/orders" element={<Orders />} />
        <Route path="/orders/:id" element={<OrderDetail />} />
        <Route path="/settings" element={<Settings />} />
      </Routes>
    </>
  )
}
"""
HOME = """import { Link, useNavigate } from 'react-router-dom'
import { Hero } from '../components/Hero'
export default function Home() {
  const navigate = useNavigate()
  return (
    <div>
      <Hero />
      <Link to="/orders">View orders</Link>
      <button onClick={() => navigate('/settings')}>Settings</button>
      <Link to={someVar}>Dynamic</Link>
    </div>
  )
}
"""
HERO = """import { Link } from 'react-router-dom'
export function Hero() {
  return <Link to="/orders?tab=open#top">Open orders</Link>
}
"""
ORDERS = """import { Link, useNavigate } from 'react-router-dom'
export default function Orders() {
  const navigate = useNavigate()
  const rows = []
  return (
    <ul>
      {rows.map((o) => <li key={o.id}><Link to={`/orders/${o.id}`}>{o.name}</Link></li>)}
      <button onClick={() => navigate(-1)}>Back</button>
      <a href="mailto:x@y.z">Mail</a>
      <Link to="/nowhere">Broken</Link>
    </ul>
  )
}
"""
DETAIL = """import { Link } from 'react-router-dom'
export default function OrderDetail() {
  return <Link to='/orders'>Back to orders</Link>
}
"""
SETTINGS = """export default function Settings() { return <div>Settings</div> }
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / 'proj'
    (root / 'src' / 'pages').mkdir(parents=True)
    (root / 'src' / 'components').mkdir(parents=True)
    (root / 'src' / 'App.tsx').write_text(APP)
    (root / 'src' / 'pages' / 'Home.tsx').write_text(HOME)
    (root / 'src' / 'pages' / 'Orders.tsx').write_text(ORDERS)
    (root / 'src' / 'pages' / 'OrderDetail.tsx').write_text(DETAIL)
    (root / 'src' / 'pages' / 'Settings.tsx').write_text(SETTINGS)
    (root / 'src' / 'components' / 'Hero.tsx').write_text(HERO)
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    return root


def _state(root: Path) -> AppState:
    s = AppState()
    s.set_project('proj', {'id': 'proj', 'path': str(root)})
    return s


def test_normalize_link_target():
    n = rps.normalize_link_target
    assert n('/orders') == '/orders'
    assert n('/orders/') == '/orders'
    assert n('/orders?tab=1#top') == '/orders'
    assert n('/orders/${o.id}') == '/orders/:param'
    assert n('/orders/${id}/edit') == '/orders/:param'
    assert n('${base}/x') is None
    assert n('orders') is None
    assert n('https://example.com') is None
    assert n('mailto:a@b') is None
    assert n('') is None and n(None) is None


def test_match_route_handles_params_and_wildcards():
    routes = [{'path': '/'}, {'path': '/orders'}, {'path': '/orders/:id'}, {'path': '/docs/*'}]
    assert rps.match_route('/orders', routes) == '/orders'
    assert rps.match_route('/orders/:param', routes) == '/orders/:id'
    assert rps.match_route('/orders/42', routes) == '/orders/:id'
    assert rps.match_route('/docs/a/b', routes) == '/docs/*'
    assert rps.match_route('/nowhere', routes) is None


def test_navigation_map_edges(project):
    res = rps.get_navigation_map('proj', _state(project))
    assert [r['path'] for r in res['routes']] == ['/', '/orders', '/orders/:id', '/settings']
    edges = {(e['from'], e['to']): e['label'] for e in res['edges']}
    # App-level nav is attributed to root; self-link "/" → "/" dropped
    assert edges[('/', '/orders')] in ('Orders', 'View orders', 'Open orders')
    # Home's navigate() and its imported Hero component
    assert ('/', '/settings') in edges
    # Orders: template literal → /orders/:id ; OrderDetail back-link
    assert ('/orders', '/orders/:id') in edges
    assert edges[('/orders/:id', '/orders')] == 'Back to orders'
    # No duplicate (from,to) pairs
    assert len(res['edges']) == len(edges)
    # Unresolved: external href, mailto, {someVar}, navigate(-1), /nowhere
    assert res['unresolved'] == 5
    assert res['thumbnails'] == {}


def test_navigation_map_without_src(project):
    import shutil
    shutil.rmtree(project / 'src')
    res = rps.get_navigation_map('proj', _state(project))
    assert res == {'routes': [], 'edges': [], 'unresolved': 0, 'thumbnails': {}}


def test_navigation_map_missing_project(tmp_path, monkeypatch):
    # resolve_project_path() reads PROJECTS_DIR from project_files.
    monkeypatch.setattr(project_files, 'PROJECTS_DIR', tmp_path)
    assert rps.get_navigation_map('nope', AppState()) is None


def test_edge_labels_prefer_readable_text(project):
    edges, _ = rps.extract_edges(project / 'src', rps.get_project_routes('proj', _state(project))['routes'])
    labels = {(e['from'], e['to']): e['label'] for e in edges}
    assert labels[('/', '/settings')] == ''  # navigate() has no text
