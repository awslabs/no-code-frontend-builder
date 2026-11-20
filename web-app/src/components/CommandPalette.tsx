// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useEffect, useRef, useMemo, useCallback } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { Search, FolderOpen, CornerDownLeft } from 'lucide-react'

type Project = { id: string; name: string; port?: number; mtime?: number }

interface CommandPaletteProps {
  isOpen: boolean
  onClose: () => void
  projectsList: Project[]
  openProject: (id: string) => void
}

export function CommandPalette({ isOpen, onClose, projectsList, openProject }: CommandPaletteProps) {
  const [query, setQuery] = useState('')
  const [selectedIndex, setSelectedIndex] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)

  const filtered = useMemo(() => {
    if (!query.trim()) return projectsList
    const q = query.toLowerCase()
    return projectsList.filter(p => p.name.toLowerCase().includes(q))
  }, [projectsList, query])

  // Reset on open
  useEffect(() => {
    if (isOpen) {
      // Use requestAnimationFrame to avoid setState in effect body
      requestAnimationFrame(() => {
        setQuery('')
        setSelectedIndex(0)
      })
      setTimeout(() => inputRef.current?.focus(), 50)
    }
  }, [isOpen])

  // Reset selection when results change
  const prevFilteredLength = useRef(filtered.length)
  useEffect(() => {
    if (filtered.length !== prevFilteredLength.current) {
      prevFilteredLength.current = filtered.length
      requestAnimationFrame(() => setSelectedIndex(0))
    }
  }, [filtered.length])

  const handleSelect = useCallback((project: Project) => {
    onClose()
    openProject(project.id)
  }, [onClose, openProject])

  // Keyboard navigation
  useEffect(() => {
    if (!isOpen) return
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose()
      } else if (e.key === 'ArrowDown') {
        e.preventDefault()
        setSelectedIndex(i => Math.min(i + 1, filtered.length - 1))
      } else if (e.key === 'ArrowUp') {
        e.preventDefault()
        setSelectedIndex(i => Math.max(i - 1, 0))
      } else if (e.key === 'Enter' && filtered[selectedIndex]) {
        e.preventDefault()
        handleSelect(filtered[selectedIndex])
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [isOpen, filtered, selectedIndex, onClose, handleSelect])

  // Global Cmd+K listener
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault()
        if (isOpen) onClose()
        // Parent handles opening
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [isOpen, onClose])

  return (
    <AnimatePresence>
      {isOpen && (
        <>
          {/* Backdrop */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.15 }}
            className="fixed inset-0 bg-scrim backdrop-blur-sm z-50"
            onClick={onClose}
          />

          {/* Palette */}
          <motion.div
            initial={{ opacity: 0, y: -20, scale: 0.95 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -20, scale: 0.95 }}
            transition={{ duration: 0.2, ease: [0.16, 1, 0.3, 1] }}
            className="fixed top-[20%] left-1/2 -translate-x-1/2 w-full max-w-lg z-50"
          >
            <div className="mx-4 bg-elevated border border-line-2 rounded-2xl shadow-2xl shadow-black/20 overflow-hidden">
              {/* Search input */}
              <div className="flex items-center gap-3 px-4 py-3 border-b border-line-1">
                <Search className="w-5 h-5 text-fg-30 flex-shrink-0" />
                <input
                  ref={inputRef}
                  type="text"
                  placeholder="Search projects..."
                  value={query}
                  onChange={e => setQuery(e.target.value)}
                  className="flex-1 bg-transparent text-[15px] text-fg placeholder:text-fg-30 focus:outline-none"
                />
                <kbd className="hidden sm:flex items-center gap-1 px-2 py-0.5 bg-surface-2 border border-line-2 rounded-md text-[11px] text-fg-30">
                  esc
                </kbd>
              </div>

              {/* Results */}
              <div className="max-h-[300px] overflow-y-auto py-2">
                {filtered.length === 0 ? (
                  <div className="px-4 py-8 text-center">
                    <p className="text-[14px] text-fg-30">No projects found</p>
                    <p className="text-[12px] text-fg-20 mt-1">Try a different search term</p>
                  </div>
                ) : (
                  filtered.map((p, i) => (
                    <button
                      key={p.id}
                      onClick={() => handleSelect(p)}
                      onMouseEnter={() => setSelectedIndex(i)}
                      className={`w-full flex items-center gap-3 px-4 py-2.5 text-left transition-colors ${
                        i === selectedIndex
                          ? 'bg-violet-600/20 text-white'
                          : 'text-fg-60 hover:bg-surface-1'
                      }`}
                    >
                      <div className={`w-8 h-8 rounded-lg bg-gradient-to-br from-amber-600/30 to-orange-600/30 flex items-center justify-center flex-shrink-0 ${
                        i === selectedIndex ? 'ring-1 ring-violet-500/40' : ''
                      }`}>
                        <FolderOpen className="w-4 h-4 text-amber-400/60" />
                      </div>
                      <span className="flex-1 text-[14px] truncate">{p.name}</span>
                      {i === selectedIndex && (
                        <CornerDownLeft className="w-4 h-4 text-violet-400/60 flex-shrink-0" />
                      )}
                    </button>
                  ))
                )}
              </div>

              {/* Footer */}
              <div className="flex items-center gap-4 px-4 py-2.5 border-t border-line-1 text-[11px] text-fg-20">
                <span className="flex items-center gap-1">
                  <kbd className="px-1.5 py-0.5 bg-surface-2 border border-line-2 rounded text-[10px]">↑↓</kbd>
                  navigate
                </span>
                <span className="flex items-center gap-1">
                  <kbd className="px-1.5 py-0.5 bg-surface-2 border border-line-2 rounded text-[10px]">↵</kbd>
                  open
                </span>
                <span className="flex items-center gap-1">
                  <kbd className="px-1.5 py-0.5 bg-surface-2 border border-line-2 rounded text-[10px]">esc</kbd>
                  close
                </span>
              </div>
            </div>
          </motion.div>
        </>
      )}
    </AnimatePresence>
  )
}
