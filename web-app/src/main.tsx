// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { applyStoredBuilderThemeBeforePaint } from './lib/builderTheme'

// Put the builder's colour scheme on <html> before the first paint, from the
// localStorage mirror of the preference (or the OS when nothing is stored).
// App reconciles with the server-side setting once it has loaded.
applyStoredBuilderThemeBeforePaint()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
