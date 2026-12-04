// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFileSync } from 'node:fs'
import { designSystemComposerValues, type DesignSystem } from '../src/lib/settings.ts'

// The component library belongs to the project and app settings and the
// composer. A saved "Roastery" design system set to Material UI used to switch
// a Cloudscape starter's build to Material UI when the starter reused it.

const roastery: DesignSystem = {
  id: 'roastery', name: 'Roastery', description: '', theme_mode: 'dark',
  brand_colors: { primary: '#c97b3a', secondary: '#6b3e26', accent: '#e8b86d' }, neutrals: null,
  font: 'system', radius: 'sm', density: 'compact', notes: '',
}

test('selecting a design system applies its color mode and brand colors only', () => {
  assert.deepEqual(designSystemComposerValues(roastery), { theme_mode: 'dark', brand_colors: roastery.brand_colors })
})

test('a component_lib left on a record by an earlier version is not applied', () => {
  const legacy = { ...roastery, component_lib: 'mui' } as DesignSystem
  const values = designSystemComposerValues(legacy)
  assert.equal('component_lib' in values, false)
  assert.deepEqual(values, designSystemComposerValues(roastery))
})

test('the design system editor and list have no component library', () => {
  const source = readFileSync(new URL('../src/components/DesignSystemsDialog.tsx', import.meta.url), 'utf8')
  assert.equal(/component_lib|COMPONENT_LIB/.test(source), false)
  assert.equal(source.includes('Component library'), false)
})
