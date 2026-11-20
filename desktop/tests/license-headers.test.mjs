// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { it } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const desktop = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
const HEADER = '// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n// SPDX-License-Identifier: Apache-2.0\n';

it('every desktop source and test file starts with the license header', () => {
  const files = [
    ...fs.readdirSync(desktop).filter(f => f.endsWith('.js')),
    ...['tests', 'tests/helpers', 'scripts'].flatMap(dir =>
      fs.existsSync(path.join(desktop, dir))
        ? fs.readdirSync(path.join(desktop, dir)).filter(f => /\.(m?js|cjs)$/.test(f)).map(f => `${dir}/${f}`)
        : []),
  ];
  assert.ok(files.length > 20, `found ${files.length} files`);
  const missing = files.filter(f => !fs.readFileSync(path.join(desktop, f), 'utf8').replace(/^#!.*\n/, '').startsWith(HEADER));
  assert.deepEqual(missing, []);
});
