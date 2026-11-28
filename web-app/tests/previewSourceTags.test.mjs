// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import path from 'node:path'
import { test } from 'node:test'
import ncfbSourceTags from '../../template/frontend-template/ncfb-source-tags.mjs'

const requireTemplate = createRequire(new URL('../../template/frontend-template/package.json', import.meta.url))
const { parse } = requireTemplate('@babel/parser')
const file = 'src/pages/RosterPage.tsx'

function transform(source) {
  const parseTsx = code => parse(code, { sourceType: 'module', plugins: ['jsx', 'typescript'] })
  parseTsx(source)
  const result = ncfbSourceTags().transform(source, path.resolve(file))
  assert.ok(result, 'the inspector tagged the component')
  parseTsx(result.code)
  return result.code
}

test('tags the roster table after its TSX type argument and preserves its props', () => {
  const source = `const roster = (
        <Table<RosterRow>
          items={sorted}
          columnDefinitions={columns}
          trackBy="id"
        />
      )`
  assert.equal(transform(source), source.replace('<Table<RosterRow>', `<Table<RosterRow> data-ncfb-loc="${file}:2:8"`))
})

test('an ordinary component still gets its original location and literal-text marker', () => {
  const source = 'const header = <Header variant="h2">Sign-ups</Header>'
  assert.equal(transform(source), source.replace('<Header', `<Header data-ncfb-loc="${file}:1:15" data-ncfb-text="children"`))
})
