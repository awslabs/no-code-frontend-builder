// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The import-existing-project wizard, extracted verbatim from App.tsx: modal
// state, folder selection (Electron dialog or web path input), the Kiro
// analyze stream, and the import-and-open flow. Cross-cutting App state is
// reached through a lazily-evaluated deps getter so every read happens at
// invocation time with the current render's values — exactly the closure
// semantics the inline functions had.

import { useState } from 'react'
import { api } from '@/lib/api'
import { readSseStream } from '@/lib/sse'
import type { ProjectConfig, StreamEvent } from '@/types/api'

export type ImportWizardDeps = {
  apiUrl: string
  setProjectsList: (list: { id: string, name: string, port?: number, mtime?: number }[]) => void
  openProject: (projectId: string) => void
}

export function useImportWizard(getDeps: () => ImportWizardDeps) {
  // Import project state
  const [importPath, setImportPath] = useState('')
  const [importConfig, setImportConfig] = useState<ProjectConfig | null>(null)
  const [importAnalyzing, setImportAnalyzing] = useState(false)
  const [importError, setImportError] = useState<string | null>(null)
  const [importCopyMode, setImportCopyMode] = useState(false)
  const [showImportModal, setShowImportModal] = useState(false)

  const openImportDialog = async () => {
    // Import is disabled on Windows for now: the imported-project start path
    // can't launch npm.cmd.
    const isWin = window.noCodeFrontendBuilder?.platform === 'win32' || navigator.platform?.startsWith('Win')
    if (isWin) {
      alert('Import Existing Project is not yet available on Windows.\n\nFor now, please create projects directly in No-Code Frontend Builder.')
      return
    }
    // Check if running in Electron
    if (window.noCodeFrontendBuilder?.selectFolder) {
      const path = await window.noCodeFrontendBuilder.selectFolder()
      if (path) {
        setImportPath(path)
        setShowImportModal(true)
        analyzeProject(path)
      }
    } else {
      // Web fallback - show modal with path input
      setShowImportModal(true)
      setImportPath('')
      setImportConfig(null)
      setImportError(null)
    }
  }

  const analyzeProject = async (path: string) => {
    if (!path.trim()) return

    setImportAnalyzing(true)
    setImportError(null)
    setImportConfig(null)

    try {
      const response = await api.projects.analyzeStream(getDeps().apiUrl, path)
      if (!response.ok) {
        const body = await response.json().catch(() => null)
        setImportError(typeof body?.error === 'string' ? body.error : `Project analysis failed (HTTP ${response.status}).`)
        return
      }

      await readSseStream<StreamEvent>(response, data => {
        if (data.status === 'complete' && data.config) {
          setImportConfig(data.config)
        }
        if (data.error) {
          setImportError(data.error)
        }
      })
    } catch (error) {
      setImportError(`Failed to analyze project: ${error}`)
    } finally {
      setImportAnalyzing(false)
    }
  }

  const importProject = async () => {
    const deps = getDeps()
    if (!importPath || !importConfig) return

    try {
      const { data } = await api.projects.import(deps.apiUrl, {
        path: importPath,
        name: importConfig.name,
        config: importConfig,
        copy: importCopyMode
      })

      if (data.error) {
        setImportError(data.error)
        return
      }

      // Close modal and open the project
      setShowImportModal(false)
      setImportPath('')
      setImportConfig(null)

      // Refresh projects list
      deps.setProjectsList((await api.projects.list(deps.apiUrl)).data)

      // Open the imported project
      deps.openProject(data.project_id)

    } catch (error) {
      setImportError(`Failed to import project: ${error}`)
    }
  }

  const closeImportModal = () => {
    setShowImportModal(false)
    setImportPath('')
    setImportConfig(null)
    setImportError(null)
    setImportAnalyzing(false)
  }

  return {
    importPath, setImportPath,
    importConfig,
    importAnalyzing,
    importError,
    importCopyMode, setImportCopyMode,
    showImportModal,
    openImportDialog,
    analyzeProject,
    importProject,
    closeImportModal,
  }
}
