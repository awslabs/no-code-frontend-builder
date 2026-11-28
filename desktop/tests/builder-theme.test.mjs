// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const require = createRequire(import.meta.url);
const { readBuilderThemePreference, resolveBuilderTheme, backgroundColorFor } = require('../builder-theme.js');

const tmp = (body) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ncfb-theme-'));
  if (body !== undefined) fs.writeFileSync(path.join(dir, 'settings.json'), body);
  return dir;
};

describe('builder theme pre-paint', () => {
  it('reads the three valid preferences from settings.json', () => {
    for (const v of ['dark', 'light', 'system']) {
      assert.equal(readBuilderThemePreference(tmp(JSON.stringify({ builder_theme: v }))), v);
    }
  });
  it('falls back to system when the file is missing, malformed, or holds another value', () => {
    assert.equal(readBuilderThemePreference(tmp()), 'system');
    assert.equal(readBuilderThemePreference(tmp('{not json')), 'system');
    assert.equal(readBuilderThemePreference(tmp(JSON.stringify({ builder_theme: 'auto' }))), 'system');
    assert.equal(readBuilderThemePreference(tmp(JSON.stringify({}))), 'system');
  });
  it('resolves system through the OS preference and paints the matching background', () => {
    assert.equal(resolveBuilderTheme('system', true), 'dark');
    assert.equal(resolveBuilderTheme('system', false), 'light');
    assert.equal(resolveBuilderTheme('light', true), 'light');
    assert.equal(backgroundColorFor('light'), '#f7f7f8');
    assert.equal(backgroundColorFor('dark'), '#111111');
    assert.equal(backgroundColorFor('bogus'), '#111111');
  });
});
