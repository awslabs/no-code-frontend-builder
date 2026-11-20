// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The builder window's own appearance (dark / light / follow system). This is
// decoupled from a project's theme_mode and from the preview override, which
// describe the generated app.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  BUILDER_THEME_KEY, applyBuilderTheme, isBuilderTheme, readStoredBuilderTheme, resolveBuilderTheme, storeBuilderTheme,
} from '../src/lib/builderTheme.ts'

class FakeClassList {
  set = new Set<string>()
  add(c: string) { this.set.add(c) }
  remove(...cs: string[]) { for (const c of cs) this.set.delete(c) }
  contains(c: string) { return this.set.has(c) }
  toggle(c: string, force?: boolean) { if (force ?? !this.set.has(c)) this.set.add(c); else this.set.delete(c); return this.set.has(c) }
}
const fakeHtml = () => {
  const attrs = new Map<string, string>()
  const style: Record<string, string> = {}
  return {
    classList: new FakeClassList(),
    setAttribute: (k: string, v: string) => { attrs.set(k, v) },
    getAttribute: (k: string) => attrs.get(k) ?? null,
    style,
  }
}
const fakeStorage = (initial: Record<string, string> = {}) => {
  const m = new Map(Object.entries(initial))
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v) }, removeItem: (k: string) => { m.delete(k) }, dump: () => Object.fromEntries(m) }
}

test('isBuilderTheme accepts exactly the three values', () => {
  for (const v of ['dark', 'light', 'system']) assert.equal(isBuilderTheme(v), true)
  for (const v of ['auto', 'DARK', '', null, undefined, 1]) assert.equal(isBuilderTheme(v), false)
})

test('resolveBuilderTheme: explicit values pass through; system follows the media query', () => {
  assert.equal(resolveBuilderTheme('dark', true), 'dark')
  assert.equal(resolveBuilderTheme('dark', false), 'dark')
  assert.equal(resolveBuilderTheme('light', true), 'light')
  assert.equal(resolveBuilderTheme('system', true), 'light')
  assert.equal(resolveBuilderTheme('system', false), 'dark')
})

test('applyBuilderTheme puts exactly one scheme class on <html> and sets color-scheme', () => {
  const html = fakeHtml()
  applyBuilderTheme('light', html as unknown as HTMLElement)
  assert.equal(html.classList.contains('light'), true)
  assert.equal(html.classList.contains('dark'), false)
  assert.equal(html.getAttribute('data-builder-theme'), 'light')
  assert.equal(html.style.colorScheme, 'light')
  applyBuilderTheme('dark', html as unknown as HTMLElement)
  assert.equal(html.classList.contains('dark'), true)
  assert.equal(html.classList.contains('light'), false)
  assert.equal(html.style.colorScheme, 'dark')
})

test('readStoredBuilderTheme returns the stored preference, or null when absent or invalid', () => {
  assert.equal(readStoredBuilderTheme(fakeStorage({ [BUILDER_THEME_KEY]: 'light' }) as unknown as Storage), 'light')
  assert.equal(readStoredBuilderTheme(fakeStorage({ [BUILDER_THEME_KEY]: 'bogus' }) as unknown as Storage), null)
  assert.equal(readStoredBuilderTheme(fakeStorage() as unknown as Storage), null)
  // A storage that throws (private mode) reads as "nothing stored".
  assert.equal(readStoredBuilderTheme({ getItem: () => { throw new Error('denied') } } as unknown as Storage), null)
})

test('storeBuilderTheme mirrors the preference for the pre-paint read', () => {
  const s = fakeStorage()
  storeBuilderTheme('system', s as unknown as Storage)
  assert.deepEqual(s.dump(), { [BUILDER_THEME_KEY]: 'system' })
})

test('currentBuilderTheme reads the class; observeBuilderTheme reports flips only', async () => {
  const { currentBuilderTheme, observeBuilderTheme } = await import('../src/lib/builderTheme.ts')
  const html = fakeHtml()
  html.classList.add('dark')
  assert.equal(currentBuilderTheme(html as unknown as HTMLElement), 'dark')
  html.classList.remove('dark'); html.classList.add('light')
  assert.equal(currentBuilderTheme(html as unknown as HTMLElement), 'light')
  // No MutationObserver in node: the observer is a no-op and returns a disposer.
  const stop = observeBuilderTheme(() => {}, html as unknown as HTMLElement)
  assert.equal(typeof stop, 'function'); stop()
})
