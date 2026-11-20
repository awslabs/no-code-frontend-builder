// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The builder window's colour scheme, read before the first paint.
//
// The renderer applies the theme from localStorage before React mounts, but
// Electron paints the window's backgroundColor before any renderer code runs,
// so a light-themed user would still see a dark flash on launch. The backend
// persists the preference in <data dir>/settings.json; this reads the same
// file (never writes) and resolves 'system' through nativeTheme.

const fs = require('fs');
const path = require('path');

const BACKGROUNDS = { dark: '#111111', light: '#f7f7f8' };

/** 'dark' | 'light' | 'system' from settings.json, or 'system' when unreadable. */
function readBuilderThemePreference(dataDir) {
  try {
    const raw = fs.readFileSync(path.join(dataDir, 'settings.json'), 'utf8');
    const value = JSON.parse(raw).builder_theme;
    return value === 'dark' || value === 'light' || value === 'system' ? value : 'system';
  } catch {
    return 'system';
  }
}

/** Resolve a preference to the scheme to paint, given whether the OS is dark. */
function resolveBuilderTheme(preference, osPrefersDark) {
  if (preference === 'system') return osPrefersDark ? 'dark' : 'light';
  return preference;
}

function backgroundColorFor(resolved) {
  return BACKGROUNDS[resolved] || BACKGROUNDS.dark;
}

module.exports = { readBuilderThemePreference, resolveBuilderTheme, backgroundColorFor, BACKGROUNDS };
