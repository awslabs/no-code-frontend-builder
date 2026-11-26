// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useMemo } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { IMPORT_HINT } from '@/lib/importHint'
import { BUILDING_ACTION_HINT, isProjectBuilding, selectableProjectIds, selectionIncludesBuilding } from '@/lib/projectActions'
import {
  Search, FolderOpen, Trash2, ArrowLeft, Upload, Clock,
  LayoutGrid, List, Loader2, SortAsc, SortDesc,
  CheckSquare, Square, X, PenLine, Copy
} from 'lucide-react'

type Project = { id: string; name: string; port?: number; mtime?: number; status?: string }
type SortMode = 'recent' | 'name-asc' | 'name-desc'
type ViewMode = 'grid' | 'list'

interface ProjectsDashboardProps {
  projectsList: Project[]
  openProject: (id: string) => void
  deleteProject: (id: string, e: React.MouseEvent) => void
  renameProject: (id: string, e: React.MouseEvent) => void
  duplicateProject: (id: string, e: React.MouseEvent) => void
  deletingProjects: Set<string>
  openImportDialog: () => void
  onBack: () => void
  deleteSelectedProjects: () => void
  selectAllProjects: () => void
  deselectAllProjects: () => void
  toggleProjectSelection: (id: string, e: React.MouseEvent) => void
  selectedProjects: Set<string>
  selectMode: boolean
  setSelectMode: (mode: boolean) => void
  setSelectedProjects: (projects: Set<string>) => void
}

// Color palettes for gradient meshes — each project gets a unique one
const COLOR_PALETTES = [
  ['#7c3aed', '#4f46e5', '#6366f1', '#818cf8'], // violet-indigo
  ['#d97706', '#ea580c', '#f59e0b', '#fbbf24'], // amber-orange
  ['#059669', '#0d9488', '#10b981', '#34d399'], // emerald-teal
  ['#e11d48', '#db2777', '#f43f5e', '#fb7185'], // rose-pink
  ['#0891b2', '#2563eb', '#06b6d4', '#38bdf8'], // cyan-blue
  ['#c026d3', '#9333ea', '#d946ef', '#e879f9'], // fuchsia-purple
  ['#65a30d', '#16a34a', '#84cc16', '#a3e635'], // lime-green
  ['#0284c7', '#4f46e5', '#0ea5e9', '#7dd3fc'], // sky-indigo
]

function hashName(name: string): number {
  let hash = 0
  for (let i = 0; i < name.length; i++) hash = name.charCodeAt(i) + ((hash << 5) - hash)
  return Math.abs(hash)
}

function getColors(name: string) {
  return COLOR_PALETTES[hashName(name) % COLOR_PALETTES.length]
}

// Seeded animation offsets so each card flows differently
function getAnimOffsets(name: string) {
  const h = hashName(name)
  return {
    dur1: 6 + (h % 5),
    dur2: 8 + ((h >> 3) % 5),
    dur3: 7 + ((h >> 6) % 4),
    x1: 20 + (h % 30),
    y1: 15 + ((h >> 2) % 25),
    x2: 50 + ((h >> 4) % 30),
    y2: 40 + ((h >> 5) % 30),
  }
}

