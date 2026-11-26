// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const HEADER = '// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.\n// SPDX-License-Identifier: Apache-2.0\n'

// These components were copied from shadcn/ui (MIT) and modified here. Their
// header keeps the upstream copyright and states the modifications separately;
// THIRD_PARTY_LICENSES.md carries the upstream license text.
const SHADCN_HEADER = [
  '// Copyright (c) 2023 shadcn',
  '// Modifications Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.',
  '// SPDX-License-Identifier: MIT AND Apache-2.0',
  '//',
  '// Adapted from shadcn/ui (https://github.com/shadcn-ui/ui), which is licensed',
  '// under the MIT License; THIRD_PARTY_LICENSES.md has its full text. The',
  '// modifications are licensed under Apache-2.0.',
  '',
].join('\n')

const SHADCN_FILES = [
  'src/components/ui/button-variants.ts',
  'src/components/ui/button.tsx',
  'src/components/ui/dialog.tsx',
  'src/components/ui/input.tsx',
  'src/components/ui/select.tsx',
  'src/components/ui/textarea.tsx',
  'src/components/ui/tooltip.tsx',
].map(f => join(...f.split('/')))

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap(e =>
    e.isDirectory() ? walk(join(dir, e.name)) : /\.(ts|tsx)$/.test(e.name) ? [join(dir, e.name)] : [])
}

test('every web-app source and test file starts with the license header', () => {
  const files = [...walk('src'), ...walk('tests')]
  assert.ok(files.length > 50, `found ${files.length} files`)
  const missing = files.filter(f => !SHADCN_FILES.includes(f) && !readFileSync(f, 'utf8').startsWith(HEADER))
  assert.deepEqual(missing, [])
})

test('the components copied from shadcn/ui keep its copyright and license in their header', () => {
  const files = walk('src')
  assert.deepEqual(SHADCN_FILES.filter(f => !files.includes(f)), [], 'listed copied files that no longer exist')
  const wrong = SHADCN_FILES.filter(f => !readFileSync(f, 'utf8').startsWith(SHADCN_HEADER))
  assert.deepEqual(wrong, [])
  // Nothing else may name shadcn as its source in its header without being listed here.
  const headerComment = (f: string) => {
    const lines = readFileSync(f, 'utf8').split('\n')
    const end = lines.findIndex(line => !line.startsWith('//'))
    return lines.slice(0, end < 0 ? lines.length : end).join('\n')
  }
  const unlisted = files.filter(f => !SHADCN_FILES.includes(f) && /shadcn/i.test(headerComment(f)))
  assert.deepEqual(unlisted, [])
})

test('THIRD_PARTY_LICENSES.md attributes the copied shadcn/ui components with the full MIT notice', () => {
  const notices = readFileSync(join('..', 'THIRD_PARTY_LICENSES.md'), 'utf8')
  const start = notices.indexOf('\n### shadcn/ui\n')
  assert.ok(start >= 0, 'THIRD_PARTY_LICENSES.md has no shadcn/ui entry')
  const end = notices.indexOf('\n## ', start + 1)
  const entry = notices.slice(start, end < 0 ? notices.length : end)
  assert.match(entry, /\n- shadcn\/ui; version \S+ -- https:\/\/github\.com\/shadcn-ui\/ui\//)
  for (const f of SHADCN_FILES) {
    assert.ok(entry.includes(`- \`web-app/${f.split(/[\\/]/).join('/')}\``), `${f} is not listed in the shadcn/ui entry`)
  }
  assert.ok(entry.includes('License: MIT'))
  assert.ok(entry.includes('MIT License\n\nCopyright (c) 2023 shadcn\n\nPermission is hereby granted, free of charge'))
  assert.ok(entry.includes('The above copyright notice and this permission notice shall be included in all\n'
    + 'copies or substantial portions of the Software.'))
})
