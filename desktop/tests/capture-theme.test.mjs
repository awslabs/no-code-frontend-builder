// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Tests for the colour-scheme script injected into captured pages.
//
// Bulk capture used to toggle only the `dark` class, and only for dark mode.
// That under-captured two ways: Chakra and Cloudscape never switched (they
// read data-theme and body classes), and a *light* capture of a project whose
// index.html ships class="dark" captured the dark theme, because light was
// implemented as "do nothing".

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { themeScript } = require('../capture.js');

test('no script when no scheme was requested', () => {
  // Capture whatever the app defaults to.
  assert.equal(themeScript(undefined), '');
  assert.equal(themeScript(null), '');
});

test('an unknown scheme is ignored rather than injected', () => {
  assert.equal(themeScript('sepia'), '');
  assert.equal(themeScript(''), '');
});

test('dark sets every hook the generated-app theme contract defines', () => {
  const s = themeScript('dark');
  assert.match(s, /classList\.toggle\('dark',true\)/);
  assert.match(s, /setAttribute\('data-theme','dark'\)/);
  assert.match(s, /colorScheme='dark'/);
  assert.match(s, /awsui-dark-mode',true/, 'Cloudscape body class missing');
  assert.match(s, /chakra-ui-dark',true/, 'Chakra dark body class missing');
  assert.match(s, /chakra-ui-light',false/, 'Chakra light body class not cleared');
});

test('light actively clears dark rather than doing nothing', () => {
  // The regression that made light captures of a dark-default project wrong.
  const s = themeScript('light');
  assert.match(s, /classList\.toggle\('dark',false\)/);
  assert.match(s, /setAttribute\('data-theme','light'\)/);
  assert.match(s, /colorScheme='light'/);
  assert.match(s, /awsui-dark-mode',false/);
  assert.match(s, /chakra-ui-dark',false/);
  assert.match(s, /chakra-ui-light',true/);
});

test('the script is self-contained and guards a missing body', () => {
  for (const mode of ['dark', 'light']) {
    const s = themeScript(mode);
    assert.ok(s.startsWith('(function(){'), 'must not leak globals into the page');
    assert.ok(s.endsWith('})();'), 'must be an invoked expression');
    assert.match(s, /if\(document\.body\)/, 'body may not exist yet at injection time');
  }
});

test('the script parses as JavaScript', () => {
  // It is handed to executeJavaScript as a string, so a syntax error would
  // only ever surface as a silently unthemed screenshot.
  for (const mode of ['dark', 'light']) {
    assert.doesNotThrow(() => new Function(themeScript(mode)));
  }
});
