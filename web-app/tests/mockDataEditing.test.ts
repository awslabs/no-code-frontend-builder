// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { test } from 'node:test'
import { coerce, commitValueEdit, updateAtPath, type Json, type ValueEdit } from '../src/lib/mockDataEditing.ts'

test('raw edits use the starting type only at commit', () => {
  const data: Json = { count: 2, enabled: true }
  const numberEdit: ValueEdit = { key: '["count"]', path: ['count'], type: 'number', value: '-' }
  for (const value of ['-', '-1', '-1.', '-1.5']) {
    numberEdit.value = value
    assert.equal(data.count, 2)
    assert.equal(numberEdit.type, 'number')
  }
  assert.deepEqual(commitValueEdit(data, numberEdit), { count: -1.5, enabled: true })
  const boolEdit: ValueEdit = { key: '["enabled"]', path: ['enabled'], type: 'boolean', value: 'f' }
  boolEdit.value = 'false'
  assert.deepEqual(commitValueEdit(data, boolEdit), { count: 2, enabled: false })
})

test('commits root primitives, nested arrays, and object keys without mutation', () => {
  for (const initial of [0, true, null, 'initial']) {
    assert.equal(commitValueEdit(initial, { key: '[]', path: [], type: 'number', value: '-1.5' }), -1.5)
  }
  const data = { records: [{ nested: { enabled: true } }], untouched: { count: 1 } }
  const next = updateAtPath(data, ['records', 0, 'nested', 'enabled'], false)
  assert.deepEqual(next, { records: [{ nested: { enabled: false } }], untouched: { count: 1 } })
  assert.equal(data.records[0].nested.enabled, true)
  assert.deepEqual(updateAtPath({ 'a.b': 1 }, ['a.b'], 2), { 'a.b': 2 })
  const special = JSON.parse('{"__proto__":1}') as Json
  assert.deepEqual(updateAtPath(special, ['__proto__'], 2), JSON.parse('{"__proto__":2}'))
  assert.equal(commitValueEdit(data, null), data)
  assert.deepEqual(updateAtPath([{ count: 1 }, {}], [1, 'count'], 2), [{ count: 1 }, { count: 2 }])
})

test('empty, string, mixed, and invalid numeric values retain existing coercion behavior', () => {
  assert.equal(coerce('', 'number'), null)
  assert.equal(coerce('1.', 'number'), 1)
  assert.equal(coerce('1e3', 'number'), 1000)
  assert.equal(coerce('Infinity', 'number'), 'Infinity')
  assert.equal(coerce('false', 'string'), 'false')
  assert.equal(coerce('42', 'mixed'), '42')
  assert.equal(coerce('FALSE', 'boolean'), false)
  assert.equal(coerce('not a boolean', 'boolean'), 'not a boolean')
})
