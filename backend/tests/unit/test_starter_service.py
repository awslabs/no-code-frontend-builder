# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Starter gallery: shipped content passes the schema; the service is read-only and contained."""
import json

import pytest

import starter_service
from config import STARTERS_DIR
from errors import InvalidRequest
from design_system_service import slugify
from settings_service import THEME_MODES


class TestShippedStarters:
    def test_eight_valid_unique_starters(self):
        starters = starter_service.load_starters()
        assert len(starters) == 8
        ids = [s['id'] for s in starters]
        assert len(set(ids)) == 8
        assert {p.stem for p in STARTERS_DIR.glob('*.json')} == set(ids), 'every JSON file must load'

    def test_every_shipped_file_validates_strictly(self):
        for path in sorted(STARTERS_DIR.glob('*.json')):
            data = json.loads(path.read_text())
            starter = starter_service.validate_starter(data, expected_id=path.stem)  # raises on any problem
            assert len(starter['prompt']) >= 300
            assert 'data/' in starter['prompt'], f'{path.name}: brief should ask for data/*.json sample data'
            assert 'empty state' in starter['prompt'].lower(), f'{path.name}: brief should ask for empty states'
            assert path.with_suffix('.svg').exists(), f'{path.name}: missing thumbnail'

    def test_thumbnails_are_inline_and_script_free(self):
        for s in starter_service.load_starters():
            assert s['thumbnail_svg'] and s['thumbnail_svg'].lstrip().startswith('<svg')
            assert '<script' not in s['thumbnail_svg'].lower()

    def test_inline_design_systems_slug_cleanly(self):
        with_ds = [s for s in starter_service.load_starters() if s['design_system']]
        assert len(with_ds) >= 2
        for s in with_ds:
            slug = slugify(s['design_system']['name'])
            assert not slug.startswith('system-'), 'design system name must produce a stable slug'

    def test_shipped_starters_take_their_color_mode_from_their_design_system(self):
        # The design system owns the color mode, so a starter file has no
        # top-level theme_mode, and each design system states its own rather
        # than relying on the schema default.
        for path in sorted(STARTERS_DIR.glob('*.json')):
            data = json.loads(path.read_text(encoding='utf-8'))
            assert 'theme_mode' not in data, path.name
            assert data['design_system']['theme_mode'] in THEME_MODES, path.name
        listed = {s['id']: s for s in starter_service.list_starters()['starters']}
        for s in starter_service.load_starters():
            assert 'theme_mode' not in s
            assert listed[s['id']]['theme_mode'] == s['design_system']['theme_mode']

    def test_shipped_design_systems_carry_no_component_lib(self):
        # The starter's own component_lib is the only library it sets.
        for path in sorted(STARTERS_DIR.glob('*.json')):
            data = json.loads(path.read_text(encoding='utf-8'))
            assert 'component_lib' not in data['design_system'], path.name
            assert data['component_lib'] in starter_service.COMPONENT_LIBS
        for s in starter_service.load_starters():
            assert 'component_lib' not in s['design_system']

    def test_every_starter_ships_a_distinct_design_system(self):
        # One per starter, with unique names (creation is idempotent by slug,
        # so two starters sharing a name would silently share one system).
        # The starters cover every library; their systems every font, radius
        # and density.
        import design_system_service as dss
        starters = starter_service.load_starters()
        systems = [s['design_system'] for s in starters]
        assert all(systems), 'every starter has a design system'
        assert len({slugify(d['name']) for d in systems}) == len(systems)
        assert {s['component_lib'] for s in starters} == set(starter_service.COMPONENT_LIBS)
        assert {d['theme_mode'] for d in systems} == {'light', 'dark'}
        assert {d['font'] for d in systems} == set(dss.FONT_STACKS)
        assert {d['radius'] for d in systems} == set(dss.RADIUS_LEVELS)
        assert {d['density'] for d in systems} == set(dss.DENSITY_LEVELS)

    def test_order_is_ascending(self):
        orders = [s['order'] for s in starter_service.load_starters()]
        assert orders == sorted(orders)


