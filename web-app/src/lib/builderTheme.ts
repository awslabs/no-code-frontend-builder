// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The builder window's own appearance: dark, light, or follow the OS.
 *
 * This is an app-level preference and is deliberately independent of two
 * other things that look similar: a project's `theme_mode` (the scheme the
 * generated app is built for) and the preview override (a Sun/Moon in the
 * header that flips the *preview iframe's* scheme without touching the
 * project). The builder and the preview are separate documents with separate
 * `<html>` classes; nothing here is forwarded to the iframe.
 *
 * The preference is persisted in app settings through the backend and
 * mirrored in localStorage so `main.tsx` can apply it synchronously before
 * React mounts — otherwise a light-themed user sees a dark flash on launch.
 */

export type BuilderTheme = 'dark' | 'light' | 'system'
export type ResolvedBuilderTheme = 'dark' | 'light'

export const BUILDER_THEMES: readonly BuilderTheme[] = ['dark', 'light', 'system']
export const BUILDER_THEME_KEY = 'no-code-frontend-builder-theme'

export function isBuilderTheme(value: unknown): value is BuilderTheme {
  return value === 'dark' || value === 'light' || value === 'system'
}

/** Turn the preference into the scheme to show, given whether the OS prefers light. */
export function resolveBuilderTheme(theme: BuilderTheme, systemPrefersLight: boolean): ResolvedBuilderTheme {
  if (theme === 'system') return systemPrefersLight ? 'light' : 'dark'
  return theme
}

export function systemPrefersLight(): boolean {
  return typeof matchMedia === 'function' && matchMedia('(prefers-color-scheme: light)').matches
}

/**
 * Put the scheme on the builder document. The `dark` class drives Tailwind's
 * `@custom-variant dark`; the token layer in index.css keys on `.light`.
 * `color-scheme` makes native form controls and scrollbars follow.
 */
export function applyBuilderTheme(resolved: ResolvedBuilderTheme, html: HTMLElement = document.documentElement): void {
  html.classList.remove('dark', 'light')
  html.classList.add(resolved)
  html.setAttribute('data-builder-theme', resolved)
  html.style.colorScheme = resolved
}

export function readStoredBuilderTheme(storage: Storage | undefined = typeof localStorage === 'undefined' ? undefined : localStorage): BuilderTheme | null {
  try {
    const v = storage?.getItem(BUILDER_THEME_KEY)
    return isBuilderTheme(v) ? v : null
  } catch {
    return null
  }
}

export function storeBuilderTheme(theme: BuilderTheme, storage: Storage | undefined = typeof localStorage === 'undefined' ? undefined : localStorage): void {
  try { storage?.setItem(BUILDER_THEME_KEY, theme) } catch { /* private mode: the API copy still wins next launch */ }
}

/**
 * Apply `theme` now and, for 'system', keep following the OS until the
 * returned function is called.
 */
export function watchBuilderTheme(theme: BuilderTheme): () => void {
  applyBuilderTheme(resolveBuilderTheme(theme, systemPrefersLight()))
  if (theme !== 'system' || typeof matchMedia !== 'function') return () => {}
  const mq = matchMedia('(prefers-color-scheme: light)')
  const onChange = () => applyBuilderTheme(mq.matches ? 'light' : 'dark')
  mq.addEventListener('change', onChange)
  return () => mq.removeEventListener('change', onChange)
}

/** The pre-paint path for main.tsx: stored preference, else follow the OS. */
export function applyStoredBuilderThemeBeforePaint(): BuilderTheme {
  const theme = readStoredBuilderTheme() ?? 'system'
  applyBuilderTheme(resolveBuilderTheme(theme, systemPrefersLight()))
  return theme
}

/** The scheme currently on the builder document. */
export function currentBuilderTheme(html: HTMLElement = document.documentElement): ResolvedBuilderTheme {
  return html.classList.contains('light') ? 'light' : 'dark'
}

/**
 * Call `onChange` with the resolved scheme whenever the <html> class flips.
 * Components that render non-CSS colour (Shiki tokens, Mermaid SVG) use this
 * rather than reaching for App state, so they stay independent of where the
 * preference lives.
 */
export function observeBuilderTheme(onChange: (t: ResolvedBuilderTheme) => void, html: HTMLElement = document.documentElement): () => void {
  if (typeof MutationObserver !== 'function') return () => {}
  let last = currentBuilderTheme(html)
  const mo = new MutationObserver(() => {
    const now = currentBuilderTheme(html)
    if (now !== last) { last = now; onChange(now) }
  })
  mo.observe(html, { attributes: true, attributeFilter: ['class'] })
  return () => mo.disconnect()
}