/* ─── Animated Gradient Mesh SVG ─── */
function GradientMesh({ name, className }: { name: string; className?: string }) {
  const colors = getColors(name)
  const a = getAnimOffsets(name)
  const id = `mesh-${hashName(name)}`

  return (
    <svg
      viewBox="0 0 200 120"
      className={className}
      preserveAspectRatio="xMidYMid slice"
      xmlns="http://www.w3.org/2000/svg"
    >
      <defs>
        <radialGradient id={`${id}-g1`} cx="30%" cy="40%" r="60%">
          <stop offset="0%" stopColor={colors[0]} stopOpacity="0.8" />
          <stop offset="100%" stopColor={colors[0]} stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${id}-g2`} cx="70%" cy="30%" r="50%">
          <stop offset="0%" stopColor={colors[1]} stopOpacity="0.7" />
          <stop offset="100%" stopColor={colors[1]} stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${id}-g3`} cx="50%" cy="70%" r="55%">
          <stop offset="0%" stopColor={colors[2]} stopOpacity="0.6" />
          <stop offset="100%" stopColor={colors[2]} stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${id}-g4`} cx="80%" cy="60%" r="45%">
          <stop offset="0%" stopColor={colors[3]} stopOpacity="0.5" />
          <stop offset="100%" stopColor={colors[3]} stopOpacity="0" />
        </radialGradient>
      </defs>
      <rect width="200" height="120" fill="#0a0a0a" />
      <circle cx={a.x1} cy={a.y1} r="80" fill={`url(#${id}-g1)`}>
        <animate attributeName="cx" values={`${a.x1};${a.x1 + 40};${a.x1}`} dur={`${a.dur1}s`} repeatCount="indefinite" />
        <animate attributeName="cy" values={`${a.y1};${a.y1 + 30};${a.y1}`} dur={`${a.dur2}s`} repeatCount="indefinite" />
      </circle>
      <circle cx={a.x2} cy={a.y2} r="70" fill={`url(#${id}-g2)`}>
        <animate attributeName="cx" values={`${a.x2};${a.x2 - 35};${a.x2}`} dur={`${a.dur2}s`} repeatCount="indefinite" />
        <animate attributeName="cy" values={`${a.y2};${a.y2 - 25};${a.y2}`} dur={`${a.dur1}s`} repeatCount="indefinite" />
      </circle>
      <circle cx="100" cy="60" r="90" fill={`url(#${id}-g3)`}>
        <animate attributeName="cx" values="100;130;100" dur={`${a.dur3}s`} repeatCount="indefinite" />
        <animate attributeName="cy" values="60;40;60" dur={`${a.dur1}s`} repeatCount="indefinite" />
      </circle>
      <circle cx="150" cy="80" r="60" fill={`url(#${id}-g4)`}>
        <animate attributeName="cx" values="150;120;150" dur={`${a.dur2}s`} repeatCount="indefinite" />
        <animate attributeName="cy" values="80;100;80" dur={`${a.dur3}s`} repeatCount="indefinite" />
      </circle>
    </svg>
  )
}

/* ─── Small avatar mesh for list rows ─── */
function MeshAvatar({ name }: { name: string }) {
  const colors = getColors(name)
  const id = `av-${hashName(name)}`
  return (
    <svg viewBox="0 0 40 40" className="w-10 h-10 rounded-xl flex-shrink-0" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <radialGradient id={`${id}-a`} cx="30%" cy="30%" r="70%">
          <stop offset="0%" stopColor={colors[0]} stopOpacity="0.9" />
          <stop offset="100%" stopColor={colors[1]} stopOpacity="0.3" />
        </radialGradient>
        <radialGradient id={`${id}-b`} cx="70%" cy="70%" r="60%">
          <stop offset="0%" stopColor={colors[2]} stopOpacity="0.8" />
          <stop offset="100%" stopColor={colors[3]} stopOpacity="0.2" />
        </radialGradient>
      </defs>
      <rect width="40" height="40" rx="12" fill="#0a0a0a" />
      <circle cx="14" cy="14" r="18" fill={`url(#${id}-a)`} />
      <circle cx="28" cy="28" r="16" fill={`url(#${id}-b)`} />
    </svg>
  )
}

