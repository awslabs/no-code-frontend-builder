// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const HEADER = '// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n// SPDX-License-Identifier: Apache-2.0\n'

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap(e =>
    e.isDirectory() ? walk(join(dir, e.name)) : /\.(ts|tsx)$/.test(e.name) ? [join(dir, e.name)] : [])
}

test('every web-app source and test file starts with the license header', () => {
  const files = [...walk('src'), ...walk('tests')]
  assert.ok(files.length > 50, `found ${files.length} files`)
  const missing = files.filter(f => !readFileSync(f, 'utf8').startsWith(HEADER))
  assert.deepEqual(missing, [])
})
