// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useMemo } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { FolderOpen, ChevronDown, Search, X, Loader2, Plus, ArrowRight, PenLine, Copy } from 'lucide-react'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { IMPORT_HINT } from '@/lib/importHint'
import { BUILDING_ACTION_HINT, isProjectBuilding } from '@/lib/projectActions'

const MAX_SIDEBAR_PROJECTS = 5

type Project = { id: string; name: string; port?: number; mtime?: number; status?: string }

interface SidebarProjectListProps {
  projectsList: Project[]
  projectsOpen: boolean
  setProjectsOpen: (open: boolean) => void
  openProject: (id: string) => void
  deleteProject: (id: string, e: React.MouseEvent) => void
  renameProject: (id: string, e: React.MouseEvent) => void
  duplicateProject: (id: string, e: React.MouseEvent) => void
  deletingProjects: Set<string>
  openImportDialog: () => void
  onViewAllProjects: () => void
}

export function SidebarProjectList({
  projectsList,
  projectsOpen,
  setProjectsOpen,
  openProject,
  deleteProject,
  renameProject,
  duplicateProject,
  deletingProjects,
  openImportDialog,
  onViewAllProjects,
}: SidebarProjectListProps) {
  const [searchQuery, setSearchQuery] = useState('')
  // Rename, duplicate and delete wait for a running first build to finish.
  const actionsLocked = (p: Project) => deletingProjects.has(p.id) || isProjectBuilding(p)
  const actionTitle = (p: Project, label: string) => (isProjectBuilding(p) ? `${label}: ${BUILDING_ACTION_HINT.toLowerCase()}` : label)
  const actionOpacity = (p: Project, whileDeleting: string) => deletingProjects.has(p.id)
    ? whileDeleting
    : isProjectBuilding(p) ? 'opacity-0 group-hover:opacity-40' : 'opacity-0 group-hover:opacity-100'

  const filteredProjects = useMemo(() => {
    if (!searchQuery.trim()) return projectsList.slice(0, MAX_SIDEBAR_PROJECTS)
    const q = searchQuery.toLowerCase()
    return projectsList.filter(p => p.name.toLowerCase().includes(q)).slice(0, MAX_SIDEBAR_PROJECTS)
  }, [projectsList, searchQuery])

  const hasMore = searchQuery.trim()
    ? projectsList.filter(p => p.name.toLowerCase().includes(searchQuery.toLowerCase())).length > MAX_SIDEBAR_PROJECTS
    : projectsList.length > MAX_SIDEBAR_PROJECTS

  return (
    <div data-tour="projects">
      <button
        onClick={() => setProjectsOpen(!projectsOpen)}
        className="w-full flex items-center justify-between px-3 py-2.5 rounded-lg hover:bg-surface-2 text-fg-70 hover:text-fg text-[14px] transition-colors"
      >
        <span className="flex items-center gap-3">
          <FolderOpen className="w-4 h-4 text-amber-400/70" />
          Projects
          {projectsList.length > 0 && (
            <span className="text-[11px] text-fg-30 bg-surface-2 px-1.5 py-0.5 rounded-full">
              {projectsList.length}
            </span>
          )}
        </span>
        <ChevronDown className={`w-3.5 h-3.5 transition-transform ${projectsOpen ? 'rotate-180' : ''}`} />
      </button>

      <AnimatePresence>
        {projectsOpen && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2 }}
            className="overflow-hidden"
          >
            <div className="mt-1 ml-3 pl-4 border-l border-line-2 space-y-1">
              {/* Search input */}
              {projectsList.length > 3 && (
                <div className="relative px-1 pb-1">
                  <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-3 h-3 text-fg-30" />
                  <input
                    type="text"
                    placeholder="Filter projects..."
                    value={searchQuery}
                    onChange={e => setSearchQuery(e.target.value)}
                    className="w-full h-7 pl-7 pr-6 bg-surface-1 border border-line-2 rounded-md text-[12px] text-fg-80 placeholder:text-fg-30 focus:outline-none focus:border-violet-500/40 transition-colors"
                  />
                  {searchQuery && (
                    <button onClick={() => setSearchQuery('')} className="absolute right-3 top-1/2 -translate-y-1/2">
                      <X className="w-3 h-3 text-fg-30 hover:text-fg-60" />
                    </button>
                  )}
                </div>
              )}

              {/* Project items */}
              {filteredProjects.length === 0 ? (
                <p className="px-3 py-2 text-[12px] text-fg-30 italic">
                  {searchQuery ? 'No matches' : 'No projects yet'}
                </p>
              ) : (
                filteredProjects.map((p, i) => (
                  <motion.div
                    key={p.id}
                    initial={{ opacity: 0, x: -8 }}
                    animate={{ opacity: 1, x: 0 }}
                    transition={{ delay: i * 0.03 }}
                    className={`group flex items-center ${deletingProjects.has(p.id) ? 'opacity-50' : ''}`}
                  >
                    <button
                      onClick={() => !deletingProjects.has(p.id) && openProject(p.id)}
                      className="flex-1 flex items-center px-3 py-1.5 rounded-lg hover:bg-amber-500/10 text-[13px] text-fg-70 hover:text-amber-300 text-left transition-colors"
                    >
                      {deletingProjects.has(p.id) && (
                        <Loader2 className="w-3 h-3 mr-2 animate-spin text-red-400" />
                      )}
                      <span className="truncate">{p.name}</span>
                    </button>
                    <button
                      onClick={e => renameProject(p.id, e)}
                      className={`p-1 rounded-md hover:bg-violet-500/20 text-fg-40 hover:text-violet-400 transition-all disabled:cursor-not-allowed ${
                        actionOpacity(p, 'opacity-0')
                      }`}
                      disabled={actionsLocked(p)}
                      title={actionTitle(p, 'Rename project')}
                    >
                      <PenLine className="w-3 h-3" />
                    </button>
                    <button
                      onClick={e => duplicateProject(p.id, e)}
                      className={`p-1 rounded-md hover:bg-violet-500/20 text-fg-40 hover:text-violet-400 transition-all disabled:cursor-not-allowed ${
                        actionOpacity(p, 'opacity-0')
                      }`}
                      disabled={actionsLocked(p)}
                      title={actionTitle(p, 'Duplicate project')}
                    >
                      <Copy className="w-3 h-3" />
                    </button>
                    <button
                      onClick={e => deleteProject(p.id, e)}
                      title={actionTitle(p, 'Delete project')}
                      className={`p-1 rounded-md hover:bg-red-500/20 text-fg-40 hover:text-red-400 transition-all disabled:cursor-not-allowed ${
                        actionOpacity(p, 'opacity-100')
                      }`}
                      disabled={actionsLocked(p)}
                    >
                      {deletingProjects.has(p.id) ? (
                        <Loader2 className="w-3 h-3 animate-spin text-red-400" />
                      ) : (
                        <X className="w-3 h-3" />
                      )}
                    </button>
                  </motion.div>
                ))
              )}

              {/* View all link */}
              {hasMore && (
                <button
                  onClick={onViewAllProjects}
                  className="w-full flex items-center justify-between px-3 py-1.5 text-[12px] text-violet-400/70 hover:text-violet-400 transition-colors rounded-lg hover:bg-violet-500/10"
                >
                  <span>View all projects</span>
                  <ArrowRight className="w-3 h-3" />
                </button>
              )}

              {/* Import button */}
              <Tooltip>
                <TooltipTrigger asChild>
                  <button
                    onClick={openImportDialog}
                    className="w-full flex items-center justify-center gap-1.5 px-2 py-1.5 rounded-lg border border-dashed border-line-3 hover:border-violet-500/40 hover:bg-violet-500/10 text-[11px] text-fg-40 hover:text-violet-400 transition-all mt-1"
                  >
                    <Plus className="w-3 h-3" />
                    Import Existing Project
                  </button>
                </TooltipTrigger>
                <TooltipContent side="right" className="bg-elevated border-line-2 text-fg text-xs max-w-[260px]">
                  {IMPORT_HINT}
                </TooltipContent>
              </Tooltip>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
