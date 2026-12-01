// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { DEFAULT_SETTINGS, changedSettings, pickBuildSettings, projectSettingsPatch, type Settings } from '../src/lib/settings.ts'

// The project dialog was opened with an earlier read: All tools and an agent,
// granted to a folder that has since been replaced outside the app.
const opened: Settings = { ...DEFAULT_SETTINGS, tool_trust: 'all_tools', agent: 'builder' }

test('the app generation engine is not inherited by build payloads or project settings saves', () => {
  const defaults = { ...DEFAULT_SETTINGS, generation_engine: 'v3' as const }
  assert.deepEqual(pickBuildSettings(defaults), pickBuildSettings(DEFAULT_SETTINGS))
  assert.deepEqual(projectSettingsPatch(DEFAULT_SETTINGS, defaults, null), {})
})

test('a save sends only the fields the user changed, never the trust it was opened with', () => {
  const next = { ...opened, theme_mode: 'light' as const }
  assert.deepEqual(changedSettings(opened, next), { theme_mode: 'light' })
})

test('nested values count as changed only when their contents differ', () => {
  assert.deepEqual(changedSettings(opened, { ...opened, reflection: { ...opened.reflection } }), {})
  assert.deepEqual(changedSettings(opened, { ...opened, reflection: { enabled: false, max_iterations: 3 } }),
    { reflection: { enabled: false, max_iterations: 3 } })
  assert.deepEqual(changedSettings(opened, { ...opened, brand_colors: null }), { brand_colors: null })
})

test('a trust or agent the user picks is sent', () => {
  assert.deepEqual(changedSettings(DEFAULT_SETTINGS, opened), { tool_trust: 'all_tools', agent: 'builder' })
  assert.deepEqual(changedSettings(opened, { ...opened, tool_trust: 'files_and_shell' }),
    { tool_trust: 'files_and_shell' })
})

// The backend binds a trust or agent choice to the directory whose settings
// the dialog showed; the token from that read travels with the choice only.
test('an unrelated change carries no directory token, so it cannot act as a trust choice', () => {
  assert.deepEqual(projectSettingsPatch(opened, { ...opened, theme_mode: 'light' }, 'token-a'), { theme_mode: 'light' })
  assert.deepEqual(projectSettingsPatch(opened, { ...opened }, 'token-a'), {})
})

test('a trust or agent choice carries the directory token of the settings it was made from', () => {
  assert.deepEqual(projectSettingsPatch(DEFAULT_SETTINGS, { ...DEFAULT_SETTINGS, tool_trust: 'all_tools' }, 'token-a'),
    { tool_trust: 'all_tools', directory_token: 'token-a' })
  assert.deepEqual(projectSettingsPatch(opened, { ...opened, agent: '', model: 'm' }, 'token-a'),
    { agent: '', model: 'm', directory_token: 'token-a' })
  // No token known (the read failed): the choice goes without one and the
  // backend refuses it rather than guessing the directory.
  assert.deepEqual(projectSettingsPatch(DEFAULT_SETTINGS, { ...DEFAULT_SETTINGS, agent: 'builder' }, null),
    { agent: 'builder' })
})