@pytest.fixture
def custom_dir(tmp_path):
    good = {
        'id': 'good-one', 'order': 2, 'title': 'Good', 'tagline': 'Fine',
        'prompt': 'x' * 300, 'component_lib': 'shadcn',
    }
    (tmp_path / 'good-one.json').write_text(json.dumps(good))
    (tmp_path / 'good-one.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    (tmp_path / 'first.json').write_text(json.dumps({**good, 'id': 'first', 'order': 1, 'title': 'First'}))
    (tmp_path / 'bad-json.json').write_text('{ not json')
    (tmp_path / 'mismatch.json').write_text(json.dumps({**good, 'id': 'other'}))
    (tmp_path / 'short.json').write_text(json.dumps({**good, 'id': 'short', 'prompt': 'too short'}))
    (tmp_path / 'scripted.json').write_text(json.dumps({**good, 'id': 'scripted'}))
    (tmp_path / 'scripted.svg').write_text('<svg><script>alert(1)</script></svg>')
    return tmp_path


class TestService:
    def test_invalid_files_are_skipped_and_order_applies(self, custom_dir):
        starters = starter_service.load_starters(custom_dir)
        assert [s['id'] for s in starters] == ['first', 'good-one', 'scripted']

    def test_list_omits_prompt_and_flags_design_system(self, custom_dir):
        body = starter_service.list_starters(custom_dir)
        assert all('prompt' not in s for s in body['starters'])
        assert body['starters'][1]['thumbnail_svg'].startswith('<svg')
        assert body['starters'][1]['has_design_system'] is False
        # Without a design system there is no color mode to show; the app
        # default applies when the starter is loaded.
        assert body['starters'][1]['theme_mode'] is None

    def test_scripted_thumbnail_is_dropped(self, custom_dir):
        got = starter_service.get_starter('scripted', custom_dir)
        assert got['starter']['thumbnail_svg'] is None

    def test_get_starter(self, custom_dir):
        assert starter_service.get_starter('good-one', custom_dir)['starter']['prompt'] == 'x' * 300
        assert starter_service.get_starter('missing', custom_dir) is None
        assert starter_service.get_starter('short', custom_dir) is None  # invalid file → not found
        for bad_id in ('../etc/passwd', 'Good-One'):
            with pytest.raises(InvalidRequest) as excinfo:
                starter_service.get_starter(bad_id, custom_dir)
            assert excinfo.value.to_response() == ({'error': 'Invalid starter id'}, 400)

    def test_missing_dir_is_empty(self, tmp_path):
        assert starter_service.load_starters(tmp_path / 'nope') == []

    def test_validate_rejects_bad_records(self):
        base = {'id': 'a', 'title': 't', 'tagline': 'g', 'prompt': 'p' * 300, 'component_lib': 'mui'}
        starter_service.validate_starter(base)
        colors = {'primary': '#000000', 'secondary': '#111111', 'accent': '#222222'}
        for bad in (
            {**base, 'component_lib': 'bootstrap'},
            {**base, 'id': 'Has Caps'},
            {**base, 'order': '1'},
            {**base, 'design_system': {'name': 'X'}},  # missing brand colors
            {**base, 'design_system': {'name': 'X', 'brand_colors': colors, 'theme_mode': 'system'}},
        ):
            with pytest.raises(starter_service.StarterInvalid):
                starter_service.validate_starter(bad)
        # a design system without an explicit theme gets the schema default ('dark')
        ok = {**base, 'component_lib': 'cloudscape', 'design_system': {'name': 'X', 'brand_colors': colors}}
        validated = starter_service.validate_starter(ok)
        assert validated['design_system']['font'] == 'system'
        assert starter_service.starter_theme_mode(validated) == 'dark'

    def test_the_design_system_sets_the_color_mode(self):
        colors = {'primary': '#000000', 'secondary': '#111111', 'accent': '#222222'}
        base = {'id': 'a', 'title': 't', 'tagline': 'g', 'prompt': 'p' * 300, 'component_lib': 'cloudscape'}
        for mode in THEME_MODES:
            starter = starter_service.validate_starter({**base, 'design_system': {'name': 'X', 'brand_colors': colors, 'theme_mode': mode}})
            assert 'theme_mode' not in starter
            assert starter['design_system']['theme_mode'] == mode
            assert starter_service.starter_theme_mode(starter) == mode
        # No design system: no color mode of its own, so the app default applies.
        assert starter_service.starter_theme_mode(starter_service.validate_starter(base)) is None

    def test_a_legacy_top_level_theme_mode_is_ignored(self):
        # Files written for an earlier version have a top-level theme_mode that
        # had to match the design system's. It now loads whatever its value,
        # even one that disagrees or is no longer valid, and is left out.
        colors = {'primary': '#000000', 'secondary': '#111111', 'accent': '#222222'}
        base = {'id': 'a', 'title': 't', 'tagline': 'g', 'prompt': 'p' * 300, 'component_lib': 'cloudscape'}
        for legacy_mode in ('dark', 'light', 'system', None):
            starter = starter_service.validate_starter({
                **base, 'theme_mode': legacy_mode,
                'design_system': {'name': 'X', 'brand_colors': colors, 'theme_mode': 'light'},
            })
            assert 'theme_mode' not in starter
            assert starter_service.starter_theme_mode(starter) == 'light'
        no_system = starter_service.validate_starter({**base, 'theme_mode': 'dark'})
        assert 'theme_mode' not in no_system and starter_service.starter_theme_mode(no_system) is None

    def test_a_legacy_starter_file_loads_through_the_service(self, tmp_path):
        # The 4.0.4 format: a top-level theme_mode beside the design system's.
        legacy = {
            'id': 'legacy-one', 'order': 1, 'title': 'Legacy', 'tagline': 'Older file',
            'prompt': 'x' * 300, 'component_lib': 'cloudscape', 'theme_mode': 'dark',
            'design_system': {'name': 'Legacy System', 'theme_mode': 'dark', 'component_lib': 'mui',
                              'brand_colors': {'primary': '#000000', 'secondary': '#111111', 'accent': '#222222'}},
        }
        path = tmp_path / 'legacy-one.json'
        raw = json.dumps(legacy)
        path.write_text(raw, encoding='utf-8')
        listed = starter_service.list_starters(tmp_path)['starters']
        assert [s['id'] for s in listed] == ['legacy-one']
        assert listed[0]['theme_mode'] == 'dark' and listed[0]['has_design_system'] is True
        record = starter_service.get_starter('legacy-one', tmp_path)['starter']
        assert 'theme_mode' not in record
        assert record['design_system']['theme_mode'] == 'dark'
        assert 'component_lib' not in record['design_system']
        assert path.read_text(encoding='utf-8') == raw, 'reading never rewrites a starter file'

    def test_a_design_system_no_longer_has_to_match_the_starter_library(self):
        colors = {'primary': '#000000', 'secondary': '#111111', 'accent': '#222222'}
        base = {'id': 'a', 'title': 't', 'tagline': 'g', 'prompt': 'p' * 300, 'component_lib': 'cloudscape'}
        # An older starter file whose design system names another library still loads; the field is dropped.
        legacy = {**base, 'design_system': {'name': 'X', 'brand_colors': colors, 'component_lib': 'mui', 'theme_mode': 'dark'}}
        starter = starter_service.validate_starter(legacy)
        assert starter['component_lib'] == 'cloudscape'
        assert 'component_lib' not in starter['design_system']
        for lib in starter_service.COMPONENT_LIBS:
            assert starter_service.validate_starter({**base, 'component_lib': lib, 'design_system': {'name': 'X', 'brand_colors': colors}})['component_lib'] == lib


class TestSeedingDefaultDesignSystems:
    """Every user sees the starter design systems without using each starter."""

    @pytest.fixture
    def store(self, tmp_path, monkeypatch):
        import design_system_service
        path = tmp_path / 'design-systems'
        monkeypatch.setattr(design_system_service, 'DESIGN_SYSTEMS_DIR', path)
        monkeypatch.setattr(starter_service, '_seed_done', False)
        return path

    @staticmethod
    def _shipped_ids():
        return sorted(slugify(s['design_system']['name']) for s in starter_service.load_starters())

    def _marker(self, store):
        return json.loads((store / starter_service.SEEDED_MARKER).read_text())['seeded']

    def test_empty_store_gets_every_starter_system(self, store):
        import design_system_service
        created = starter_service.seed_starter_design_systems()
        assert sorted(created) == self._shipped_ids()
        assert sorted(s['id'] for s in design_system_service.list_design_systems()) == self._shipped_ids()
        assert self._marker(store) == self._shipped_ids()

    def test_second_run_creates_nothing(self, store):
        starter_service.seed_starter_design_systems()
        assert starter_service.seed_starter_design_systems() == []

    def test_a_deleted_system_stays_deleted(self, store):
        import design_system_service
        starter_service.seed_starter_design_systems()
        design_system_service.delete_design_system('roastery')
        assert starter_service.seed_starter_design_systems() == []
        assert design_system_service.get_design_system('roastery') is None

    def test_existing_systems_are_kept_as_the_user_left_them(self, store):
        import design_system_service
        design_system_service.create_design_system({
            'name': 'Roastery', 'theme_mode': 'light',
            'brand_colors': {'primary': '#111111', 'secondary': '#222222', 'accent': '#333333'},
        })
        design_system_service.create_design_system({
            'name': 'My Own', 'brand_colors': {'primary': '#444444', 'secondary': '#555555', 'accent': '#666666'},
        })
        created = starter_service.seed_starter_design_systems()
        assert 'roastery' not in created and len(created) == len(self._shipped_ids()) - 1
        roastery = design_system_service.get_design_system('roastery')
        assert roastery is not None and roastery['brand_colors']['primary'] == '#111111'
        assert design_system_service.get_design_system('my-own') is not None
        assert 'roastery' in self._marker(store) and 'my-own' not in self._marker(store)

    def test_seeding_leaves_an_earlier_versions_file_untouched(self, store):
        # A Roastery saved by an earlier version still names Material UI on
        # disk. Seeding neither rewrites nor deletes it.
        import design_system_service
        store.mkdir(parents=True)
        legacy = store / 'roastery.json'
        raw = json.dumps({'id': 'roastery', 'name': 'Roastery', 'component_lib': 'mui', 'theme_mode': 'dark',
                          'brand_colors': {'primary': '#111111', 'secondary': '#222222', 'accent': '#333333'}})
        legacy.write_text(raw, encoding='utf-8')
        created = starter_service.seed_starter_design_systems()
        assert 'roastery' not in created
        assert legacy.read_text(encoding='utf-8') == raw
        roastery = design_system_service.get_design_system('roastery')
        assert roastery is not None and 'component_lib' not in roastery

    def test_an_unreadable_marker_does_not_duplicate_or_crash(self, store):
        import design_system_service
        starter_service.seed_starter_design_systems()
        (store / starter_service.SEEDED_MARKER).write_text('not json', encoding='utf-8')
        assert starter_service.seed_starter_design_systems() == []
        assert len(design_system_service.list_design_systems()) == len(self._shipped_ids())
        assert self._marker(store) == self._shipped_ids()

    def test_a_failed_system_is_retried_next_launch(self, store, monkeypatch):
        import design_system_service
        real_create = design_system_service.create_design_system

        def flaky(payload):
            if payload['name'] == 'Roastery':
                raise OSError('disk full')
            return real_create(payload)
        monkeypatch.setattr(design_system_service, 'create_design_system', flaky)
        starter_service.seed_starter_design_systems()
        assert 'roastery' not in self._marker(store)
        monkeypatch.setattr(design_system_service, 'create_design_system', real_create)
        assert starter_service.seed_starter_design_systems() == ['roastery']

    def test_marker_is_not_listed_as_a_design_system(self, store):
        import design_system_service
        starter_service.seed_starter_design_systems()
        assert all(s['id'] != starter_service.SEEDED_MARKER for s in design_system_service.list_design_systems())
        assert not list(store.glob('*.tmp'))

    def test_listing_route_seeds_once_per_process(self, store, flask_app, monkeypatch):
        client = flask_app.test_client()
        got = client.get('/api/design-systems').get_json()
        assert sorted(s['id'] for s in got['design_systems']) == self._shipped_ids()
        calls: list[tuple] = []

        def record(*args):
            calls.append(args)
            return []
        monkeypatch.setattr(starter_service, 'seed_starter_design_systems', record)
        client.get('/api/design-systems')
        assert calls == []