export function ProjectsDashboard({
  projectsList,
  openProject,
  deleteProject,
  renameProject,
  duplicateProject,
  deletingProjects,
  openImportDialog,
  onBack,
  deleteSelectedProjects,
  selectAllProjects,
  deselectAllProjects,
  toggleProjectSelection,
  selectedProjects,
  selectMode,
  setSelectMode,
  setSelectedProjects,
}: ProjectsDashboardProps) {
  const [searchQuery, setSearchQuery] = useState('')
  const [sortMode, setSortMode] = useState<SortMode>('recent')
  const [viewMode, setViewMode] = useState<ViewMode>('grid')
  const selectionBuilding = selectionIncludesBuilding(projectsList, selectedProjects)
  const allSelected = selectedProjects.size >= selectableProjectIds(projectsList).length

  const filteredProjects = useMemo(() => {
    let list = [...projectsList]
    if (searchQuery.trim()) {
      const q = searchQuery.toLowerCase()
      list = list.filter(p => p.name.toLowerCase().includes(q))
    }
    if (sortMode === 'recent') {
      list.sort((a, b) => (b.mtime ?? 0) - (a.mtime ?? 0))
    } else {
      list.sort((a, b) => {
        const cmp = a.name.localeCompare(b.name)
        return sortMode === 'name-asc' ? cmp : -cmp
      })
    }
    return list
  }, [projectsList, searchQuery, sortMode])

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -20 }}
      transition={{ duration: 0.3 }}
      className="flex-1 flex flex-col min-h-0"
    >
      {/* Header */}
      <div className="flex items-center justify-between mb-6 flex-shrink-0">
        <div className="flex items-center gap-4">
          <button
            onClick={onBack}
            className="p-2 rounded-lg hover:bg-surface-2 text-fg-50 hover:text-fg transition-colors"
          >
            <ArrowLeft className="w-5 h-5" />
          </button>
          <div>
            <h1 className="text-[28px] font-semibold tracking-[-0.03em] bg-gradient-to-r from-fg via-fg to-fg-60 bg-clip-text text-transparent">
              Projects
            </h1>
            <p className="text-[13px] text-fg-40 mt-0.5">
              {projectsList.length} project{projectsList.length !== 1 ? 's' : ''}
              {searchQuery && ` · ${filteredProjects.length} match${filteredProjects.length !== 1 ? 'es' : ''}`}
            </p>
          </div>
        </div>
        <Tooltip>
          <TooltipTrigger asChild>
            <button
              onClick={openImportDialog}
              className="flex items-center gap-2 px-4 py-2 rounded-lg bg-violet-600/20 border border-violet-500/30 text-violet-300 hover:bg-violet-600/30 hover:text-violet-200 text-[13px] font-medium transition-all hover:scale-[1.02] active:scale-[0.98]"
            >
              <Upload className="w-4 h-4" />
              Import Project
            </button>
          </TooltipTrigger>
          <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs max-w-[260px]">
            {IMPORT_HINT}
          </TooltipContent>
        </Tooltip>
      </div>

      {/* Toolbar */}
      <div className="flex items-center gap-3 mb-5 flex-shrink-0">
        <div className="relative flex-1 max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-fg-30" />
          <input
            type="text"
            placeholder="Search projects..."
            value={searchQuery}
            onChange={e => setSearchQuery(e.target.value)}
            className="w-full h-10 pl-10 pr-10 bg-surface-1 border border-line-2 rounded-xl text-[14px] text-fg placeholder:text-fg-30 focus:outline-none focus:border-violet-500/40 focus:bg-surface-2 transition-all"
          />
          {searchQuery && (
            <button onClick={() => setSearchQuery('')} className="absolute right-3 top-1/2 -translate-y-1/2">
              <X className="w-4 h-4 text-fg-30 hover:text-fg-60" />
            </button>
          )}
        </div>

        <button
          onClick={() => setSortMode(sortMode === 'recent' ? 'name-asc' : sortMode === 'name-asc' ? 'name-desc' : 'recent')}
          className="h-10 px-3 flex items-center gap-2 bg-surface-1 border border-line-2 rounded-xl text-[13px] text-fg-50 hover:text-fg-80 hover:bg-surface-2 transition-all"
        >
          {sortMode === 'recent' ? <Clock className="w-4 h-4" /> : sortMode === 'name-asc' ? <SortAsc className="w-4 h-4" /> : <SortDesc className="w-4 h-4" />}
          {sortMode === 'recent' ? 'Recent' : 'Name'}
        </button>

        <div className="flex gap-0.5 p-0.5 bg-surface-1 border border-line-2 rounded-xl">
          <button
            onClick={() => setViewMode('grid')}
            className={`p-2 rounded-lg transition-all ${viewMode === 'grid' ? 'bg-surface-3 text-fg' : 'text-fg-40 hover:text-fg-60'}`}
          >
            <LayoutGrid className="w-4 h-4" />
          </button>
          <button
            onClick={() => setViewMode('list')}
            className={`p-2 rounded-lg transition-all ${viewMode === 'list' ? 'bg-surface-3 text-fg' : 'text-fg-40 hover:text-fg-60'}`}
          >
            <List className="w-4 h-4" />
          </button>
        </div>

        <button
          onClick={() => {
            setSelectMode(!selectMode)
            if (selectMode) setSelectedProjects(new Set())
          }}
          className={`h-10 px-3 flex items-center gap-2 rounded-xl border text-[13px] font-medium transition-all ${
            selectMode
              ? 'bg-violet-600/20 border-violet-500/30 text-violet-300'
              : 'bg-surface-1 border-line-2 text-fg-50 hover:text-fg-80'
          }`}
        >
          <CheckSquare className="w-4 h-4" />
          {selectMode ? 'Cancel' : 'Select'}
        </button>
      </div>

      {/* Bulk actions bar */}
      <AnimatePresence>
        {selectMode && selectedProjects.size > 0 && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            className="mb-4 overflow-hidden flex-shrink-0"
          >
            <div className="flex items-center gap-3 px-4 py-2.5 bg-violet-600/10 border border-violet-500/20 rounded-xl">
              <span className="text-[13px] text-violet-300">{selectedProjects.size} selected</span>
              <button
                onClick={allSelected ? deselectAllProjects : selectAllProjects}
                className="text-[12px] text-fg-50 hover:text-fg-80 transition-colors"
              >
                {allSelected ? 'Deselect all' : 'Select all'}
              </button>
              <div className="flex-1" />
              <button
                onClick={deleteSelectedProjects}
                disabled={deletingProjects.size > 0 || selectionBuilding}
                title={selectionBuilding ? `A selected project is still building. ${BUILDING_ACTION_HINT}.` : undefined}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-red-500/20 border border-red-500/30 text-red-400 hover:bg-red-500/30 text-[12px] font-medium transition-all disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {deletingProjects.size > 0 ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
                Delete ({selectedProjects.size})
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Project grid/list */}
      <div className="flex-1 overflow-y-auto pr-1 custom-scrollbar">
        {filteredProjects.length === 0 ? (
          <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="flex flex-col items-center justify-center py-20 text-center">
            <div className="w-16 h-16 rounded-2xl bg-surface-1 border border-line-2 flex items-center justify-center mb-4">
              <FolderOpen className="w-8 h-8 text-fg-20" />
            </div>
            <p className="text-[15px] text-fg-40 mb-1">{searchQuery ? 'No projects match your search' : 'No projects yet'}</p>
            <p className="text-[13px] text-fg-30">{searchQuery ? 'Try a different search term' : 'Build something or import an existing project'}</p>
          </motion.div>
        ) : viewMode === 'grid' ? (
          <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
            {filteredProjects.map((p, i) => (
              <ProjectCard key={p.id} project={p} index={i} openProject={openProject} deleteProject={deleteProject} renameProject={renameProject} duplicateProject={duplicateProject} deletingProjects={deletingProjects} selectMode={selectMode} selected={selectedProjects.has(p.id)} toggleSelection={toggleProjectSelection} />
            ))}
          </div>
        ) : (
          <div className="space-y-2">
            {filteredProjects.map((p, i) => (
              <ProjectRow key={p.id} project={p} index={i} openProject={openProject} deleteProject={deleteProject} renameProject={renameProject} duplicateProject={duplicateProject} deletingProjects={deletingProjects} selectMode={selectMode} selected={selectedProjects.has(p.id)} toggleSelection={toggleProjectSelection} />
            ))}
          </div>
        )}
      </div>
    </motion.div>
  )
}

