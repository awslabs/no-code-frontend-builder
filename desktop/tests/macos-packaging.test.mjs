// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const desktop = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');

describe('macOS packaging', () => {
  it('creates a compressed read-only DMG', () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(desktop, 'package.json'), 'utf8'));
    assert.equal(pkg.build.dmg.format, 'UDZO');
  });
});
