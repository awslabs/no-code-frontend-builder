// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react'

export type ColorScheme = 'light' | 'dark'

/**
 * The app's colour scheme, driven by the `dark` class on `<html>`.
 *
 * That class is the single source of truth: `index.html` sets the initial
 * value and the builder's preview toggle flips it live. CSS keyed on
 * `.dark` follows automatically; libraries configured from JavaScript
 * (MUI `palette.mode`, Ant Design `theme.darkAlgorithm`) should read this
 * hook so they follow too. No dependencies.
 */
export function readColorScheme(): ColorScheme {
  if (typeof document === 'undefined') return 'light'
  return document.documentElement.classList.contains('dark') ? 'dark' : 'light'
}

export function useColorScheme(): ColorScheme {
  const [scheme, setScheme] = useState<ColorScheme>(readColorScheme)
  useEffect(() => {
    const html = document.documentElement
    const update = () => setScheme(readColorScheme())
    update()
    const observer = new MutationObserver(update)
    observer.observe(html, { attributes: true, attributeFilter: ['class'] })
    return () => observer.disconnect()
  }, [])
  return scheme
}

/** Set the scheme by toggling the class (for an in-app theme switch). */
export function setColorScheme(scheme: ColorScheme): void {
  document.documentElement.classList.toggle('dark', scheme === 'dark')
  document.documentElement.style.colorScheme = scheme
}
