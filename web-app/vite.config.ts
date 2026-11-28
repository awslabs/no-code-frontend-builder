// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'path'

// No license banner on the built chunks: most are entirely third-party code
// (Mermaid, KaTeX, Shiki grammars) that an Amazon copyright line would
// misattribute. The app ships LICENSE, NOTICE and THIRD_PARTY_LICENSES.md.

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: './', // Use relative paths for Electron
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
})
