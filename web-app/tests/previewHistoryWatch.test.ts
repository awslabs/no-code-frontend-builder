// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import path from 'node:path'
import { test } from 'node:test'
import { resolveConfig } from 'vite'
import type { AnymatchFn, AnymatchPattern, ResolvedConfig, UserConfig, WatchOptions } from 'vite'
import ncfbInspector from '../../template/frontend-template/ncfb-inspector.mjs'

function inspectorPlugin() {
  // Template and renderer install separate Vite copies; use only these hooks.
  return ncfbInspector() as unknown as {
    name: string
    config(config: UserConfig): void
    configResolved(config: Pick<ResolvedConfig, 'root'>): void
  }
}

function configure(root: string, config: UserConfig = {}) {
  const plugin = inspectorPlugin()
  plugin.config(config)
  plugin.configResolved({ root })
  return config
}

function historyIgnore(config: Pick<UserConfig, 'server'>): AnymatchFn {
  const ignored = config.server?.watch?.ignored
  assert.ok(Array.isArray(ignored), 'watch.ignored contains the existing rules and history predicate')
  const predicate = ignored.at(-1)
  assert.equal(typeof predicate, 'function')
  return predicate as AnymatchFn
}

test('ignores only the root history directory and its descendants', () => {
  const root = '/projects/example'
  const ignored = historyIgnore(configure(root))
  for (const file of [
    `${root}/.history`,
    `${root}/.history/`,
    `${root}/.history/snapshot/src/App.tsx`,
    `${root}/.history/.pending/src/App.tsx`,
  ]) assert.equal(ignored(file), true, file)
  for (const file of [
    root,
    `${root}/src/App.tsx`,
    `${root}/src/.history/App.tsx`,
    `${root}/.history-old/src/App.tsx`,
    `${root}/.history.json`,
    `${root}-sibling/.history/src/App.tsx`,
    '/projects/other/.history/src/App.tsx',
  ]) assert.equal(ignored(file), false, file)
})

test('spaces, Unicode and pattern metacharacters in the root are literal', () => {
  const root = '/projects/My App [draft]+(\u00e9)'
  const ignored = historyIgnore(configure(root))
  assert.equal(ignored(`${root}/.history`), true)
  assert.equal(ignored(`${root}/.history/version/src/App.tsx`), true)
  assert.equal(ignored(`${root}/src/App.tsx`), false)
  assert.equal(ignored('/projects/My App drafte/.history/src/App.tsx'), false)
})

for (const root of [
  'C:\\Projects\\My App [draft] \u00e9',
  'C:/Projects/My App [draft] \u00e9/',
  '\\\\host\\share\\My App \u00e9',
]) {
  test(`handles Windows separators for ${root}`, () => {
    const ignored = historyIgnore(configure(root))
    const normalizedRoot = root.replace(/\\/g, '/').replace(/\/$/, '')
    for (const file of [
      `${normalizedRoot}/.history`,
      `${normalizedRoot}/.history/version/src/App.tsx`,
    ]) {
      assert.equal(ignored(file), true, file)
      assert.equal(ignored(file.replace(/\//g, '\\')), true, file)
    }
    for (const file of [
      `${normalizedRoot}/src/App.tsx`,
      `${normalizedRoot}/.history-old/src/App.tsx`,
      `${normalizedRoot}-sibling/.history/src/App.tsx`,
    ]) {
      assert.equal(ignored(file), false, file)
      assert.equal(ignored(file.replace(/\//g, '\\')), false, file)
    }
  })
}

test('a historical preview still watches its own source under an ancestor history directory', () => {
  const root = '/projects/My App/.history/version-1'
  const ignored = historyIgnore(configure(root))
  for (const file of [
    '/projects/My App/.history',
    '/projects/My App/.history/version-2/src/App.tsx',
    root,
    `${root}/src`,
    `${root}/src/App.tsx`,
    `${root}/index.html`,
  ]) assert.equal(ignored(file), false, file)
  assert.equal(ignored(`${root}/.history`), true)
  assert.equal(ignored(`${root}/.history/nested/src/App.tsx`), true)
})

const customIgnore = (file: string) => file.endsWith('.custom')
const existingRules: Array<[string, WatchOptions['ignored']]> = [
  ['undefined', undefined],
  ['string', '**/generated/**'],
  ['regex', /generated/],
  ['function', customIgnore],
  ['array', ['**/generated/**', /cache/, customIgnore]],
  ['empty array', []],
]

for (const [name, existing] of existingRules) {
  test(`preserves existing ${name} ignore rules and other watch options`, () => {
    const originalRules: AnymatchPattern[] = existing === undefined ? [] : Array.isArray(existing) ? [...existing] : [existing]
    const watch: WatchOptions = {
      ignored: existing,
      usePolling: true,
      interval: 123,
      awaitWriteFinish: { stabilityThreshold: 456, pollInterval: 20 },
    }
    const config = configure('/projects/example', { server: { watch } })
    assert.equal(config.server?.watch, watch, 'keep the watch options object')
    assert.equal(watch.usePolling, true)
    assert.equal(watch.interval, 123)
    assert.deepEqual(watch.awaitWriteFinish, { stabilityThreshold: 456, pollInterval: 20 })
    const updatedRules = watch.ignored
    assert.ok(Array.isArray(updatedRules))
    assert.equal(updatedRules.length, originalRules.length + 1)
    originalRules.forEach((rule, index) => assert.equal(updatedRules[index], rule))
    if (Array.isArray(existing)) assert.deepEqual(existing, originalRules, 'do not mutate the original rule array')
    assert.equal(historyIgnore(config)('/projects/example/.history/version/src/App.tsx'), true)
  })
}

test('leaves a disabled watcher disabled', () => {
  const config = configure('/projects/example', { server: { watch: null } })
  assert.equal(config.server?.watch, null)
})

test('plugin instances keep their history roots separate', () => {
  const first = historyIgnore(configure('/projects/first'))
  const second = historyIgnore(configure('/projects/second'))
  assert.equal(first('/projects/first/.history'), true)
  assert.equal(first('/projects/second/.history'), false)
  assert.equal(second('/projects/first/.history'), false)
  assert.equal(second('/projects/second/.history'), true)
})

test('Vite supplies the default resolved root before the ignore predicate runs', async () => {
  const config = await resolveConfig({
    configFile: false,
    envFile: false,
    plugins: [inspectorPlugin()],
  }, 'serve')
  const ignored = historyIgnore(config)
  assert.equal(ignored(path.join(config.root, '.history')), true)
  assert.equal(ignored(path.join(config.root, 'src/App.tsx')), false)
})

test('uses the final Vite root even when a later config hook changes a custom root', async () => {
  const config = await resolveConfig({
    configFile: false,
    envFile: false,
    root: 'initial-root',
    plugins: [
      inspectorPlugin(),
      { name: 'custom-root', config: () => ({ root: 'My App [draft] \u00e9/.history/version-1' }) },
    ],
  }, 'serve')
  const ignored = historyIgnore(config)
  assert.equal(config.root, path.resolve('My App [draft] \u00e9/.history/version-1').replace(/\\/g, '/'))
  assert.equal(ignored(`${config.root}/.history`), true)
  assert.equal(ignored(`${config.root}/.history/version-2/src/App.tsx`), true)
  assert.equal(ignored(`${config.root}/src/App.tsx`), false)
  assert.equal(ignored(`${path.resolve('initial-root')}/.history`), false)
})
