// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React from 'react'
import { createRoot } from 'react-dom/client'
import { MockDataPanel } from '../src/components/MockDataPanel'
import '../src/index.css'

const root = createRoot(document.getElementById('root')!)
let projectId = 'one'
const render = () => root.render(React.createElement(MockDataPanel, {
  apiUrl: '/test-api', projectId, busy: false, initialFile: 'sample.json',
  onSaved: () => {}, onClose: () => {}, onRequestMigration: () => {},
}))
window.addEventListener('mount-panel', event => {
  projectId = (event as CustomEvent<string>).detail
  render()
})
render()