/* ─── Grid Card ─── */
function ProjectCard({
  project, index, openProject, deleteProject, renameProject, duplicateProject, deletingProjects, selectMode, selected, toggleSelection,
}: {
  project: Project; index: number; openProject: (id: string) => void; deleteProject: (id: string, e: React.MouseEvent) => void
  renameProject: (id: string, e: React.MouseEvent) => void; duplicateProject: (id: string, e: React.MouseEvent) => void
  deletingProjects: Set<string>; selectMode: boolean; selected: boolean; toggleSelection: (id: string, e: React.MouseEvent) => void
}) {
  const isDeleting = deletingProjects.has(project.id)
  const building = isProjectBuilding(project)
  const colors = getColors(project.name)

  return (
    <motion.div
      initial={{ opacity: 0, y: 16, scale: 0.95 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      transition={{ delay: index * 0.04, duration: 0.3 }}
      whileHover={{ y: -4, scale: 1.02 }}
      whileTap={{ scale: 0.98 }}
      className={`group relative cursor-pointer ${isDeleting ? 'opacity-50 pointer-events-none' : ''}`}
      onClick={() => { if (!selectMode) openProject(project.id) }}
    >
      <div className={`relative overflow-hidden rounded-2xl border transition-all duration-300 ${
        selected
          ? 'border-violet-500/50 bg-violet-500/10 shadow-lg shadow-violet-500/10'
          : 'border-line-2 bg-surface-1 hover:border-line-3 hover:bg-surface-2 hover:shadow-xl hover:shadow-black/20'
      }`}>
        {/* Animated gradient mesh header */}
        <div className="h-24 relative overflow-hidden">
          <GradientMesh name={project.name} className="absolute inset-0 w-full h-full" />
          {/* Shimmer on hover */}
          <div className="absolute inset-0 bg-gradient-to-r from-transparent via-surface-2 to-transparent -translate-x-full group-hover:translate-x-full transition-transform duration-700" />
        </div>

        {/* Content */}
        <div className="p-4">
          <div className="flex items-start justify-between gap-2">
            <div className="flex-1 min-w-0">
              <h3 className="text-[14px] font-medium text-fg-90 truncate group-hover:text-fg transition-colors">
                {project.name}
              </h3>
              <div className="flex items-center gap-1.5 mt-1.5">
                <div className="w-2 h-2 rounded-full" style={{ background: colors[0] }} />
                <span className="text-[11px] text-fg-30">Project</span>
              </div>
            </div>
            {isDeleting && <Loader2 className="w-4 h-4 animate-spin text-red-400 flex-shrink-0" />}
          </div>
        </div>

        {/* Select checkbox */}
        {selectMode && (
          <button
            onClick={e => { e.stopPropagation(); toggleSelection(project.id, e) }}
            disabled={building}
            title={building ? BUILDING_ACTION_HINT : undefined}
            className="absolute top-3 left-3 p-1 rounded-lg bg-surface-3 backdrop-blur-sm border border-line-2 hover:border-violet-500/50 transition-all disabled:opacity-40 disabled:cursor-not-allowed"
          >
            {selected ? <CheckSquare className="w-4 h-4 text-violet-400" /> : <Square className="w-4 h-4 text-fg-40" />}
          </button>
        )}

        {/* Action buttons */}
        {!selectMode && (
          <div className="absolute top-3 right-3 flex gap-1.5 opacity-0 group-hover:opacity-100 transition-all">
            <button
              onClick={e => { e.stopPropagation(); renameProject(project.id, e) }}
              disabled={building}
              className="p-1.5 rounded-lg bg-surface-3 backdrop-blur-sm border border-line-2 text-fg-40 hover:text-violet-400 hover:border-violet-500/30 hover:bg-violet-500/20 transition-all disabled:opacity-40 disabled:cursor-not-allowed"
              title={building ? `Rename project: ${BUILDING_ACTION_HINT.toLowerCase()}` : 'Rename project'}
            >
              <PenLine className="w-3.5 h-3.5" />
            </button>
            <button
              onClick={e => { e.stopPropagation(); duplicateProject(project.id, e) }}
              disabled={building}
              className="p-1.5 rounded-lg bg-surface-3 backdrop-blur-sm border border-line-2 text-fg-40 hover:text-violet-400 hover:border-violet-500/30 hover:bg-violet-500/20 transition-all disabled:opacity-40 disabled:cursor-not-allowed"
              title={building ? `Duplicate project: ${BUILDING_ACTION_HINT.toLowerCase()}` : 'Duplicate project'}
            >
              <Copy className="w-3.5 h-3.5" />
            </button>
            <button
              onClick={e => { e.stopPropagation(); deleteProject(project.id, e) }}
              disabled={building}
              className="p-1.5 rounded-lg bg-surface-3 backdrop-blur-sm border border-line-2 text-fg-40 hover:text-red-400 hover:border-red-500/30 hover:bg-red-500/20 transition-all disabled:opacity-40 disabled:cursor-not-allowed"
              title={building ? `Delete project: ${BUILDING_ACTION_HINT.toLowerCase()}` : 'Delete project'}
            >
              <Trash2 className="w-3.5 h-3.5" />
            </button>
          </div>
        )}
      </div>

      {/* Glow effect */}
      <div className="absolute -inset-1 rounded-2xl opacity-0 group-hover:opacity-30 blur-xl transition-opacity duration-500 -z-10"
        style={{ background: `linear-gradient(135deg, ${colors[0]}40, ${colors[2]}40)` }}
      />
    </motion.div>
  )
}

/* ─── List Row ─── */
function ProjectRow({
  project, index, openProject, deleteProject, renameProject, duplicateProject, deletingProjects, selectMode, selected, toggleSelection,
}: {
  project: Project; index: number; openProject: (id: string) => void; deleteProject: (id: string, e: React.MouseEvent) => void
  renameProject: (id: string, e: React.MouseEvent) => void; duplicateProject: (id: string, e: React.MouseEvent) => void
  deletingProjects: Set<string>; selectMode: boolean; selected: boolean; toggleSelection: (id: string, e: React.MouseEvent) => void
}) {
  const isDeleting = deletingProjects.has(project.id)
  const building = isProjectBuilding(project)

  return (
    <motion.div
      initial={{ opacity: 0, x: -12 }}
      animate={{ opacity: 1, x: 0 }}
      transition={{ delay: index * 0.03 }}
      whileHover={{ x: 4 }}
      className={`group flex items-center gap-3 px-4 py-3 rounded-xl border cursor-pointer transition-all ${
        isDeleting ? 'opacity-50 pointer-events-none' : ''
      } ${
        selected ? 'border-violet-500/40 bg-violet-500/10' : 'border-line-1 bg-surface-1 hover:border-line-2 hover:bg-surface-1'
      }`}
      onClick={() => { if (!selectMode) openProject(project.id) }}
    >
      {selectMode && (
        <button
          onClick={e => { e.stopPropagation(); toggleSelection(project.id, e) }}
          disabled={building}
          title={building ? BUILDING_ACTION_HINT : undefined}
          className="flex-shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
        >
          {selected ? <CheckSquare className="w-4 h-4 text-violet-400" /> : <Square className="w-4 h-4 text-fg-30" />}
        </button>
      )}

      <MeshAvatar name={project.name} />

      <div className="flex-1 min-w-0">
        <h3 className="text-[14px] font-medium text-fg-80 truncate group-hover:text-fg transition-colors">
          {project.name}
        </h3>
      </div>

      {isDeleting ? (
        <Loader2 className="w-4 h-4 animate-spin text-red-400" />
      ) : !selectMode ? (
        <div className="flex gap-1 opacity-0 group-hover:opacity-100 transition-all">
          <button
            onClick={e => { e.stopPropagation(); renameProject(project.id, e) }}
            disabled={building}
            className="p-1.5 rounded-lg text-fg-30 hover:text-violet-400 hover:bg-violet-500/20 transition-all disabled:opacity-40 disabled:cursor-not-allowed"
            title={building ? `Rename project: ${BUILDING_ACTION_HINT.toLowerCase()}` : 'Rename project'}
          >
            <PenLine className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={e => { e.stopPropagation(); duplicateProject(project.id, e) }}
            disabled={building}
            className="p-1.5 rounded-lg text-fg-30 hover:text-violet-400 hover:bg-violet-500/20 transition-all disabled:opacity-40 disabled:cursor-not-allowed"
            title={building ? `Duplicate project: ${BUILDING_ACTION_HINT.toLowerCase()}` : 'Duplicate project'}
          >
            <Copy className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={e => { e.stopPropagation(); deleteProject(project.id, e) }}
            disabled={building}
            className="p-1.5 rounded-lg text-fg-30 hover:text-red-400 hover:bg-red-500/20 transition-all disabled:opacity-40 disabled:cursor-not-allowed"
            title={building ? `Delete project: ${BUILDING_ACTION_HINT.toLowerCase()}` : 'Delete project'}
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
        </div>
      ) : null}
    </motion.div>
  )
}
