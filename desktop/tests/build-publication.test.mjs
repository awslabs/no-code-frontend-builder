// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const pkg = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));

for (const name of ['build', 'build:mac', 'build:win', 'build:all', 'pack']) {
  test(`${name} explicitly disables artifact publishing`, () => {
    const args = pkg.scripts[name].split(/\s+/);
    assert.equal(args[0], 'electron-builder');
    assert.equal(args.filter(arg => arg === '--publish').length, 1);
    assert.equal(args[args.indexOf('--publish') + 1], 'never');
    assert.ok(!args.some(arg => arg === '-p' || arg.startsWith('--publish=')));
  });
}
