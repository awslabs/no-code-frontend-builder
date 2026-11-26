// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { isProjectBuilding, selectableProjectIds, selectionIncludesBuilding } from '../src/lib/projectActions.ts'

const projects = [
  { id: 'done', status: 'built' },
  { id: 'running', status: 'building' },
  { id: 'imported', status: 'imported' },
  { id: 'legacy' },
]

test('only a project whose first build is running counts as building', () => {
  assert.deepEqual(projects.filter(isProjectBuilding).map(p => p.id), ['running'])
})

test('select all for bulk delete leaves out a building project', () => {
  assert.deepEqual(selectableProjectIds(projects), ['done', 'imported', 'legacy'])
})

test('a selection that includes a building project is detected', () => {
  assert.equal(selectionIncludesBuilding(projects, new Set(['done', 'legacy'])), false)
  assert.equal(selectionIncludesBuilding(projects, new Set(['done', 'running'])), true)
  assert.equal(selectionIncludesBuilding(projects, new Set()), false)
})

// The list components render from these helpers; pin that every rename,
// duplicate, delete and select control is disabled for a building project,
// and that select-all goes through selectableProjectIds.
test('project lists disable rename, duplicate, delete and selection while building', () => {
  const sidebar = readFileSync('src/components/SidebarProjectList.tsx', 'utf8')
  assert.equal(sidebar.match(/disabled=\{actionsLocked\(p\)\}/g)?.length, 3)
  assert.match(sidebar, /actionsLocked = \(p: Project\) => deletingProjects\.has\(p\.id\) \|\| isProjectBuilding\(p\)/)

  const dashboard = readFileSync('src/components/ProjectsDashboard.tsx', 'utf8')
  // Card and row: rename, duplicate, delete and the select checkbox.
  assert.equal(dashboard.match(/disabled=\{building\}/g)?.length, 8)
  assert.match(dashboard, /disabled=\{deletingProjects\.size > 0 \|\| selectionBuilding\}/)

  const app = readFileSync('src/App.tsx', 'utf8')
  assert.match(app, /setSelectedProjects\(new Set\(selectableProjectIds\(projectsList\)\)\)/)
})
