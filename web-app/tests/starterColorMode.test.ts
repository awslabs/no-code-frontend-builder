// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { STARTER_LOADED_NOTICE, starterColorMode, type Starter } from '../src/lib/starters.ts'

// A starter has no color mode of its own: the design system that ends up
// selected sets it. A saved "Roastery" set to light used to turn the dark
// Coffee roaster starter light without saying so.

const bundled: NonNullable<Starter['design_system']> = {
  name: 'Roastery', theme_mode: 'dark',
  brand_colors: { primary: '#c97b3a', secondary: '#6b3e26', accent: '#e8b86d' },
}

test("the starter's own design system sets the color mode", () => {
  assert.deepEqual(starterColorMode(bundled, { name: 'Roastery', theme_mode: 'dark' }, 'light'),
    { theme_mode: 'dark', notice: STARTER_LOADED_NOTICE })
})

test('a saved same-name system with another color mode is used and named', () => {
  assert.deepEqual(starterColorMode(bundled, { name: 'Roastery', theme_mode: 'light' }, 'dark'),
    { theme_mode: 'light', notice: 'Starter loaded. Using your saved Roastery design system (light).' })
})

test('a saved same-name system with the same color mode needs no mention', () => {
  assert.equal(starterColorMode(bundled, { name: 'Roastery', theme_mode: 'dark' }, 'dark').notice, STARTER_LOADED_NOTICE)
})

test('a starter without a design system uses the app default color mode', () => {
  for (const appDefault of ['dark', 'light'] as const) {
    assert.deepEqual(starterColorMode(null, null, appDefault), { theme_mode: appDefault, notice: STARTER_LOADED_NOTICE })
  }
})

test('a design system that could not be selected falls back to the app default, and says so', () => {
  assert.deepEqual(starterColorMode(bundled, null, 'light'), {
    theme_mode: 'light',
    notice: 'Starter loaded without its Roastery design system. Using your default color mode (light).',
  })
})
