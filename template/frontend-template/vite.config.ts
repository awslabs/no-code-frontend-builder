// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import ncfbInspector from './ncfb-inspector.mjs'
import ncfbA11y from './ncfb-a11y.mjs'
import ncfbErrors from './ncfb-errors.mjs'
import ncfbSourceTags from './ncfb-source-tags.mjs'

export default defineConfig({
  // Framing policy (who may put the preview in an <iframe>) is set by the
  // ncfb-inspector plugin so existing projects pick it up on refresh.
  plugins: [ncfbSourceTags(), react(), ncfbInspector(), ncfbA11y(), ncfbErrors()],
  optimizeDeps: {
    force: true,
  },
})
