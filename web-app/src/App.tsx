// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useRef, useEffect, useCallback, lazy, Suspense } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { Loader2, Home, FolderOpen, Upload, MessageSquare, Send, ChevronDown, FileSearch, ChevronRight, Sparkles, ExternalLink, X, MoreHorizontal, FileCode, Camera, Trash2, History, RotateCcw, HelpCircle, Download, CheckCircle, PanelLeftClose, PanelLeft, PenLine, FileUp, Compass, Blocks, Play, ClipboardList, FileDown, Sun, Moon, Palette, Crosshair, Eye, ImagePlus, Map, Hammer, AlertTriangle, Database, FolderInput, ChevronLeft, Presentation, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { Tour } from '@/components/Tour'
import { useTour } from '@/components/useTour'
import { DisclaimerModal } from '@/components/DisclaimerModal'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { ProjectNameDialog } from '@/components/ProjectNameDialog'
import { SidebarProjectList } from '@/components/SidebarProjectList'
import { BuildProgressStepper } from '@/components/BuildProgressStepper'
import { ProjectsDashboard } from '@/components/ProjectsDashboard'
import { CommandPalette } from '@/components/CommandPalette'
import { AppHeader } from '@/components/AppHeader'
import { SettingsPanel } from '@/components/SettingsPanel'
import { StarterGallery } from '@/components/StarterGallery'
import { PreviewUnavailable } from '@/components/PreviewUnavailable'
import { fetchStarter, starterColorMode, type StarterSummary } from '@/lib/starters'
import { createInlineEditSession } from '@/lib/previewMessages'
import { buildFailurePresentation } from '@/lib/buildFailure'
import { kiroAuthPrompt } from '@/lib/kiroAuth'
import { selectableProjectIds } from '@/lib/projectActions'
import { previewFrames, type DeviceFrame } from '@/lib/previewFrames'
import { DesignSystemsDialog } from '@/components/DesignSystemsDialog'
import { InspectorOverlay } from '@/components/InspectorOverlay'
import { MockDataPanel } from '@/components/MockDataPanel'
import { DeckExportDialog, type CaptureResult } from '@/components/DeckExportDialog'
import { readStoredBuilderTheme, storeBuilderTheme, watchBuilderTheme, type BuilderTheme } from '@/lib/builderTheme'
import { captureTargets, remapCaptureResults, skippedRoutes } from '@/lib/deck'
import appIcon from '@/assets/icon.png'
import { readCritiqueStream, parseSavedCritique, reviewedAgo, formatElapsed, type CritiqueFinding } from '@/lib/designCritique'
import { readSseStream } from '@/lib/sse'
import { API_URL, ApiError, api, errorMessage, readJsonOrEmpty, type ErrorBody, type ProjectSummary, downloadFromApi, saveBlobAsFile } from '@/lib/api'
const CodeViewPanel = lazy(() => import('@/components/CodeViewPanel').then(m => ({ default: m.CodeViewPanel })))
const FlowMapPanel = lazy(() => import('@/components/FlowMapPanel').then(m => ({ default: m.FlowMapPanel })))
const Markdown = lazy(() => import('@/components/Markdown').then(m => ({ default: m.Markdown })))
const ArchitectureMarkdown = lazy(() => import('@/components/Markdown').then(m => ({ default: m.ArchitectureMarkdown })))
import { renderFlowMapPng, type NavigationMap } from '@/lib/flowLayout'
import { ScreenshotAnnotator } from '@/components/ScreenshotAnnotator'
import {
  DEFAULT_SETTINGS, DEFAULT_SETTINGS_OPTIONS, EFFORT_LABELS, pickBuildSettings, projectSettingsPatch,
  fetchAppSettings, saveAppSettings, fetchProjectSettings, saveProjectSettings, fetchAgents,
  type Settings, type AppSettings, type SettingsOptions, type KiroAgent, type BuildSettings,
  type DesignSystem, fetchDesignSystems, saveProjectAsDesignSystem, createDesignSystem, designSystemComposerValues,
} from '@/lib/settings'
import type {
  BuildMode, Message, AppView, VersionKind,
  Version, StreamEvent, ChatHistoryEntry,
} from '@/types/api'
import { useBuildSession, type BuildSession } from '@/hooks/useBuildSession'
import { useChatStream } from '@/hooks/useChatStream'
import { useVersions } from '@/hooks/useVersions'
import { usePreviewRecovery } from '@/hooks/usePreviewRecovery'
import { usePreviewBridge, type RuntimeError } from '@/hooks/usePreviewBridge'
import { useInspector } from '@/hooks/useInspector'
import { useImportWizard } from '@/hooks/useImportWizard'
import { useA11yScan } from '@/hooks/useA11yScan'

const VERSION_KIND_ICON: Record<VersionKind, typeof PenLine> = {
  build: Hammer,
  edit: PenLine,
  failed: AlertTriangle,
  rewind: RotateCcw,
  data: Database,
  external: FolderInput,
}

const formatBytes = (bytes: number) => {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

const BUILD_STATUS_MESSAGES = [
  'Scaffolding project structure...',
  'Crafting your components...',
  'Wiring up navigation...',
  'Adding styles and polish...',
  'Populating sample data...',
  'Setting up interactions...',
  'Making it pixel-perfect...',
  'Adding the finishing touches...',
]

// Shown one at a time while a build runs. Keep each to one line; name
// features by the label the user will see in the UI.
const BUILD_TIPS = [
  '💡 Paste screenshots (Cmd+V) in the chat to guide visual changes',
  '💡 Try Discover for complex apps — it refines requirements before building',
  '💡 Upload a spec document for a precise build, or Translate to Spec to get one from an existing project',
  '💡 The Versions tab lets you preview, compare, or rewind to any earlier version — nothing is ever lost',
  '💡 Click "Open in Kiro IDE" to continue editing with the full IDE',
  '💡 Export your project as a ZIP to share with teammates',
  '💡 Preview different component libraries before building',
  '💡 Click any element in the preview with the inspector to edit its text or ask Kiro to change just that part',
  '💡 The A11y badge scores accessibility live — "Fix with Kiro" turns a finding into an edit',
  '💡 Capture all pages photographs every screen at once and fills in the screen flow map',
  '💡 Export deck turns your pages into a PowerPoint or PDF, one slide per screen',
  '💡 The sun/moon in the toolbar previews dark or light mode without changing your project',
  '💡 Prefer a light workspace? The builder theme control beside the settings gear is separate from your app\'s theme',
  '💡 Review runs a design critique of your app — apply a fix straight from a finding',
  '💡 Ask mode answers questions about your project without changing anything',
  '💡 Edit mock data in the Data panel — your app re-renders with the new values instantly',
  '💡 Generate handoff bundle writes HANDOFF.md and steering files so another builder or agent can pick up where you left off',
  '💡 Save a project you like as a design system and reuse its theme and colors for the next one',
]



// Chat history storage helpers
const CHAT_HISTORY_KEY = 'no-code-frontend-builder-chat-history'
const SIDEBAR_COLLAPSED_KEY = 'no-code-frontend-builder-sidebar-collapsed'
const CHAT_COLLAPSED_KEY = 'no-code-frontend-builder-chat-collapsed'

const saveChatHistory = (projectId: string, editLogs: {type: string, content: string}[], hasConversation: boolean) => {
  try {
    const allHistory = JSON.parse(localStorage.getItem(CHAT_HISTORY_KEY) || '{}')
    allHistory[projectId] = {
      editLogs,
      hasConversation,
      lastUpdated: new Date().toISOString()
    }
    localStorage.setItem(CHAT_HISTORY_KEY, JSON.stringify(allHistory))
  } catch (e) {
    console.error('Failed to save chat history:', e)
  }
}

const loadChatHistory = (projectId: string): ChatHistoryEntry | null => {
  try {
    const allHistory = JSON.parse(localStorage.getItem(CHAT_HISTORY_KEY) || '{}')
    return allHistory[projectId] || null
  } catch (e) {
    console.error('Failed to load chat history:', e)
    return null
  }
}

function App() {
  // Platform detection for macOS traffic light padding
  const isMac = window.noCodeFrontendBuilder?.platform === 'darwin'
  
  // Tour
  const { showTour, endTour, resetTour } = useTour()

  // Home state
  const [prompt, setPrompt] = useState('')
  const [specContent, setSpecContent] = useState('')
  const [isDragOver, setIsDragOver] = useState(false)
  const [componentLib, setComponentLib] = useState('cloudscape')
  // '' = kiro-cli's configured default; anything else is passed as --model for the initial build
  const [selectedModel, setSelectedModel] = useState('')
  const [availableModels, setAvailableModels] = useState<{model_name: string, model_id: string, description: string, rate_multiplier: number}[]>([])
  const [availableAgents, setAvailableAgents] = useState<KiroAgent[]>([])
  // App-level defaults (inherited by new projects) and the options the settings UI renders
  // Seed the builder theme from the localStorage mirror so the mount-time
  // effect does not overwrite the mirror with the default ('system') before
  // the server copy arrives — that would undo the pre-paint on every launch.
  const [appSettings, setAppSettings] = useState<AppSettings>(() => ({ ...DEFAULT_SETTINGS, generation_engine: 'v2', builder_theme: readStoredBuilderTheme() ?? DEFAULT_SETTINGS.builder_theme }))
  const [settingsOptions, setSettingsOptions] = useState<SettingsOptions>(DEFAULT_SETTINGS_OPTIONS)
  const [showAppSettings, setShowAppSettings] = useState(false)
  // Kiro options for the *next* build: pre-filled from app defaults, editable on the build screen
  const [buildSettings, setBuildSettings] = useState<BuildSettings>(pickBuildSettings(DEFAULT_SETTINGS))
  // Settings of the currently open project (every chat/spec/review call uses them)
  const [projectSettings, setProjectSettings] = useState<Settings | null>(null)
  // The directory token of the read projectSettings came from; a tool trust
  // or agent choice sends it back (see projectSettingsPatch).
  const [projectDirectoryToken, setProjectDirectoryToken] = useState<string | null>(null)
  const [showProjectSettings, setShowProjectSettings] = useState(false)
  // Design systems (reusable design direction). selectedDesignSystemId feeds the build payload.
  const [designSystems, setDesignSystems] = useState<DesignSystem[]>([])
  const [selectedDesignSystemId, setSelectedDesignSystemId] = useState('')
  const [showDesignSystems, setShowDesignSystems] = useState(false)
  const [buildMode, setBuildMode] = useState<BuildMode>('freeflow')
  const [chatInput, setChatInput] = useState('')
  const [messages, setMessages] = useState<Message[]>([
    { role: 'assistant', content: "What problem are you trying to solve?" }
  ])
  const [chatLoading, setChatLoading] = useState(false)
  const [streamingContent, setStreamingContent] = useState('')
  const [projectsOpen, setProjectsOpen] = useState(false)
  const [projectsList, setProjectsList] = useState<ProjectSummary[]>([])
  const [cancelledBuild, setCancelledBuild] = useState<Pick<BuildSession, 'projectId' | 'name'> | null>(null)
  const [selectMode, setSelectMode] = useState(false)
  const [selectedProjects, setSelectedProjects] = useState<Set<string>>(new Set())
  const [deletingProjects, setDeletingProjects] = useState<Set<string>>(new Set())
  const [showProjectsDashboard, setShowProjectsDashboard] = useState(false)
  const [showCommandPalette, setShowCommandPalette] = useState(false)
  // Errors from home-screen actions (delete/bulk delete) — the chat log is
  // not visible there, so failures were console-only and looked like glitches.
  const [homeError, setHomeError] = useState<string | null>(null)
  // Build-session state and flow (phase, logs, background pill, startBuild,
  // resumeBackgroundBuild) live in useBuildSession; the lazy getter hands it
  // the current render's values and setters at invocation time.
  const {
    buildPhase, setBuildPhase,
    buildLogs, setBuildLogs,
    backgroundBuild, setBackgroundBuild,
    buildSessionRef,
    startBuild,
    resumeBackgroundBuild,
  } = useBuildSession(() => ({
    apiUrl: API_URL,
    projectName,
    validateProjectName,
    ensureKiroAuth,
    buildMode,
    specContent,
    prompt,
    componentLib,
    brandColors,
    previewTheme,
    selectedModel,
    buildSettings,
    selectedDesignSystemId,
    referenceImages,
    debugMode,
    iframeRef,
    setActiveFiles,
    setDebugLogs,
    setActiveTab,
    setArchitectureContent,
    // Warm the Documentation document in the background once a build lands.
    // generateArchitecture is declared later in this component; the callback
    // only runs on a build-complete event, long after initialisation.
    onBuildComplete: (projectId) => { void generateArchitecture({ background: true, projectId }) },
    setCurrentProjectId,
    setPreviewUrl,
    setPreviewUnavailable,
    setHasConversation,
    setProjectsList,
    setProjectName,
    setEditLogs,
    setAppView,
  }))
  // Project-scoped SSE streams (chat, ask, rewind, spec, critique, handoff,
  // architecture) are aborted when the user leaves the project, so a stale
  // stream can never write into the next project's state. The build stream is
  // deliberately NOT tracked here — it survives navigation via the session.
  const projectStreamsRef = useRef<Set<AbortController>>(new Set())
  // The handoff bundle takes minutes and runs beside the chat: it is a side
  // run that never touches the project's Kiro thread, so edits and Ask keep
  // working. Its progress and result are a notification, not chat entries,
  // so the chat never looks busy while it runs. The run id drops the result
  // of a run that was replaced or abandoned by leaving the project.
  const [handoffTask, setHandoffTask] = useState<{ status: 'running' | 'done' | 'error'; detail: string } | null>(null)
  const handoffRunRef = useRef(0)
  const projectStreamSignal = () => {
    const controller = new AbortController()
    projectStreamsRef.current.add(controller)
    return controller
  }
  const abortProjectStreams = () => {
    projectStreamsRef.current.forEach(c => c.abort())
    projectStreamsRef.current.clear()
    handoffRunRef.current++
    setHandoffTask(null)
    setCritiqueFindings([])
    setCritiqueLoading(false)
    setCritiqueStartedAt(null)
    setCritiqueActivity(null)
    setCritiqueSavedAt(null)
    setCritiqueNotice(null)
    critiqueCheckedRef.current = false
    setSidebarTab('chat')
    setInspectorActive(false)
    setInspectorElement(null)
    setInlineEditing(false)
    inlineEditSession.clear()
    setDataInitialFile(null)
    setToolsMenu('closed')
    setVersionPreview(null)
    setVersionPreviewLoading(null)
    setA11yScore(null)
    setA11yViolations([])
    setA11yScanning(false)
    setA11yError(null)
    setA11yPath(null)
    setRuntimeErrors([])
    clearPreviewTimers()
  }
  useEffect(() => () => {
    projectStreamsRef.current.forEach(c => c.abort())
    projectStreamsRef.current.clear()
  }, [])
  const isAbort = (error: unknown) => (error as Error)?.name === 'AbortError'
  const [confirmDialog, setConfirmDialog] = useState<{
    open: boolean
    title: string
    description: string
    onConfirm: () => void
    confirmText?: string
    variant?: 'danger' | 'warning' | 'default'
    secondaryText?: string
    onSecondary?: () => void
    // Only delete confirmations should reflect in-flight deletions in their
    // loading state; other dialogs sharing this slot (e.g. the Kiro sign-in
    // prompt) must not have their confirm button hijacked by 'Deleting...'
    isDeleteConfirm?: boolean
  }>({ open: false, title: '', description: '', onConfirm: () => {} })
  const [projectNameDialog, setProjectNameDialog] = useState<{
    open: boolean
    mode: 'rename' | 'duplicate'
    projectId: string
  }>({ open: false, mode: 'rename', projectId: '' })
  const [projectNameLoading, setProjectNameLoading] = useState(false)
  const [projectNameError, setProjectNameError] = useState<string | null>(null)

  // The import-existing-project wizard (modal state, analyze stream,
  // import-and-open) lives in useImportWizard; the lazy getter hands it the
  // current render's values.
  const {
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
  } = useImportWizard(() => ({
    apiUrl: API_URL,
    setProjectsList,
    openProject,
  }))
  
  const [disclaimerAccepted, setDisclaimerAccepted] = useState(false)

  // Debug mode for troubleshooting
  const [debugMode, setDebugMode] = useState(false)
  const [debugLogsDownloading, setDebugLogsDownloading] = useState(false)
  const [debugLogsError, setDebugLogsError] = useState<string | null>(null)
  const downloadDebugLogs = async () => {
    setDebugLogsError(null)
    setDebugLogsDownloading(true)
    try {
      await downloadFromApi(API_URL, '/logs/download', 'no-code-frontend-builder-build.log', { timeoutMs: 30_000 })
    } catch (e) {
      setDebugLogsError(e instanceof Error ? e.message : String(e))
    } finally {
      setDebugLogsDownloading(false)
    }
  }
  const [debugLogs, setDebugLogs] = useState<string[]>([])


  // Architecture view state
  const [activeTab, setActiveTab] = useState<'preview' | 'architecture'>('preview')
  const [architectureContent, setArchitectureContent] = useState<string | null>(null)
  const [generatingArchitecture, setGeneratingArchitecture] = useState(false)
  const [archLoadingPhase, setArchLoadingPhase] = useState<string>('Analyzing project...')
  
  // Sidebar state with localStorage persistence
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    const saved = localStorage.getItem(SIDEBAR_COLLAPSED_KEY)
    return saved ? JSON.parse(saved) : false
  })
  // The chat panel can be hidden so the preview fills the window (toolbar
  // toggle). Anything that puts content in the chat shows it again.
  const [chatCollapsed, setChatCollapsed] = useState(() => localStorage.getItem(CHAT_COLLAPSED_KEY) === 'true')
  // focusComposer() on a hidden chat: focus once the panel is visible again.
  const focusComposerOnShow = useRef(false)
  
  // Textarea ref for auto-resize
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  // Working Details drawer resize state
  const [detailsWidth, setDetailsWidth] = useState(400)
  const detailsResizing = useRef(false)
  const detailsWidthRef = useRef(400)

  // Resize handler for Working Details drawer
  const handleDetailsResizeStart = useCallback((e: React.MouseEvent) => {
    e.preventDefault()
    detailsResizing.current = true
    const startX = e.clientX
    const startWidth = detailsWidthRef.current
    const onMouseMove = (ev: MouseEvent) => {
      if (!detailsResizing.current) return
      const delta = startX - ev.clientX
      const newWidth = Math.min(Math.max(startWidth + delta, 320), window.innerWidth * 0.7)
      detailsWidthRef.current = newWidth
      setDetailsWidth(newWidth)
    }
    const onMouseUp = () => {
      detailsResizing.current = false
      document.removeEventListener('mousemove', onMouseMove)
      document.removeEventListener('mouseup', onMouseUp)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
    }
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    document.addEventListener('mousemove', onMouseMove)
    document.addEventListener('mouseup', onMouseUp)
  }, [])

  // Fetch projects on mount
  useEffect(() => {
    api.projects.list(API_URL)
      .then(r => setProjectsList(r.data))
      .catch(() => {})
  }, [])

  // Auto-collapse sidebar on small screens
  useEffect(() => {
    const handleResize = () => {
      if (window.innerWidth < 1024) {
        setSidebarCollapsed(true)
      }
    }
    handleResize() // Check on mount
    window.addEventListener('resize', handleResize)
    return () => window.removeEventListener('resize', handleResize)
  }, [])

  // Persist sidebar state
  useEffect(() => {
    localStorage.setItem(SIDEBAR_COLLAPSED_KEY, JSON.stringify(sidebarCollapsed))
  }, [sidebarCollapsed])

  useEffect(() => {
    localStorage.setItem(CHAT_COLLAPSED_KEY, String(chatCollapsed))
  }, [chatCollapsed])

  // Fetch available kiro-cli models on mount (empty list = dropdown shows Default only)
  useEffect(() => {
    api.kiro.models(API_URL)
      .then(r => setAvailableModels(r.data.models || []))
      .catch(() => {})
  }, [])

  // Fetch kiro-cli agents (empty list = dropdown shows Default only)
  useEffect(() => {
    fetchAgents(API_URL).then(setAvailableAgents).catch(() => {})
  }, [])

  // Load design systems (for the build-screen picker)
  const reloadDesignSystems = useCallback(async () => {
    try {
      const { design_systems } = await fetchDesignSystems(API_URL)
      setDesignSystems(design_systems)
      return design_systems
    } catch {
      return []
    }
  }, [])
  useEffect(() => { reloadDesignSystems() }, [reloadDesignSystems])

  // Kiro IDE detection: fetched once at app load (the backend detects at first
  // request and caches). null = unknown yet; the button stays enabled until we know.
  const [kiroIde, setKiroIde] = useState<{ installed: boolean; message?: string } | null>(null)
  useEffect(() => {
    api.kiro.ideStatus(API_URL)
      .then(r => { if (r.ok && r.data && typeof r.data.installed === 'boolean') setKiroIde(r.data) })
      .catch(() => { /* leave unknown */ })
  }, [])
  const kiroIdeAvailable = kiroIde?.installed !== false
  const KIRO_IDE_MISSING = 'Please install Kiro IDE from https://kiro.dev/ and restart No-Code Frontend Builder'



  const openProject = async (projectId: string) => {
    const bgSession = buildSessionRef.current
    if (bgSession && bgSession.background && bgSession.projectId === projectId) {
      resumeBackgroundBuild()
      return
    }
    setAppView('building')
    setBuildPhase('starting')
    setProjectName(projectId)
    setBuildLogs([])
    setPreviewUrl(null)
    setVersionPreview(null)
    setCurrentProjectId(projectId)
    const controller = projectStreamSignal()
    setScreenshotCount(0)  // Reset screenshot count
    setActiveTab('preview')  // Reset to preview tab
    setArchitectureContent(null)  // Reset architecture
    setVersions([])  // Reset versions
    setAttachedElements([])
    setCurrentVersion(null)
    setGeneratedSpec(null)
    setGeneratingSpec(false)
    
    // Load chat history for this project
    const savedHistory = loadChatHistory(projectId)
    if (savedHistory && savedHistory.editLogs.length > 0) {
      setEditLogs(savedHistory.editLogs)
      setHasConversation(savedHistory.hasConversation)
    } else {
      setEditLogs([])
      setHasConversation(false)
    }

    try {
      const { data } = await api.projects.start(API_URL, projectId, controller.signal)
      if (controller.signal.aborted) return
      
      if (data.url) {
        setPreviewUrl(data.url)
        setBuildPhase('ready')
        // Fetch screenshot count
        try {
          const { data: screenshotsData } = await api.screenshots.list(API_URL, projectId)
          if (controller.signal.aborted) return
          setScreenshotCount(screenshotsData.manualCount || 0)
        } catch { /* ignore */ }
        if (controller.signal.aborted) return
        // Fetch reference images
        try {
          const { data: refsData } = await api.screenshots.referenceImages(API_URL, projectId)
          if (controller.signal.aborted) return
          setReferenceImages(refsData.references || [])
        } catch { /* ignore */ }
        if (controller.signal.aborted) return
        // Load architecture if exists
        try {
          const archRes = await api.architecture.get(API_URL, projectId)
          if (archRes.ok) {
            const archData = archRes.data
            if (controller.signal.aborted) return
            if (archData.content) setArchitectureContent(fixMermaidFences(archData.content))
          }
        } catch { /* ignore */ }
      } else if (data.error) {
        // Show detailed error with type and hint if available
        const errorMsg = data.hint 
          ? `❌ ${data.type || 'Error'}: ${data.error}\n💡 ${data.hint}`
          : `❌ ${data.type || 'Error'}: ${data.error}`
        setBuildLogs([errorMsg])
        setBuildPhase('naming')  // Reset to allow retry
        // Show alert for visibility
        alert(`Failed to start project:\n\n${data.error}${data.hint ? '\n\nHint: ' + data.hint : ''}`)
      }
    } catch (error) {
      if (controller.signal.aborted) return
      const errorMsg = `❌ Error starting server: ${error}`
      setBuildLogs([errorMsg])
      setBuildPhase('naming')  // Reset to allow retry
      alert(`Failed to start project:\n\n${error}`)
    } finally {
      projectStreamsRef.current.delete(controller)
    }
  }

  const deleteProject = async (projectId: string, e: React.MouseEvent) => {
    e.stopPropagation() // Don't trigger openProject
    
    setConfirmDialog({
      open: true,
      title: `Delete Project ?`,
      description: `Are you sure you want to delete "${projectId}"? This action cannot be undone.`,
      isDeleteConfirm: true,
      onConfirm: async () => {
        setConfirmDialog(prev => ({ ...prev, open: false }))
        setDeletingProjects(prev => new Set(prev).add(projectId))
        try {
          const response = await api.projects.delete(API_URL, projectId)
          const data = response.data
          if (response.status === 200 && data.status === 'deleted') {
            setProjectsList(prev => prev.filter(p => p.id !== projectId))
            setSelectedProjects(prev => {
              const next = new Set(prev)
              next.delete(projectId)
              return next
            })
          } else {
            console.error('Failed to fully delete project:', data)
            setHomeError(data.warning || data.error || `"${projectId}" could not be fully deleted — some files may remain.`)
          }
        } catch (error) {
          console.error('Failed to delete project:', error)
          setHomeError(`Could not delete "${projectId}" — is the app's backend still running?`)
        } finally {
          setDeletingProjects(prev => {
            const next = new Set(prev)
            next.delete(projectId)
            return next
          })
        }
      }
    })
  }

  const renameProject = (projectId: string, e: React.MouseEvent) => {
    e.stopPropagation()
    setProjectNameError(null)
    setProjectNameDialog({ open: true, mode: 'rename', projectId })
  }

  const duplicateProject = (projectId: string, e: React.MouseEvent) => {
    e.stopPropagation()
    setProjectNameError(null)
    setProjectNameDialog({ open: true, mode: 'duplicate', projectId })
  }

  const submitProjectName = async (name: string) => {
    const { mode, projectId } = projectNameDialog
    setProjectNameLoading(true)
    setProjectNameError(null)
    try {
      const response = mode === 'rename'
        ? await api.projects.rename(API_URL, projectId, name)
        : await api.projects.duplicate(API_URL, projectId, name)
      const data = response.data
      if (!response.ok || data.error) {
        setProjectNameError(errorMessage(data, `Failed to ${mode} project`))
        return
      }
      setProjectNameDialog(prev => ({ ...prev, open: false }))
      // Refresh the projects list so the new/renamed project shows up
      setProjectsList((await api.projects.list(API_URL)).data)
      if (mode === 'rename' && currentProjectId === projectId) {
        setCurrentProjectId(data.project_id)
      }
    } catch (error) {
      setProjectNameError(`Failed to ${mode} project: ${error}`)
    } finally {
      setProjectNameLoading(false)
    }
  }

  const toggleProjectSelection = (projectId: string, e: React.MouseEvent) => {
    e.stopPropagation()
    setSelectedProjects(prev => {
      const next = new Set(prev)
      if (next.has(projectId)) {
        next.delete(projectId)
      } else {
        next.add(projectId)
      }
      return next
    })
  }

  const selectAllProjects = () => {
    // A project that is still building cannot be deleted; leave it out.
    setSelectedProjects(new Set(selectableProjectIds(projectsList)))
  }

  const deselectAllProjects = () => {
    setSelectedProjects(new Set())
  }

  const deleteSelectedProjects = async () => {
    if (selectedProjects.size === 0) return
    const count = selectedProjects.size
    
    setConfirmDialog({
      open: true,
      title: 'Delete Projects ?',
      description: `Are you sure you want to delete ${count} project${count > 1 ? 's' : ''}? This action cannot be undone.`,
      isDeleteConfirm: true,
      onConfirm: async () => {
        setConfirmDialog(prev => ({ ...prev, open: false }))
        setDeletingProjects(new Set(selectedProjects))
        try {
          const response = await api.projects.bulkDelete(API_URL, Array.from(selectedProjects))
          if (response.ok) {
            const result = response.data
            const deletedSet = new Set<string>(result.deleted || [])
            setProjectsList(prev => prev.filter(p => !deletedSet.has(p.id)))
            setSelectedProjects(prev => {
              const next = new Set(prev)
              deletedSet.forEach(id => next.delete(id))
              return next
            })
            if (deletedSet.size === selectedProjects.size) {
              setSelectMode(false)
            } else {
              const failed = Array.from(selectedProjects).filter(id => !deletedSet.has(id))
              setHomeError(`${failed.length} project${failed.length > 1 ? 's' : ''} could not be deleted: ${failed.slice(0, 3).join(', ')}${failed.length > 3 ? '…' : ''}`)
            }
          } else {
            console.error('Failed to delete projects:', response.status)
            setHomeError(`Could not delete the selected projects (HTTP ${response.status}).`)
          }
        } catch (error) {
          console.error('Failed to delete projects:', error)
          setHomeError('Could not delete the selected projects — is the app\'s backend still running?')
        } finally {
          setDeletingProjects(new Set())
        }
      }
    })
  }

  // Build state
  const [appView, setAppView] = useState<AppView>('home')
  const [projectName, setProjectName] = useState('')
  const [brandColors, setBrandColors] = useState({ primary: '#8b5cf6', secondary: '#ec4899', accent: '#06b6d4' })
  const [goingHome, setGoingHome] = useState(false)
  const [currentProjectId, setCurrentProjectIdState] = useState<string | null>(null)
  const currentProjectIdRef = useRef<string | null>(null)
  const setCurrentProjectId = (id: string | null) => {
    abortProjectStreams()
    setPreviewUnavailable(null)
    currentProjectIdRef.current = id
    setCurrentProjectIdState(id)
  }
  const [previewUrl, setPreviewUrl] = useState<string | null>(null)
  // "Source saved, preview unavailable" and its Retry preview (the start endpoint).
  const { previewUnavailable, setPreviewUnavailable, retryingPreview, retryPreview } = usePreviewRecovery(() => ({
    apiUrl: API_URL,
    currentProjectId,
    setPreviewUrl,
    projectStreamSignal,
    projectStreamsRef,
  }))

  // Aborting SSE is not an acknowledgement that the backend has removed the
  // directory. Before preview_ready we can watch a building row by name, but
  // never infer that a saved namesake should be removed.
  useEffect(() => {
    if (appView !== 'home' || !cancelledBuild) return
    const { projectId, name } = cancelledBuild
    let active = true
    let delay = 500
    let timer: number | undefined
    async function refresh() {
      try {
        const { ok, data } = await api.projects.list(API_URL)
        if (!active) return
        if (ok && Array.isArray(data) && !data.some(p => p.status === 'building' &&
          (projectId ? p.id === projectId : p.name === name))) {
          setProjectsList(data)
          setCancelledBuild(null)
          return
        }
      } catch { /* Retry transient list failures while Home is visible. */ }
      if (active) {
        timer = window.setTimeout(refresh, delay)
        delay = Math.min(delay * 2, 5000)
      }
    }
    void refresh()
    return () => { active = false; window.clearTimeout(timer) }
  }, [appView, cancelledBuild, projectsList])

  // Load app defaults and pre-fill the build screen from them
  const applyAppDefaultsToBuildScreen = useCallback((s: Settings) => {
    setComponentLib(s.component_lib)
    setPreviewTheme(s.theme_mode)
    if (s.brand_colors) setBrandColors(s.brand_colors)
    setSelectedModel(s.model)
    setBuildSettings(pickBuildSettings(s))
  }, [])

  // The builder's own appearance follows the app setting (pre-paint already
  // applied the localStorage mirror; this reconciles with the server copy and
  // keeps following the OS while 'system' is selected).
  useEffect(() => {
    storeBuilderTheme(appSettings.builder_theme)
    return watchBuilderTheme(appSettings.builder_theme)
  }, [appSettings.builder_theme])

  const setBuilderTheme = async (theme: BuilderTheme) => {
    // Optimistic: flip now, persist after. A failed save leaves the mirror
    // and the in-memory copy in step with what the user sees.
    setAppSettings(prev => ({ ...prev, builder_theme: theme }))
    try {
      const saved = await saveAppSettings(API_URL, { builder_theme: theme })
      setAppSettings(saved)
    } catch { /* keep the optimistic value; it is mirrored in localStorage */ }
  }

  useEffect(() => {
    fetchAppSettings(API_URL)
      .then(({ settings, options }) => {
        setAppSettings(settings)
        setSettingsOptions(options)
        applyAppDefaultsToBuildScreen(settings)
        setSelectedDesignSystemId(settings.design_system || '')
      })
      .catch(() => {})
  }, [applyAppDefaultsToBuildScreen])

  // Starter gallery: fill the Describe form from a curated brief. Only fills
  // state — nothing builds until the user clicks Build.
  const [selectedStarterId, setSelectedStarterId] = useState<string | null>(null)
  const [starterNotice, setStarterNotice] = useState<string | null>(null)
  const applyStarter = async (summary: StarterSummary) => {
    try {
      const starter = await fetchStarter(API_URL, summary.id)
      setBuildMode('freeflow')
      setPrompt(starter.prompt)
      setComponentLib(starter.component_lib)
      let sys: DesignSystem | undefined
      if (starter.design_system) {
        // Create once (idempotent by the slug of its name), then select it.
        // Selecting it, or a saved system with the same name, keeps the
        // starter's library set above: design systems carry none.
        try {
          sys = await createDesignSystem(API_URL, starter.design_system)
        } catch {
          /* 409 already exists — fall through to the lookup */
        }
        const list = await reloadDesignSystems()
        sys = sys ?? list.find(d => d.name === starter.design_system!.name)
      }
      // The selected design system sets the color mode with its brand
      // colors; a starter has none of its own. Without a selected system the
      // app default applies. The notice names a saved system whose color mode
      // differs from the starter's.
      applyDesignSystem(sys ?? null)
      const { theme_mode, notice } = starterColorMode(starter.design_system, sys ?? null, appSettings.theme_mode)
      setPreviewTheme(theme_mode)
      setSelectedStarterId(starter.id)
      setStarterNotice(notice)
      window.setTimeout(() => setStarterNotice(null), 4000)
      requestAnimationFrame(() => textareaRef.current?.focus())
    } catch (e) {
      setStarterNotice(`Could not load that example: ${e}`)
      window.setTimeout(() => setStarterNotice(null), 5000)
    }
  }

  // Selecting a design system records its id for the build payload and applies
  // its color mode and brand colors. It never changes the component library:
  // that stays what the composer shows (a loaded starter's, or the user's pick).
  const applyDesignSystem = (sys: DesignSystem | null) => {
    setSelectedDesignSystemId(sys?.id ?? '')
    if (sys) {
      const { theme_mode, brand_colors } = designSystemComposerValues(sys)
      setPreviewTheme(theme_mode)
      setBrandColors(brand_colors)
    }
  }

  const handleSaveAppSettings = async (next: AppSettings) => {
    const saved = await saveAppSettings(API_URL, next)
    setAppSettings(saved)
    applyAppDefaultsToBuildScreen(saved)
  }

  const handleSaveProjectSettings = async (next: Settings) => {
    if (!currentProjectId || !projectSettings) return
    // Only what the user changed in the dialog. The rest comes from the
    // backend's current values, so a wider tool trust or agent shown from an
    // earlier read is not granted again to a folder replaced since. A tool
    // trust or agent choice carries the directory token of the read shown,
    // so the backend grants it only to that folder.
    const patch = projectSettingsPatch(projectSettings, next, projectDirectoryToken)
    try {
      const saved = await saveProjectSettings(API_URL, currentProjectId, patch)
      setProjectSettings(saved.settings)
      setProjectDirectoryToken(saved.directory_token)
    } catch (e) {
      // 409: another folder is at the project's path now. Show its settings,
      // so the dialog's error is followed by a choice made for that folder.
      if (e instanceof ApiError && e.status === 409) {
        const fresh = await fetchProjectSettings(API_URL, currentProjectId).catch(() => null)
        if (fresh) {
          setProjectSettings(fresh.settings)
          setProjectDirectoryToken(fresh.directory_token)
        }
      }
      throw e
    }
  }

  // Keep projectSettings in sync with whichever project is open (opened, just built, or closed)
  useEffect(() => {
    if (!currentProjectId) {
      setProjectSettings(null)
      setProjectDirectoryToken(null)
      return
    }
    let cancelled = false
    fetchProjectSettings(API_URL, currentProjectId)
      .then(read => {
        if (cancelled) return
        setProjectSettings(read.settings)
        setProjectDirectoryToken(read.directory_token)
      })
      .catch(() => {
        if (cancelled) return
        setProjectSettings(null)
        setProjectDirectoryToken(null)
      })
    return () => { cancelled = true }
  }, [currentProjectId])

  // Compact switcher in chat mode: persist a single field on the open project
  const patchProjectSettings = async (patch: Partial<Settings>) => {
    if (!currentProjectId) return
    try {
      const saved = await saveProjectSettings(API_URL, currentProjectId, patch)
      setProjectSettings(saved.settings)
      setProjectDirectoryToken(saved.directory_token)
    } catch (e) {
      console.error('Failed to update project settings:', e)
      setEditLogs(prev => [...prev, { type: 'error', content: 'Could not save the setting change — it was not applied' }])
    }
  }

  // Building phase animation state
  const [buildElapsed, setBuildElapsed] = useState(0)
  const [buildStatusIdx, setBuildStatusIdx] = useState(0)
  const [buildTipIdx, setBuildTipIdx] = useState(0)

  useEffect(() => {
    if (buildPhase !== 'building') {
      setBuildElapsed(0)
      setBuildStatusIdx(0)
      setBuildTipIdx(0)
      return
    }
    const timer = setInterval(() => setBuildElapsed(s => s + 1), 1000)
    const statusTimer = setInterval(() => setBuildStatusIdx(i => (i + 1) % BUILD_STATUS_MESSAGES.length), 4000)
    const tipTimer = setInterval(() => setBuildTipIdx(i => (i + 1) % BUILD_TIPS.length), 8000)
    return () => { clearInterval(timer); clearInterval(statusTimer); clearInterval(tipTimer) }
  }, [buildPhase])

  // Chat composer state and flows (Build/Ask composers, chat log, attachment
  // chips, sendEditMessage/sendAskMessage/makeThisChange) live in
  // useChatStream; the lazy getter hands it the current render's values.
  const {
    editInput, setEditInput,
    editLogs, setEditLogs,
    editLoading,
    composerMode, setComposerMode,
    freshThread, setFreshThread,
    attachedScreenshot, setAttachedScreenshot,
    attachedElements, setAttachedElements,
    editInputRef,
    sendEditMessage,
    sendAskMessage,
    makeThisChange,
  } = useChatStream(() => ({
    apiUrl: API_URL,
    currentProjectId,
    ensureKiroAuth,
    stopVersionPreview,
    hasConversation,
    setHasConversation,
    setActiveFiles,
    setCurrentVersion,
    fetchHistory,
    refreshPreview,
    previewUnavailable,
    setPreviewUnavailable,
    projectStreamSignal,
    isAbort,
  }))
  const [hasConversation, setHasConversation] = useState(false)  // Track if project has conversation history
  const [deviceFrame, setDeviceFrame] = useState<DeviceFrame>('none')
  const [actionsOpen, setActionsOpen] = useState(false)
  const [generatingSpec, setGeneratingSpec] = useState(false)
  const [generatedSpec, setGeneratedSpec] = useState<string | null>(null)
  const [capturingMockups, setCapturingMockups] = useState(false)
  const [showResizeModal, setShowResizeModal] = useState(false)
  const pendingAfterResize = useRef<(() => void) | null>(null)
  const [screenshotCount, setScreenshotCount] = useState(0)
  const [activeFiles, setActiveFiles] = useState<string[]>([])
  const [showDetails, setShowDetails] = useState(true)
  const [expandedDetails, setExpandedDetails] = useState<Set<number>>(new Set())
  // Version history state and flows (versions list, read-only version preview
  // + amber banner, non-destructive rewind) live in useVersions; the lazy
  // getter hands it the current render's values.
  const {
    versions, setVersions,
    currentVersion, setCurrentVersion,
    historyBytes,
    rewindingTo,
    versionPreview, setVersionPreview,
    versionPreviewLoading, setVersionPreviewLoading,
    fetchHistory,
    stopVersionPreview,
    previewVersion,
    rewindToVersion,
  } = useVersions(() => ({
    apiUrl: API_URL,
    currentProjectId,
    projectStreamSignal,
    projectStreamsRef,
    setEditLogs,
    setInspectorActive,
    setInspectorElement,
    setInlineEditing,
    editLoading,
    refreshPreview,
    previewUnavailable,
    setPreviewUnavailable,
    isAbort,
    showChat: () => { setSidebarTab('chat'); setChatCollapsed(false) },
  }))
  const [showComponentPreview, setShowComponentPreview] = useState(false)
  const [previewTheme, setPreviewTheme] = useState<'dark' | 'light'>('dark')
  // Annotation: pencil on the attachment chip opens a canvas editor; the hint shows on every new attachment
  const [annotating, setAnnotating] = useState(false)
  const [annotateHint, setAnnotateHint] = useState(false)
  const attachScreenshot = (shot: {filename: string, dataUrl: string} | null) => {
    setAttachedScreenshot(shot)
    setAnnotateHint(!!shot)
    if (shot) setChatCollapsed(false)
  }
  const [clearingChat, setClearingChat] = useState(false)

  const beginInlineTextEdit = (loc: string) => {
    if (!iframeRef.current?.contentWindow || versionPreview) return
    setInlineEditing(true)
    setInspectorElement(null)
    const nonce = inlineEditSession.begin(loc)
    postToPreview(iframeRef.current, { type: 'ncfb:edit-text', loc, nonce })
  }

  // Design critique state
  // Versions is a real tab, not a boolean rendered inside the Chat branch: a
  // boolean could not be reached from Review and toggled off on a re-click.
  const [sidebarTab, setSidebarTab] = useState<'chat' | 'review' | 'versions'>('chat')
  // Whether the Versions tab is showing. Saves don't check it: every save
  // that reports a version refreshes the list, which also feeds the header
  // badge, Export deck and Capture. usePreviewBridge still lists it among
  // its effect's dependencies.
  const historyOpen = sidebarTab === 'versions'
  const [critiqueFindings, setCritiqueFindings] = useState<CritiqueFinding[]>([])
  const [critiqueLoading, setCritiqueLoading] = useState(false)
  // A review is a full Kiro run over the source and takes minutes. The tab
  // shows when it started (a live timer), Kiro's current step, and a Cancel;
  // the last result is saved by the backend and loaded on the next visit.
  const [critiqueStartedAt, setCritiqueStartedAt] = useState<number | null>(null)
  const [critiqueActivity, setCritiqueActivity] = useState<string | null>(null)
  const [critiqueSavedAt, setCritiqueSavedAt] = useState<string | null>(null)
  const [critiqueNotice, setCritiqueNotice] = useState<{ kind: 'error' | 'cancelled'; text: string } | null>(null)
  // Whether the saved review has been looked up for the open project.
  const critiqueCheckedRef = useRef(false)
  const [critiqueNow, setCritiqueNow] = useState(() => Date.now())
  useEffect(() => {
    if (!critiqueLoading) return
    const t = window.setInterval(() => setCritiqueNow(Date.now()), 1000)
    return () => window.clearInterval(t)
  }, [critiqueLoading])
  const critiqueRequestRef = useRef<AbortController | null>(null)
  const runCritique = async () => {
    if (!currentProjectId) return
    if (critiqueRequestRef.current && !critiqueRequestRef.current.signal.aborted) return
    // Register before auth: leaving during preflight must cancel this request too.
    const controller = projectStreamSignal()
    critiqueRequestRef.current = controller
    setCritiqueLoading(true)
    setCritiqueNotice(null)
    setCritiqueActivity(null)
    setCritiqueStartedAt(Date.now())
    setCritiqueNow(Date.now())
    let completed = false
    let failure: string | null = null
    try {
      if (!(await ensureKiroAuth(controller.signal)) || controller.signal.aborted) return
      const response = await api.chat.designCritiqueStream(API_URL, currentProjectId, controller.signal)
      // The previous review stays on screen state until a new one completes,
      // so a cancelled or failed run leaves it in place.
      await readCritiqueStream(response, controller.signal, (findings, createdAt) => {
        completed = true
        setCritiqueFindings(findings)
        setCritiqueSavedAt(createdAt)
      }, error => {
        failure = error
        setEditLogs(prev => [...prev, { type: 'error', content: `Critique: ${error}` }])
      }, setCritiqueActivity)
      if (!completed && !failure && !controller.signal.aborted) failure = 'The review ended without results.'
    } catch (error) {
      if (!controller.signal.aborted) {
        failure = String(error)
        setEditLogs(prev => [...prev, { type: 'error', content: `Critique failed: ${error}` }])
      }
    } finally {
      projectStreamsRef.current.delete(controller)
      if (critiqueRequestRef.current === controller) {
        critiqueRequestRef.current = null
        if (!controller.signal.aborted) {
          setCritiqueLoading(false)
          setCritiqueStartedAt(null)
          if (failure) setCritiqueNotice({ kind: 'error', text: failure })
        }
      }
    }
  }
  const cancelCritique = () => {
    const controller = critiqueRequestRef.current
    if (!controller) return
    // Aborting the fetch closes the SSE stream; the backend kills kiro-cli
    // when its consumer goes away.
    controller.abort()
    projectStreamsRef.current.delete(controller)
    critiqueRequestRef.current = null
    setCritiqueLoading(false)
    setCritiqueStartedAt(null)
    setCritiqueActivity(null)
    setCritiqueNotice({ kind: 'cancelled', text: 'Review cancelled.' })
  }
  // Opening the tab: show what is already there; else the saved review if
  // there is one; else start a run. A notice (cancelled / failed) is left for
  // the user to act on rather than silently retried.
  const openReview = async () => {
    if (!currentProjectId || critiqueLoading || critiqueFindings.length > 0 || critiqueNotice) return
    if (critiqueCheckedRef.current) { void runCritique(); return }
    critiqueCheckedRef.current = true
    const controller = projectStreamSignal()
    critiqueRequestRef.current = controller
    let saved: ReturnType<typeof parseSavedCritique> = null
    try {
      const r = await api.chat.designCritiqueSaved(API_URL, currentProjectId, controller.signal)
      if (r.ok) saved = parseSavedCritique(r.data)
    } catch {
      saved = null
    } finally {
      projectStreamsRef.current.delete(controller)
      if (critiqueRequestRef.current === controller) critiqueRequestRef.current = null
    }
    if (controller.signal.aborted) return
    if (saved) {
      setCritiqueFindings(saved.findings)
      setCritiqueSavedAt(saved.createdAt)
    } else {
      void runCritique()
    }
  }

  // Reference images state (build screen + chat indicator)
  type ReferenceImage = { filename: string; description: string; added_at: string; image?: string }
  const [referenceImages, setReferenceImages] = useState<ReferenceImage[]>([])
  const refImageInputRef = useRef<HTMLInputElement>(null)
  // A picked file waits here until the user describes it. The backend
  // requires a description, and it is collected inline because Electron does
  // not implement window.prompt (it throws "prompt() is not supported").
  const [pendingRefImage, setPendingRefImage] = useState<{ image: string; name: string } | null>(null)
  const [pendingRefDescription, setPendingRefDescription] = useState('')
  const [viewedRefImage, setViewedRefImage] = useState<{ image: string; description: string } | null>(null)
  const cancelPendingReferenceImage = () => {
    setPendingRefImage(null)
    setPendingRefDescription('')
  }
  // Pull the persisted reference images (each with its image data URL) for an
  // existing project, so the grid reflects what is actually stored on disk.
  const refreshReferenceImages = async (projectId: string) => {
    const { data } = await api.screenshots.referenceImages(API_URL, projectId)
    setReferenceImages(data.references || [])
  }
  const addPendingReferenceImage = async () => {
    const description = pendingRefDescription.trim()
    if (!pendingRefImage || !description) return
    if (currentProjectId) {
      // Existing/open project: persist immediately so the image survives a
      // reload and is used by every later build/edit, not just this session.
      const { data } = await api.screenshots.uploadReferenceImage(API_URL, currentProjectId, {
        image: pendingRefImage.image,
        description,
      })
      if (data.error) {
        setEditLogs(prev => [...prev, { type: 'error', content: data.error || 'Could not save the reference image' }])
        return
      }
      await refreshReferenceImages(currentProjectId)
    } else {
      // Naming screen: the project does not exist yet, so hold the image in
      // state; the create-build request persists it (kiro_integration).
      setReferenceImages(prev => [...prev, {
        filename: `local-${Date.now()}`,
        description,
        added_at: new Date().toISOString(),
        image: pendingRefImage.image,
      }])
    }
    cancelPendingReferenceImage()
  }
  const removeReferenceImage = async (index: number) => {
    const ref = referenceImages[index]
    // A persisted image (real filename) is deleted on the backend; a pending
    // local-* image added on the naming screen is only in state.
    if (currentProjectId && ref && !ref.filename.startsWith('local-')) {
      await api.screenshots.deleteReferenceImage(API_URL, currentProjectId, ref.filename)
      await refreshReferenceImages(currentProjectId)
      return
    }
    setReferenceImages(prev => prev.filter((_, j) => j !== index))
  }

  // Diff view state
  const [diffData, setDiffData] = useState<{ timestamp: string; version: number; file_count: number; diffs: { file: string; status: string; collapsed: boolean; diff: string }[] } | null>(null)
  const [diffLoading, setDiffLoading] = useState(false)
  // The Compare button disables itself while the diff loads, and Chromium drops
  // focus from a disabled element, so by the time the viewer mounts nothing is
  // focused. Remember the button here so closing the viewer can focus it again.
  const diffOpenerRef = useRef<HTMLElement | null>(null)

  // Navigation map state
  const [navRoutes, setNavRoutes] = useState<{ path: string; component: string | null; label: string; redirect?: boolean; sample?: string | null }[]>([])
  // Route discovery is a maintained piece of project state: fetched when the
  // preview is ready and after each build, and refreshed by the features that
  // consume it (Export deck, Capture all). It used to be fetched only inside
  // enterPresentation(), so every other consumer saw an empty list.
  const [navRoutesState, setNavRoutesState] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const [navMap, setNavMap] = useState<NavigationMap | null>(null)
  const [navMapLoading, setNavMapLoading] = useState(false)
  const [toolsMenu, setToolsMenu] = useState<'closed' | 'menu' | 'pages' | 'components' | 'data' | 'code'>('closed')
  const [codeTarget, setCodeTarget] = useState<{ file: string; line?: number } | null>(null)
  // Deep link into the read-only code view (inspector, error panel, diff headers).
  const openCode = (file: string, line?: number) => {
    setCodeTarget({ file, line })
    setToolsMenu('code')
  }
  const looksLikeProjectFile = (source: string) => /^(src|data|public)\/[^\s:]+\.(tsx?|jsx?|css|json|html)$/.test(source)

  // Runtime error capture state
  const [deckDialogOpen, setDeckDialogOpen] = useState(false)
  const [captureProgress, setCaptureProgress] = useState<{ index: number; total: number; route: string } | null>(null)

  // Bulk capture results → persist screenshots (route index) and surface per-page errors.
  const persistCaptureResults = async (results: CaptureResult[]) => {
    if (!currentProjectId) return
    const items = results.filter(r => r.png).map(r => ({ route: r.route, image: `data:image/png;base64,${r.png}` }))
    if (items.length) {
      try {
        const r = await api.screenshots.saveBulk(API_URL, currentProjectId, items)
        if (!r.ok) {
          const d = await readJsonOrEmpty<ErrorBody>(r)
          setEditLogs(prev => [...prev, {type: 'error', content: `Saving captures failed: ${errorMessage(d, String(r.status))}`}])
        } else {
          // The route index keeps the newest thumbnail, but the ZIP retains every saved file.
          const { saved } = await readJsonOrEmpty<{ saved: unknown[] }>(r)
          const added = Array.isArray(saved) ? saved.length : 0
          const total = await api.screenshots.list(API_URL, currentProjectId)
            .then(({ ok, data }) => ok ? data.manualCount : undefined)
            .catch(() => undefined)
          if (currentProjectIdRef.current === currentProjectId) {
            setScreenshotCount(prev => total ?? prev + added)
          }
        }
      } catch (e) {
        setEditLogs(prev => [...prev, {type: 'error', content: `Saving captures failed: ${String(e)}`}])
      }
    }
    const now = Date.now()
    const found: RuntimeError[] = results.flatMap(r => r.errors.map(e => ({
      kind: e.kind, message: e.message, stack: '', source: e.source, line: e.line, col: null, time: now, route: r.route,
    })))
    if (found.length) {
      setRuntimeErrors(prev => {
        const seen = new Set(prev.map(p => `${p.route ?? ''}|${p.message}|${p.source}:${p.line}`))
        const fresh = found.filter(f => !seen.has(`${f.route ?? ''}|${f.message}|${f.source}:${f.line}`))
        return [...prev, ...fresh].slice(-50)
      })
    }
  }

  const captureAllPages = async () => {
    const bridge = window.noCodeFrontendBuilder
    if (!currentProjectId || !previewUrl || !bridge?.captureRoutes) {
      setEditLogs(prev => [...prev, {type: 'error', content: 'Capture all pages is available in the desktop app once the preview is running.'}])
      return
    }
    // Refresh rather than trust state: the list is cheap (the backend caches
    // parses) and a build may have added pages since it was last fetched.
    const fresh = await fetchNavRoutes()
    const all = fresh ?? navRoutes
    const targets = captureTargets(all)
    const routes = targets.map(t => t.visit)
    const skipped = skippedRoutes(all)
    if (routes.length === 0) {
      setEditLogs(prev => [...prev, {type: 'error', content: fresh === null ? 'Could not read the project\'s routes. Is the preview running?' : 'No routes found to capture.'}])
      return
    }
    const unsub = bridge.onCaptureProgress?.(p => setCaptureProgress(p))
    try {
      setCaptureProgress({ index: 0, total: routes.length, route: routes[0] })
      // Capture in the scheme the user is looking at: the override if they
      // toggled one, else what the preview reports it is showing. With
      // neither (an older plugin), force nothing: the capture window loads
      // the same page fresh, so it comes up in the same default the preview
      // did. The project's theme_mode setting is NOT used — the page can
      // disagree with it, and the screenshot must match the preview.
      const res = await bridge.captureRoutes({ devUrl: new URL(previewUrl).origin, routes, width: 1440, height: 900, theme: themeOverride ?? previewScheme ?? null })
      if (!res.success) throw new Error(res.error || 'Capture failed')
      if (res.cancelled) { setEditLogs(prev => [...prev, {type: 'info', content: 'Capture cancelled'}]); return }
      // Results come back under the visited path; the thumbnail index and the
      // flow map are keyed by the route's own path (`/patients/:patientId`).
      const results = remapCaptureResults(res.results, targets)
      await persistCaptureResults(results)
      const ok = results.filter(r => r.png).length
      const errs = results.reduce((n, r) => n + r.errors.length, 0)
      setEditLogs(prev => [...prev, {type: 'complete', content: `📸 Captured ${ok}/${routes.length} pages${errs ? ` · ${errs} runtime error${errs === 1 ? '' : 's'} found` : ''}${skipped.length ? ` · ${skipped.length} dynamic route${skipped.length === 1 ? '' : 's'} skipped (${skipped.map(r => r.path).join(', ')}) — no sample id in the project's data` : ''}`}])
    } catch (e) {
      setEditLogs(prev => [...prev, {type: 'error', content: `Capture failed: ${e instanceof Error ? e.message : String(e)}`}])
    } finally {
      unsub?.()
      setCaptureProgress(null)
    }
  }
  const [errorsPanelOpen, setErrorsPanelOpen] = useState(false)

  // Component isolation state
  const [components, setComponents] = useState<{ name: string; file: string }[]>([])
  // The panel used to render "No components found" while the request was still
  // in flight, and again on any error, so three different situations looked
  // identical. Track which one we are actually in.
  const [componentsState, setComponentsState] = useState<'idle' | 'loading' | 'loaded' | 'error'>('idle')
  const [componentsError, setComponentsError] = useState<string | null>(null)
  
  const fileInputRef = useRef<HTMLInputElement>(null)
  const actionsMenuRef = useRef<HTMLDivElement>(null)
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const buildLogsRef = useRef<HTMLDivElement>(null)
  const editLogsRef = useRef<HTMLDivElement>(null)
  const iframeRef = useRef<HTMLIFrameElement>(null)
  // Correlates ncfb:text-edited replies with the edit the user started.
  const inlineEditSession = useRef(createInlineEditSession()).current
  const activePreviewUrl = versionPreview?.url ?? previewUrl

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, chatLoading, streamingContent])

  useEffect(() => {
    buildLogsRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [buildLogs])

  useEffect(() => {
    editLogsRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [editLogs])

  // A hidden chat can't scroll or take focus. When it is shown again, bring
  // its newest entry into view and finish a pending focusComposer().
  useEffect(() => {
    if (chatCollapsed) return
    editLogsRef.current?.scrollIntoView({ block: 'end' })
    if (focusComposerOnShow.current) {
      focusComposerOnShow.current = false
      editInputRef.current?.focus()
    }
  }, [chatCollapsed, editInputRef])

  /** Focus the chat composer after a flow fills it, showing a hidden chat first. */
  const focusComposer = () => {
    if (chatCollapsed) {
      focusComposerOnShow.current = true
      setChatCollapsed(false)
    } else {
      requestAnimationFrame(() => editInputRef.current?.focus())
    }
  }

  // Save chat history whenever editLogs changes
  useEffect(() => {
    if (currentProjectId && editLogs.length > 0) {
      saveChatHistory(currentProjectId, editLogs, hasConversation)
    }
  }, [editLogs, hasConversation, currentProjectId])

  // Close actions menu on click outside or Escape key
  useEffect(() => {
    if (!actionsOpen) return
    const handleClickOutside = (e: MouseEvent) => {
      if (actionsMenuRef.current && !actionsMenuRef.current.contains(e.target as Node)) {
        setActionsOpen(false)
      }
    }
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setActionsOpen(false)
    }
    document.addEventListener('mousedown', handleClickOutside)
    document.addEventListener('keydown', handleEscape)
    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
      document.removeEventListener('keydown', handleEscape)
    }
  }, [actionsOpen])

  // Cmd+K command palette shortcut
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault()
        setShowCommandPalette(prev => !prev)
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [])

  // Handle paste event for screenshots
  useEffect(() => {
    const handlePaste = async (e: ClipboardEvent) => {
      if (!currentProjectId || appView !== 'building' || buildPhase !== 'ready') return
      
      const items = e.clipboardData?.items
      if (!items) return
      
      for (const item of items) {
        if (item.type.startsWith('image/')) {
          e.preventDefault()
          
          const blob = item.getAsFile()
          if (!blob) continue
          
          const reader = new FileReader()
          reader.onload = async (event) => {
            const dataUrl = event.target?.result as string
            
            // Send to backend
            try {
              const { data } = await api.screenshots.save(API_URL, currentProjectId, {
                image: dataUrl,
                description: 'Pasted screenshot',
                source: 'manual'
              })
              
              if (data.screenshot) {
                attachScreenshot({
                  filename: data.screenshot.filename,
                  dataUrl: dataUrl
                })
                setScreenshotCount(prev => prev + 1)
                // Persist the pasted image as a reference too, so it is kept as
                // design guidance rather than being one-shot edit context.
                try {
                  const { data: refData } = await api.screenshots.uploadReferenceImage(API_URL, currentProjectId, {
                    image: dataUrl,
                    description: 'Pasted screenshot',
                  })
                  if (!refData.error) {
                    const { data: listData } = await api.screenshots.referenceImages(API_URL, currentProjectId)
                    setReferenceImages(listData.references || [])
                  }
                } catch { /* non-fatal: the edit still has the attached screenshot */ }
              } else {
                setEditLogs(prev => [...prev, { type: 'error', content: data.error || 'Could not attach the pasted image' }])
              }
            } catch (error) {
              console.error('Failed to save pasted screenshot:', error)
              setEditLogs(prev => [...prev, { type: 'error', content: 'Could not attach the pasted image' }])
            }
          }
          reader.readAsDataURL(blob)
          break
        }
      }
    }
    
    window.addEventListener('paste', handlePaste)
    return () => window.removeEventListener('paste', handlePaste)
    // setEditLogs (from useChatStream) is a stable setter; attachScreenshot was already deliberately omitted. Same deps as before the extraction.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentProjectId, appView, buildPhase])

  const addColorSchemeSupport = () => {
    const want = themeUnsupported ?? 'dark'
    const block = `Add full ${want}-mode support to this app. The \`dark\` class on <html> is the single source of truth for the colour scheme (the builder toggles it live): every surface colour (page and card backgrounds, text, borders) must come from a theme token with values for both schemes; nothing hard-coded. Keep the current ${want === 'dark' ? 'light' : 'dark'}-mode design unchanged. For MUI or Ant Design, read the scheme with the useColorScheme() hook in src/hooks/useColorScheme.ts (create it if missing: it observes the <html> class with a MutationObserver) and feed it into palette.mode / theme.darkAlgorithm.`
    setEditInput(prev => prev ? prev + '\n\n' + block : block)
    setThemeUnsupported(null)
    focusComposer()
  }
  // theme_mode is always 'dark' or 'light' (there is no 'system' mode), yet the
  // generated shadcn/Cloudscape/Chakra apps carry both palettes, so the override
  // is always offered. It is best-effort (MUI cannot be flipped from the DOM).
  const themeToggleAvailable = true

  const fixRuntimeError = (err: RuntimeError) => {
    const frames = err.stack.split('\n').filter(Boolean).slice(0, 5).join('\n')
    const where = err.source ? `${err.source}${err.line ? `:${err.line}` : ''}` : ''
    const block = `Fix this runtime error:\n\`\`\`\n${err.message}${where ? `\n  at ${where}` : ''}${frames ? `\n${frames}` : ''}\n\`\`\``
    setEditInput(prev => prev ? prev + '\n\n' + block : block)
    setErrorsPanelOpen(false)
    focusComposer()
  }

  // ---- Presentation mode ----------------------------------------------------
  // Fullscreen demo view: the existing preview iframe is promoted to a fixed
  // full-window layer (no remount, so in-app state survives) and all builder
  // chrome is hidden. Uses the HTML Fullscreen API in the renderer — no IPC.
  const [presenting, setPresenting] = useState(false)
  const [presentControlsVisible, setPresentControlsVisible] = useState(false)
  const [presentRouteIdx, setPresentRouteIdx] = useState(0)
  const presentHideTimer = useRef<number | null>(null)
  const presentStageRef = useRef<HTMLDivElement>(null)

  const showPresentControls = () => {
    setPresentControlsVisible(true)
    if (presentHideTimer.current) window.clearTimeout(presentHideTimer.current)
    presentHideTimer.current = window.setTimeout(() => setPresentControlsVisible(false), 2000)
  }

  const enterPresentation = async () => {
    if (!previewUrl || buildPhase !== 'ready') return
    setInspectorActive(false)
    setInspectorElement(null)
    setToolsMenu('closed')
    setA11yPanelOpen(false)
    setErrorsPanelOpen(false)
    setPresenting(true)
    // Sync the route index to wherever the preview currently is
    fetchNavRoutes()
    try {
      const current = iframeRef.current ? new URL(iframeRef.current.src).pathname : '/'
      setPresentRouteIdx(Math.max(0, navRoutes.findIndex(r => r.path === current)))
    } catch { setPresentRouteIdx(0) }
    try {
      if (!document.fullscreenElement) await document.documentElement.requestFullscreen()
    } catch { /* fullscreen may be blocked; the fixed layer still works */ }
    showPresentControls()
    // Take keyboard focus back from the iframe so arrow keys reach us
    window.setTimeout(() => presentStageRef.current?.focus(), 50)
  }

  const exitPresentation = () => {
    setPresenting(false)
    setPresentControlsVisible(false)
    if (document.fullscreenElement) document.exitFullscreen().catch(() => {})
  }

  const presentGo = (delta: number) => {
    if (navRoutes.length < 2 || !iframeRef.current || !previewUrl) return
    const next = (presentRouteIdx + delta + navRoutes.length) % navRoutes.length
    setPresentRouteIdx(next)
    const url = new URL(previewUrl)
    url.pathname = navRoutes[next].path
    iframeRef.current.src = url.toString()
    showPresentControls()
    presentStageRef.current?.focus()
  }

  // Leaving browser fullscreen (Esc handled by the platform) also leaves presentation
  useEffect(() => {
    const onFs = () => { if (!document.fullscreenElement && presenting) exitPresentation() }
    document.addEventListener('fullscreenchange', onFs)
    return () => document.removeEventListener('fullscreenchange', onFs)
  }, [presenting])

  // Keyboard: Cmd/Ctrl+Shift+P toggles; in presentation, arrows cycle routes and Esc exits
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === 'p') {
        e.preventDefault()
        if (presenting) exitPresentation(); else enterPresentation()
        return
      }
      if (!presenting) return
      if (e.key === 'Escape') { e.preventDefault(); exitPresentation() }
      else if (e.key === 'ArrowRight') { e.preventDefault(); presentGo(1) }
      else if (e.key === 'ArrowLeft') { e.preventDefault(); presentGo(-1) }
    }
    window.addEventListener('keydown', onKey)
    // In the desktop shell the main process relays these keys while HTML
    // fullscreen is active. Only act on the relay when the preview iframe has
    // focus; otherwise the window keydown above already handled the key.
    const unsubRelay = presenting
      ? window.noCodeFrontendBuilder?.onPresentationKey?.(key => {
          if (document.activeElement?.tagName !== 'IFRAME') return
          if (key === 'Escape') exitPresentation()
          else if (key === 'ArrowRight') presentGo(1)
          else if (key === 'ArrowLeft') presentGo(-1)
        })
      : undefined
    return () => { window.removeEventListener('keydown', onKey); unsubRelay?.() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [presenting, presentRouteIdx, navRoutes, previewUrl, buildPhase])

  // Leaving the ready phase ends the presentation
  useEffect(() => { if (buildPhase !== 'ready' && presenting) exitPresentation() }, [buildPhase]) // eslint-disable-line react-hooks/exhaustive-deps

  // Accessibility scan state (axe score/violations, scan requests, shared
  // preview timers, Fix-with-Kiro prefill) lives in useA11yScan. Deps are
  // passed per render, matching the former inline closures.
  const {
    a11yScore, setA11yScore,
    a11yViolations, setA11yViolations,
    a11yPanelOpen, setA11yPanelOpen,
    a11yScanning, setA11yScanning,
    a11yError, setA11yError,
    a11yPath, setA11yPath,
    a11yRescanTimer,
    previewLoadTimer,
    clearPreviewTimers,
    requestA11yScan,
    fixA11yWithKiro,
  } = useA11yScan({
    activePreviewUrl,
    iframeRef,
    setEditInput,
    editInputRef,
  })

  // Inspector state and flows (element selection, deterministic inline text
  // edit, Edit in Data, enable/disable handshake) live in useInspector. Deps
  // are passed per render so the useCallback and the phase-teardown effect
  // keep their exact dependency arrays.
  const {
    inspectorActive, setInspectorActive,
    inspectorElement, setInspectorElement,
    inlineEditing, setInlineEditing,
    dataInitialFile, setDataInitialFile,
    rejectSourceTextEdit,
    applySourceTextEdit,
    openTextInData,
    toggleInspector,
  } = useInspector({
    apiUrl: API_URL,
    activePreviewUrl,
    versionPreview,
    currentProjectId,
    buildPhase,
    iframeRef,
    projectStreamSignal,
    projectStreamsRef,
    setEditLogs,
    setCurrentVersion,
    fetchHistory,
    setToolsMenu,
  })

  // The iframe postMessage bridge (three window message listeners, load-time
  // subscriptions, theme override) lives in usePreviewBridge. Deps are passed
  // per render so the effects keep their exact dependency arrays.
  const {
    themeOverride,
    previewScheme,
    themeUnsupported, setThemeUnsupported,
    runtimeErrors, setRuntimeErrors,
    postToPreview,
    toggleThemeOverride,
    onPreviewLoad,
  } = usePreviewBridge({
    activePreviewUrl,
    iframeRef,
    inspectorActive,
    versionPreview,
    currentProjectId,
    historyOpen,
    setInspectorElement,
    applySourceTextEdit,
    rejectSourceTextEdit,
    setInlineEditing,
    inlineEditSession,
    setEditLogs,
    toggleInspector,
    setA11yScanning,
    setA11yPath,
    setA11yScore,
    setA11yViolations,
    setA11yError,
    a11yRescanTimer,
    requestA11yScan,
    clearPreviewTimers,
    previewLoadTimer,
  })

  // Load versions and routes once a project is ready so the header badge, the
  // panel, Export deck, and Capture all are populated. buildPhase returns to
  // 'ready' after every build, so routes added by Kiro are picked up too.
  useEffect(() => {
    if (buildPhase === 'ready' && currentProjectId) {
      fetchHistory()
      fetchNavRoutes()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [buildPhase, currentProjectId])

  // Check kiro-cli sign-in status via the backend. Fails open: if the check
  // itself errors (old backend, Flask not up yet), don't block the user.
  const checkKiroAuth = async (): Promise<{ installed: boolean; logged_in: boolean }> => {
    try {
      const res = await api.kiro.authStatus(API_URL)
      if (!res.ok) return { installed: true, logged_in: true }
      return res.data
    } catch {
      return { installed: true, logged_in: true }
    }
  }

  // Verify kiro-cli is signed in before starting Kiro-driven work. Shows a
  // blocking dialog with instructions when it isn't; returns false to abort.
  const ensureKiroAuth = async (signal?: AbortSignal): Promise<boolean> => {
    const status = await checkKiroAuth()
    if (signal?.aborted) return false
    if (status.logged_in) return true

    const isWin = Boolean(window.noCodeFrontendBuilder?.isWindows || navigator.platform?.startsWith('Win'))

    setConfirmDialog({
      open: true,
      ...kiroAuthPrompt(status, isWin),
      variant: 'warning',
      confirmText: 'Check Again',
      onConfirm: async () => {
        const retry = await checkKiroAuth()
        if (retry.logged_in) {
          setConfirmDialog(prev => ({ ...prev, open: false }))
        } else {
          setConfirmDialog(prev => ({ ...prev, ...kiroAuthPrompt(retry, isWin, true) }))
        }
      },
    })
    return false
  }

  const handleBuildClick = async () => {
    const content = buildMode === 'spec' ? specContent : prompt
    if (!content.trim()) return

    // Check kiro-cli sign-in before entering the build flow
    if (!(await ensureKiroAuth())) return

    setAppView('building')
    setBuildPhase('naming')
    setProjectName('')
    // A new project starts with no reference images; the list may still hold
    // the images loaded for the project that was open before.
    setReferenceImages([])
    cancelPendingReferenceImage()
    setBuildLogs([])
    setEditLogs([])
    setPreviewUrl(null)
    setGeneratedSpec(null)
    setGeneratingSpec(false)
    setActiveTab('preview')
    setArchitectureContent(null)
  }

  // Mirrors the backend's PROJECT_NAME_PATTERN (backend/validation.py) so users
  // get instant feedback instead of a rejected build request
  const validateProjectName = (name: string): string | null => {
    const n = name.trim()
    if (!n) return null  // empty is handled by the disabled button, not an error message
    if (n.length > 64) return 'Project name must be 64 characters or less'
    if (!/^[a-zA-Z][a-zA-Z0-9 _-]*$/.test(n)) return 'Project name must start with a letter and contain only letters, numbers, spaces, hyphens, and underscores'
    return null
  }
  const newProjectNameError = validateProjectName(projectName)

  const goHome = async () => {
    setAttachedElements([])
    // If build is in progress, warn the user first
    const buildInProgress = buildPhase === 'building' || buildPhase === 'starting' || buildPhase === 'setup'
    if (buildInProgress) {
      const session = buildSessionRef.current
      setConfirmDialog({
        open: true,
        title: 'Build in Progress',
        description: `"${session?.name || projectName || 'Your project'}" is still building. Keep it building in the background and come back to it, or cancel the build. Cancelling discards the project unless its first version is already saved.`,
        confirmText: 'Run in background',
        variant: 'warning',
        secondaryText: 'Cancel build',
        onSecondary: () => {
          setConfirmDialog(prev => ({ ...prev, open: false }))
          const cancelled = session && session.phase !== 'ready' && session.phase !== 'error'
            ? { projectId: session.projectId, name: session.name.trim() } : undefined
          if (cancelled?.projectId) {
            setProjectsList(prev => prev.filter(p => p.id !== cancelled.projectId || p.status !== 'building'))
          }
          if (session) {
            // Aborting the stream makes the backend kill Kiro and stop the dev
            // server. It removes the partial project only if v0 was not yet
            // saved. Once it is saved (during the final preview restart),
            // the project is kept and its preview starts when it is opened.
            session.controller.abort()
            buildSessionRef.current = null
          }
          setBackgroundBuild(null)
          doGoHome({ skipStop: true, cancelled })
        },
        onConfirm: () => {
          setConfirmDialog(prev => ({ ...prev, open: false }))
          if (session) {
            session.background = true
            setBackgroundBuild({ projectId: session.projectId, name: session.name, phase: session.phase })
          }
          // Never /stop the backgrounded build's dev server on the way out
          doGoHome({ skipStop: true })
        }
      })
      return
    }
    doGoHome()
  }

  const doGoHome = async (opts?: { skipStop?: boolean; cancelled?: Pick<BuildSession, 'projectId' | 'name'> }) => {
    setGoingHome(true)
    abortProjectStreams()
    try {
      if (currentProjectId && !opts?.skipStop) {
        await api.projects.stop(API_URL, currentProjectId)
      }
      setCancelledBuild(opts?.cancelled ?? null)
      setAppView('home')
      setPreviewUrl(null)
      setVersionPreview(null)
      setCurrentProjectId(null)
      setBuildLogs([])
      setEditLogs([])
      setActiveFiles([])
      setShowDetails(false)
      setExpandedDetails(new Set())
      setHasConversation(false)
      setGeneratedSpec(null)
      setGeneratingSpec(false)
      
      // Cancel has its own refresh above, which waits out directory cleanup.
      if (!opts?.cancelled) {
        try {
          const { ok, data } = await api.projects.list(API_URL)
          if (ok && Array.isArray(data)) setProjectsList(data)
        } catch { /* empty */ }
      }
    } finally {
      setGoingHome(false)
    }
  }

  const refreshPreview = () => {
    if (iframeRef.current) {
      // Re-assigning the same URL forces the iframe to reload
      const currentSrc = iframeRef.current.src
      iframeRef.current.src = currentSrc
    }
    // onPreviewLoad re-subscribes to errors and re-runs the a11y scan
  }

  const openInBrowser = () => {
    if (previewUrl) {
      window.open(previewUrl, '_blank')
    }
  }

  const openInKiro = async () => {
    if (!currentProjectId) return
    if (!kiroIdeAvailable) {
      setEditLogs(prev => [...prev, { type: 'error', content: kiroIde?.message || KIRO_IDE_MISSING }])
      return
    }
    try {
      const { data } = await api.projects.openInKiro(API_URL, currentProjectId)
      if (data.error) {
        const error = data.error
        if (data.installed === false) setKiroIde({ installed: false, message: error })
        setEditLogs(prev => [...prev, { type: 'error', content: error }])
      }
    } catch (err) {
      setEditLogs(prev => [...prev, { type: 'error', content: `Could not open Kiro IDE: ${err}` }])
    }
  }

  const generateSpec = async () => {
    if (!currentProjectId || generatingSpec) return
    setGeneratingSpec(true)
    setActionsOpen(false)
    setGeneratedSpec(null)

    try {
      const response = await api.chat.generateSpecStream(API_URL, currentProjectId, projectStreamSignal().signal)
      let fullSpec = ''
      await readSseStream<StreamEvent>(response, data => {
        if (data.text) {
          fullSpec += data.text
          setGeneratedSpec(fullSpec)
        }
        if (data.done) {
          setGeneratingSpec(false)
        }
      })
    } catch (error) {
      if (!isAbort(error)) setGeneratedSpec('Error generating spec')
    } finally {
      setGeneratingSpec(false)
    }
  }

  const downloadSpec = () => {
    if (!generatedSpec) return
    const blob = new Blob([generatedSpec], { type: 'text/markdown' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${currentProjectId}-spec.md`
    a.click()
    URL.revokeObjectURL(url)
  }

  // Fix unfenced mermaid/sequence diagram blocks in markdown content
  const fixMermaidFences = (md: string): string => {
    const lines = md.split('\n')
    const result: string[] = []
    const diagramKeywords = /^(graph\s|flowchart\s|sequenceDiagram|classDiagram|stateDiagram|erDiagram|gantt|pie|gitGraph|participant\s)/
    let i = 0
    let insideFencedBlock = false

    while (i < lines.length) {
      const trimmed = lines[i].trim()

      // Track existing fenced code blocks so we don't touch them
      if (trimmed.startsWith('```')) {
        insideFencedBlock = !insideFencedBlock
        result.push(lines[i])
        i++
        continue
      }

      if (insideFencedBlock) {
        result.push(lines[i])
        i++
        continue
      }

      // Detect unfenced mermaid block: a standalone "mermaid" line followed by diagram content
      if (
        trimmed === 'mermaid' &&
        i + 1 < lines.length &&
        diagramKeywords.test(lines[i + 1].trim())
      ) {
        result.push('```mermaid')
        i++ // skip the bare "mermaid" line
        // Collect all diagram lines until we hit a markdown heading or two consecutive blank lines
        let consecutiveBlanks = 0
        while (i < lines.length) {
          const line = lines[i]
          if (line.trim().startsWith('#')) break
          if (line.trim() === '') {
            consecutiveBlanks++
            if (consecutiveBlanks >= 2) break
            i++
            continue
          }
          consecutiveBlanks = 0
          result.push(line)
          i++
        }
        result.push('```')
        continue
      }

      result.push(lines[i])
      i++
    }
    return result.join('\n')
  }

  /**
   * Generate (or show) the project's Documentation document.
   *
   * Three callers:
   *  - the Documentation tab, which shows a cached document or generates one;
   *  - a background run kicked off when a build finishes, which must neither
   *    switch tabs nor surface errors, and relies on the backend declining to
   *    re-run Kiro when a document already exists;
   *  - Refresh, which passes `force` to regenerate after the UI has changed.
   */
  const generateArchitecture = async ({ force = false, background = false, projectId }: { force?: boolean; background?: boolean; projectId?: string } = {}) => {
    // The build-complete callback passes the id explicitly because it was
    // created on the naming screen, before any project existed (see
    // useBuildSession.onBuildComplete). Everyone else uses the current project.
    const targetProjectId = projectId ?? currentProjectId
    if (!targetProjectId) return
    if (generatingArchitecture) {
      // A generation is already running — very likely the background one
      // started when the build finished. Show it rather than swallowing the
      // click, so the user lands on the progress instead of nothing.
      if (!background) setActiveTab('architecture')
      return
    }

    // Already loaded: just show it. Refresh passes force to get past this.
    if (architectureContent && !force) {
      if (!background) setActiveTab('architecture')
      return
    }

    setGeneratingArchitecture(true)
    setArchLoadingPhase('Analyzing project...')
    // A background run must not yank the user onto the Documentation tab.
    if (!background) setActiveTab('architecture')

    try {
      const response = await api.architecture.generateStream(API_URL, targetProjectId, projectStreamSignal().signal, force)
      let fullContent = ''

      // Map heading keywords to friendly loading messages. First match wins,
      // so the diagram entry stays ahead of the generic "component" one (it
      // would otherwise claim "## Component Diagram"). "architecture" still
      // matches in case Kiro uses the section's old name.
      const phaseMap: [RegExp, string][] = [
        [/^##?\s.*overview/i, 'Building Overview...'],
        [/^##?\s.*(?:component|architecture).*diagram/i, 'Building Component Diagram...'],
        [/^##?\s.*component/i, 'Mapping Components...'],
        [/^##?\s.*data\s*flow/i, 'Tracing Data Flow...'],
        [/^##?\s.*tech/i, 'Cataloging Technology Stack...'],
        [/^##?\s.*api/i, 'Documenting API Endpoints...'],
      ]

      await readSseStream<StreamEvent>(response, data => {
        if (data.text) {
          fullContent += data.text
          // Detect section headings to update loading phase
          const lines = data.text.split('\n')
          for (const l of lines) {
            const trimmed = l.trim()
            for (const [pattern, msg] of phaseMap) {
              if (pattern.test(trimmed)) {
                setArchLoadingPhase(msg)
                break
              }
            }
          }
        }
        if (data.error) {
          setArchitectureContent(`Error: ${data.error}`)
          if (!background) setActiveTab('architecture')
        }
      }, {
        // This stream historically kept a final line without a trailing
        // newline, folding its text into the document.
        onTrailingEvent: data => {
          if (data.text) {
            fullContent += data.text
          }
        },
      })
      
      // Set the final content only after streaming is complete
      if (fullContent.trim()) {
        setArchitectureContent(fixMermaidFences(fullContent))
      }
      
      // Fallback: if streaming produced no content, try fetching the saved file
      if (!fullContent.trim()) {
        try {
          const archRes = await api.architecture.get(API_URL, targetProjectId)
          if (archRes.ok) {
            const archData = archRes.data
            if (archData.content) {
              setArchitectureContent(fixMermaidFences(archData.content))
              if (!background) setActiveTab('architecture')
            }
          }
        } catch { /* ignore */ }
      }
    } catch (e) {
      // A background run is unattended and its abort is routine (leaving the
      // project cancels the stream), so it must not plant an error where the
      // user would later read it as the document.
      if (background) return
      if (isAbort(e)) return
      setArchitectureContent('Error generating documentation')
      setActiveTab('architecture')
    } finally {
      setGeneratingArchitecture(false)
    }
  }

  // A running export shows a live status row under the chat log. It is state,
  // not a log entry, so it is never persisted with the conversation and
  // disappears when the work ends.
  const [backgroundTask, setBackgroundTask] = useState<{ label: string } | null>(null)

  /** Download a server-built file, reporting progress and failure in the log. */
  const runExport = async (path: string, filename: string, label: string) => {
    if (!currentProjectId) return
    setActionsOpen(false)
    setBackgroundTask({ label })
    try {
      await downloadFromApi(API_URL, `/projects/${currentProjectId}${path}`, filename)
      setEditLogs(prev => [...prev, {type: 'complete', content: `Prepared ${filename} for download`}])
    } catch (e) {
      setEditLogs(prev => [...prev, {type: 'error', content: `${label} failed: ${e instanceof Error ? e.message : String(e)}`}])
    } finally {
      setBackgroundTask(null)
    }
  }

  const exportProject = () => runExport('/export-zip', `${currentProjectId}.zip`, 'Export source code as ZIP')

  const generateHandoff = async () => {
    if (!currentProjectId) return
    if (!(await ensureKiroAuth())) return
    setActionsOpen(false)
    const run = ++handoffRunRef.current
    setHandoffTask({ status: 'running', detail: 'This takes a few minutes. You can keep chatting.' })
    let result: { status: 'done' | 'error'; detail: string } | null = null
    try {
      const response = await api.chat.generateHandoffStream(API_URL, currentProjectId, projectStreamSignal().signal)
      await readSseStream<StreamEvent>(response, data => {
        if (data.status === 'complete') {
          result = { status: 'done', detail: `Created ${data.files?.length ? data.files.join(', ') : 'HANDOFF.md'}` }
        }
        if (data.error) result = { status: 'error', detail: data.error }
      })
      result ??= { status: 'error', detail: 'Generation stopped before it finished. No handoff files were reported.' }
    } catch (error) {
      if (isAbort(error)) return
      result = { status: 'error', detail: error instanceof Error ? error.message : String(error) }
    } finally {
      if (handoffRunRef.current === run) setHandoffTask(result)
    }
    // Minutes later the user may be in another window.
    if (handoffRunRef.current === run && window.noCodeFrontendBuilder?.showNotification) {
      window.noCodeFrontendBuilder.showNotification(
        result.status === 'done' ? 'Handoff bundle ready' : 'Handoff bundle failed', result.detail)
    }
  }

  // A finished handoff notice clears itself; a failure stays until dismissed.
  useEffect(() => {
    if (handoffTask?.status !== 'done') return
    const timer = setTimeout(() => setHandoffTask(task => (task === handoffTask ? null : task)), 10_000)
    return () => clearTimeout(timer)
  }, [handoffTask])

  const doCapture = async () => {
    if (!currentProjectId || !previewUrl || !window.noCodeFrontendBuilder?.captureScreenshot || !iframeRef.current) {
      setEditLogs(prev => [...prev, {type: 'error', content: 'Screenshot capture only available in Electron app'}])
      return
    }
    setCapturingMockups(true)
    try {
      const rect = iframeRef.current.getBoundingClientRect()
      const dataUrl = await window.noCodeFrontendBuilder.captureScreenshot({
        x: rect.x, y: rect.y, width: rect.width, height: rect.height
      })
      if (dataUrl) {
        const { data } = await api.screenshots.save(API_URL, currentProjectId, { image: dataUrl, description: `Screen capture ${screenshotCount + 1}`, source: 'manual' })
        if (data.screenshot) {
          setScreenshotCount(prev => prev + 1)
          attachScreenshot({ filename: data.screenshot.filename, dataUrl })
          setEditLogs(prev => [...prev, {type: 'complete', content: `📷 Screenshot ${screenshotCount + 1} captured and attached to chat`}])
        }
      }
    } catch (error) {
      setEditLogs(prev => [...prev, {type: 'error', content: `Screenshot failed: ${error}`}])
    } finally {
      setCapturingMockups(false)
    }
  }

  const checkResizeOrRun = async (action: () => void) => {
    try {
      if (window.noCodeFrontendBuilder?.getWindowSize) {
        const info = await window.noCodeFrontendBuilder.getWindowSize()
        if (info && (info.width < info.screenWidth || info.height < info.screenHeight)) {
          pendingAfterResize.current = action
          setShowResizeModal(true)
          return
        }
      }
    } catch {
      // Window-size probe failed (e.g. not running in Electron); fall
      // through and run the action without offering to resize.
    }
    action()
  }

  const captureScreenshot = async () => {
    if (!currentProjectId || capturingMockups || !previewUrl) return
    await checkResizeOrRun(() => { doCapture() })
  }

  const handleResizeConfirm = async (resize: boolean) => {
    const action = pendingAfterResize.current
    pendingAfterResize.current = null
    setShowResizeModal(false)
    if (resize && window.noCodeFrontendBuilder?.resizeWindow) {
      await window.noCodeFrontendBuilder.resizeWindow()
      await new Promise(r => setTimeout(r, 200))
    } else {
      await new Promise(r => setTimeout(r, 200))
    }
    action?.()
  }

  const exportMockups = async () => {
    if (!currentProjectId) return
    setActionsOpen(false)
    
    if (screenshotCount === 0) {
      setEditLogs(prev => [...prev, {type: 'error', content: 'No manual screenshots to export. Use 📷 to capture screens first.'}])
      return
    }
    
    try {
      // Download all screenshots as ZIP
      const link = document.createElement('a')
      link.href = `${API_URL}/projects/${currentProjectId}/screenshots-zip`
      link.download = `${currentProjectId}-mockups.zip`
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      setEditLogs(prev => [...prev, {type: 'complete', content: `✓ ${screenshotCount} mockups exported as ZIP`}])
    } catch (error) {
      setEditLogs(prev => [...prev, {type: 'error', content: `Export failed: ${error}`}])
    }
  }



  const deleteVersion = (target: Version) => {
    if (!currentProjectId || target.is_current) return
    const projectId = currentProjectId
    setConfirmDialog({
      open: true,
      title: `Delete v${target.version}?`,
      description: 'This version and its files will be removed from history. This cannot be undone.',
      variant: 'danger',
      isDeleteConfirm: true,
      onConfirm: async () => {
        setConfirmDialog(prev => ({ ...prev, open: false }))
        try {
          const response = await api.versions.delete(API_URL, projectId, target.timestamp)
          if (response.ok) {
            setVersions(prev => prev.filter(v => v.timestamp !== target.timestamp))
          } else {
            const err = await readJsonOrEmpty<ErrorBody>(response)
            setEditLogs(prev => [...prev, { type: 'error', content: errorMessage(err, `Could not delete v${target.version}`) }])
          }
        } catch {
          setEditLogs(prev => [...prev, { type: 'error', content: `Could not delete v${target.version} — is the app's backend still running?` }])
        }
      }
    })
  }

  const loadDiff = async (timestamp: string) => {
    if (!currentProjectId || diffLoading) return
    if (!diffData) diffOpenerRef.current = document.activeElement as HTMLElement | null
    setDiffLoading(true)
    try {
      const { data } = await api.versions.diff(API_URL, currentProjectId, timestamp)
      if (data.diffs) {
        setDiffData(data)
      } else {
        setEditLogs(prev => [...prev, { type: 'error', content: errorMessage(data, 'Could not load the comparison for that version') }])
      }
    } catch {
      setEditLogs(prev => [...prev, { type: 'error', content: 'Could not load the comparison for that version' }])
    } finally {
      setDiffLoading(false)
    }
  }

  type NavRoute = { path: string; component: string | null; label: string; redirect?: boolean; sample?: string | null }
  /** Discover the app's routes. Resolves to the screen routes (redirects
   *  dropped) so callers can act on the fresh list without waiting for a
   *  re-render; `null` means discovery failed and `navRoutesState` is 'error'. */
  const fetchNavRoutes = async (): Promise<NavRoute[] | null> => {
    if (!currentProjectId) return null
    setNavRoutesState('loading')
    try {
      const { ok, data } = await api.navigation.routes(API_URL, currentProjectId)
      // requestJson reports a non-2xx through `ok` rather than throwing, so a
      // backend 500 must be treated as a failed scan, not an app with no pages.
      if (!ok) throw new Error('route discovery failed')
      // Redirect routes (<Navigate>/<Redirect>) have no screen of their own.
      // Every consumer of navRoutes either captures or presents a screen, so
      // they are dropped here rather than at each use.
      const screens = ((data.routes || []) as NavRoute[]).filter(r => !r.redirect)
      setNavRoutes(screens)
      setNavRoutesState('ready')
      return screens
    } catch {
      setNavRoutes([])
      setNavRoutesState('error')
      return null
    }
  }

  // Screen flow map: routes + link edges + thumbnails from the last capture-all.
  const fetchNavigationMap = async () => {
    if (!currentProjectId) return
    setNavMapLoading(true)
    try {
      const response = await api.navigation.map(API_URL, currentProjectId)
      const data = response.data
      if (response.ok) {
        setNavMap({ routes: data.routes || [], edges: data.edges || [], unresolved: data.unresolved || 0, thumbnails: data.thumbnails || {} })
        setNavRoutes(data.routes || [])
      }
    } catch {
      setNavMap(null)
    } finally {
      setNavMapLoading(false)
    }
  }

  const navigatePreview = (path: string) => {
    if (iframeRef.current && previewUrl) {
      const base = new URL(previewUrl)
      base.pathname = path
      iframeRef.current.src = base.toString()
    }
  }

  const fetchComponents = async () => {
    if (!currentProjectId) return
    setComponentsState('loading')
    try {
      const r = await api.components.listIfOk(API_URL, currentProjectId)
      if (!r.ok) {
        // A non-2xx (notably a 404 before the project is registered) used to
        // fall through to an empty list, which the panel then reported as
        // "No components found" — indistinguishable from a real empty result.
        setComponents([])
        setComponentsError(r.statusText || `HTTP ${r.status}`)
        setComponentsState('error')
        return
      }
      setComponents(r.data.components || [])
      setComponentsError(null)
      setComponentsState('loaded')
    } catch (e) {
      setComponents([])
      setComponentsError(String(e))
      setComponentsState('error')
    }
  }

  // Components > Explain: a read-only question, so it goes through Ask mode
  // and Kiro cannot edit files while answering. Replaces whatever is in the
  // composer — it is a fresh question, not an addition to a draft edit.
  const explainComponent = (name: string, file: string) => {
    setComposerMode('ask')
    setEditInput(`Explain the ${name} component (${file}): what it renders, the props it takes, where it is used, and how it gets its data.`)
    setToolsMenu('closed')
    setSidebarTab('chat')
    focusComposer()
  }

  const formatSnapshotTime = (timestamp: string) => {
    // Format: 20240115_143022 -> Jan 15, 2:30 PM
    try {
      const year = timestamp.slice(0, 4)
      const month = timestamp.slice(4, 6)
      const day = timestamp.slice(6, 8)
      const hour = timestamp.slice(9, 11)
      const minute = timestamp.slice(11, 13)
      const date = new Date(`${year}-${month}-${day}T${hour}:${minute}:00`)
      return date.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
    } catch {
      return timestamp
    }
  }

  const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    const reader = new FileReader()
    reader.onload = (event) => setSpecContent(event.target?.result as string)
    reader.readAsText(file)
  }

  const handleFileDrop = (e: React.DragEvent) => {
    e.preventDefault()
    setIsDragOver(false)
    const file = e.dataTransfer.files?.[0]
    if (!file) return
    if (!file.name.endsWith('.txt') && !file.name.endsWith('.md')) return
    const reader = new FileReader()
    reader.onload = (event) => setSpecContent(event.target?.result as string)
    reader.readAsText(file)
  }

  const sendChatMessage = async () => {
    if (!chatInput.trim() || chatLoading) return

    if (!(await ensureKiroAuth())) return

    const userMsg = chatInput.trim()
    setChatInput('')
    setMessages(prev => [...prev, { role: 'user', content: userMsg }])
    setChatLoading(true)
    setStreamingContent('')

    try {
      const response = await api.build.backwardsStream(API_URL, { input: userMsg, conversation: messages, settings: { ...buildSettings, model: selectedModel, design_system: selectedDesignSystemId } })

      let fullContent = ''
      let sawDone = false

      await readSseStream<StreamEvent>(response, data => {
        if (data.error) {
          sawDone = true
          setMessages(prev => [...prev, { role: 'assistant', content: `❌ ${data.error}${data.hint ? `\n\n💡 ${data.hint}` : ''}` }])
          setStreamingContent('')
        }
        if (data.text) { fullContent += data.text; setStreamingContent(fullContent) }
        if (data.done) { sawDone = true; setMessages(prev => [...prev, { role: 'assistant', content: fullContent }]); setStreamingContent('') }
      })
      // Stream ended without done: keep the partial answer instead of a
      // pulsing bubble that never resolves.
      if (!sawDone && fullContent) {
        setMessages(prev => [...prev, { role: 'assistant', content: fullContent }])
        setStreamingContent('')
      }
    } catch {
      setMessages(prev => [...prev, { role: 'assistant', content: 'Something went wrong.' }])
      setStreamingContent('')
    } finally {
      setChatLoading(false)
    }
  }

  const frame = previewFrames.find(option => option.frame === deviceFrame)
  
  const phases = [
    { id: 'setup', label: 'Setup' },
    { id: 'starting', label: 'Starting' },
    { id: 'building', label: 'Building' },
    { id: 'ready', label: 'Ready' },
  ]

  // The ⋯ Actions menu sits in the chat panel header, and in the preview
  // toolbar while the chat is hidden, so its actions stay reachable.
  const actionsMenu = (
                <div className="relative" ref={actionsMenuRef}>
                  <button
                    onClick={() => setActionsOpen(!actionsOpen)}
                    title="Actions"
                    aria-label="Actions"
                    aria-haspopup="menu"
                    aria-expanded={actionsOpen}
                    className={`p-2 rounded-lg transition-all duration-200 ${actionsOpen ? 'bg-violet-500/15 text-violet-400' : 'hover:bg-surface-3 text-fg-50 hover:text-fg-70'}`}
                  >
                    <MoreHorizontal className="w-5 h-5" />
                  </button>
                  {actionsOpen && (
                    <div className="absolute right-0 top-full mt-2 w-64 bg-elevated border border-violet-500/15 rounded-xl shadow-2xl shadow-black/20 z-10 py-1.5 backdrop-blur-xl"
                      // Choosing an action shows a hidden chat: exports and the rest report
                      // progress and results in the chat log. The handoff bundle reports in
                      // a notification instead, so it leaves the chat as it was. Bubble
                      // phase on purpose: showing the chat moves this menu into the chat
                      // header, and a capture-phase update would re-render before the
                      // item's own onClick ran, so the action would be lost.
                      onClick={e => {
                        const item = (e.target as HTMLElement).closest('button')
                        if (item && !item.hasAttribute('data-keeps-chat-hidden')) setChatCollapsed(false)
                      }}
                    >
                      <button
                        onClick={generateSpec}
                        disabled={generatingSpec}
                        className="w-full px-4 py-2.5 text-left text-sm text-fg-80 hover:bg-surface-2 flex items-center gap-3 disabled:opacity-50 transition-colors"
                      >
                        <FileCode className="w-4 h-4 text-violet-400" />
                        Translate to Spec
                      </button>
                      {/* "Build History" used to live here — it is now the
                          Versions button in the tab row above, which is in
                          this same always-visible header. */}
                      <div className="my-1 mx-3 border-t border-line-1" />
                      <button
                        onClick={exportProject}
                        disabled={!!backgroundTask}
                        className="w-full px-4 py-2.5 text-left text-sm text-fg-80 hover:bg-surface-2 disabled:opacity-40 flex items-center gap-3 transition-colors"
                      >
                        <Download className="w-4 h-4 text-emerald-400" />
                        Export source code as ZIP
                      </button>
                      <Tooltip>
                      <TooltipTrigger asChild>
                      <button
                        onClick={generateHandoff}
                        disabled={handoffTask?.status === 'running'}
                        data-keeps-chat-hidden
                        className="w-full px-4 py-2.5 text-left text-sm text-fg-80 hover:bg-surface-2 disabled:opacity-40 flex items-center gap-3 transition-colors"
                      >
                        <FileCode className="w-4 h-4 text-fuchsia-400" />
                        Generate handoff bundle
                      </button>
                      </TooltipTrigger>
                      <TooltipContent side="left" className="bg-elevated border-line-2 text-fg text-xs max-w-[260px]">
                        Writes HANDOFF.md (architecture and setup), a Kiro steering file and the chat transcript into the project, so a developer can pick it up in Kiro IDE. Takes a few minutes. You can keep chatting while it runs.
                      </TooltipContent>
                      </Tooltip>
                      <button
                        onClick={async () => {
                          setActionsOpen(false)
                          if (!currentProjectId) return
                          try {
                            const { data } = await api.projects.transcript(API_URL, currentProjectId)
                            if (data.markdown) {
                              // A file rather than the clipboard: the desktop app's permission
                              // policy denies clipboard writes, and a transcript can run long.
                              const filename = `${currentProjectId}-transcript.md`
                              saveBlobAsFile(new Blob([data.markdown], { type: 'text/markdown' }), filename)
                              setEditLogs(prev => [...prev, {type: 'complete', content: `📋 Transcript saved as ${filename}`}])
                            } else {
                              setEditLogs(prev => [...prev, {type: 'error', content: data.error || 'No transcript available'}])
                            }
                          } catch (error) {
                            setEditLogs(prev => [...prev, {type: 'error', content: `Download transcript failed: ${error}`}])
                          }
                        }}
                        className="w-full px-4 py-2.5 text-left text-sm text-fg-80 hover:bg-surface-2 flex items-center gap-3 transition-colors"
                      >
                        <FileDown className="w-4 h-4 text-emerald-400" />
                        Download transcript
                      </button>
                      <button
                        onClick={() => { setActionsOpen(false); captureAllPages() }}
                        disabled={!!captureProgress}
                        className="w-full px-4 py-2.5 text-left text-sm text-fg-80 hover:bg-surface-2 disabled:opacity-40 flex items-center gap-3 transition-colors"
                        title="Visit every page in a hidden window, save a screenshot of each, and report runtime errors per page"
                      >
                        <Camera className="w-4 h-4 text-amber-400" />
                        {captureProgress ? `Capturing ${captureProgress.index + 1}/${captureProgress.total}…` : 'Capture all pages'}
                      </button>
                      <button
                        onClick={() => { setActionsOpen(false); setDeckDialogOpen(true) }}
                        className="w-full px-4 py-2.5 text-left text-sm text-fg-80 hover:bg-surface-2 flex items-center gap-3 transition-colors"
                        title="Build a PowerPoint or PDF deck with one slide per page"
                      >
                        <Presentation className="w-4 h-4 text-violet-400" />
                        Export deck…
                      </button>
                      <button
                        onClick={exportMockups}
                        className="w-full px-4 py-2.5 text-left text-sm text-fg-80 hover:bg-surface-2 flex items-center gap-3 transition-colors"
                      >
                        <Camera className="w-4 h-4 text-cyan-400" />
                        Export Screenshots {screenshotCount > 0 && `(${screenshotCount})`}
                      </button>
                      {editLogs.length > 0 && (
                        <>
                        <div className="my-1 mx-3 border-t border-line-1" />
                        <button
                          onClick={async () => {
                            if (confirm('Clear chat history for this project?')) {
                              setClearingChat(true)
                              try {
                                setEditLogs([])
                                setHasConversation(false)
                                setAttachedScreenshot(null)
                                setAttachedElements([])
                                if (currentProjectId) {
                                  saveChatHistory(currentProjectId, [], false)
                                }
                              } finally {
                                setClearingChat(false)
                                setActionsOpen(false)
                              }
                            }
                          }}
                          disabled={clearingChat}
                          className="w-full px-4 py-2.5 text-left text-sm text-red-400 hover:bg-red-500/10 flex items-center gap-3 disabled:opacity-50 transition-colors"
                        >
                          {clearingChat ? <Loader2 className="w-4 h-4 animate-spin" /> : <Trash2 className="w-4 h-4" />}
                          {clearingChat ? 'Clearing...' : 'Clear Chat History'}
                        </button>
                        </>
                      )}
                    </div>
                  )}
                </div>
  )

  // Building View
  if (appView === 'building') {
    const failure = buildPhase === 'error' ? buildFailurePresentation(buildLogs) : null
    return (
      <TooltipProvider>
      <DisclaimerModal />
      <ConfirmDialog
        open={confirmDialog.open}
        onOpenChange={(open) => setConfirmDialog(prev => ({ ...prev, open }))}
        onConfirm={confirmDialog.onConfirm}
        title={confirmDialog.title}
        description={confirmDialog.description}
        confirmText={confirmDialog.confirmText || "Delete"}
        variant={confirmDialog.variant || "danger"}
        loading={confirmDialog.isDeleteConfirm && deletingProjects.size > 0}
        secondaryText={confirmDialog.secondaryText}
        onSecondary={confirmDialog.onSecondary}
      />
      {/* Project settings (header gear) */}
      {projectSettings && (
        <SettingsPanel
          open={showProjectSettings}
          onOpenChange={setShowProjectSettings}
          scope="project"
          projectName={projectName}
          value={projectSettings}
          options={settingsOptions}
          models={availableModels}
          agents={availableAgents}
          onSave={handleSaveProjectSettings}
        />
      )}
      {/* Deck export */}
      {deckDialogOpen && currentProjectId && previewUrl && (
        <DeckExportDialog
          apiUrl={API_URL}
          projectId={currentProjectId}
          projectName={projectName || currentProjectId}
          description={(versions.find(v => v.kind === 'build')?.summary || '').split(/(?<=[.!?])\s/)[0]?.slice(0, 160) || ''}
          version={currentVersion}
          accent={
            designSystems.find(d => d.id === (projectSettings?.design_system || ''))?.brand_colors?.primary
            || projectSettings?.brand_colors?.primary
            || '#8b5cf6'
          }
          themeMode={projectSettings?.theme_mode || 'system'}
          previewScheme={themeOverride ?? previewScheme}
          navRoutes={navRoutes}
          navRoutesState={navRoutesState}
          refreshRoutes={fetchNavRoutes}
          previewUrl={previewUrl}
          versions={versions.map(v => ({ version: v.version, message: v.message, files_modified: v.files_modified }))}
          renderFlowPng={async (deckTheme) => {
            const r = await api.navigation.mapIfOk(API_URL, currentProjectId)
            if (!r.ok) return null
            const d = r.data
            return renderFlowMapPng(API_URL, currentProjectId, { routes: d.routes || [], edges: d.edges || [], unresolved: d.unresolved || 0, thumbnails: d.thumbnails || {} }, 'Screen flow', deckTheme)
          }}
          onCaptured={persistCaptureResults}
          onLog={(type, content) => setEditLogs(prev => [...prev, {type, content}])}
          onClose={() => setDeckDialogOpen(false)}
        />
      )}
      {/* Screenshot annotation */}
      {annotating && attachedScreenshot && currentProjectId && (
        <ScreenshotAnnotator
          src={attachedScreenshot.dataUrl}
          onCancel={() => setAnnotating(false)}
          onDone={async (dataUrl) => {
            try {
              const { data } = await api.screenshots.save(API_URL, currentProjectId, {
                image: dataUrl,
                description: 'Annotated screenshot',
                source: 'manual',
                annotates: attachedScreenshot.filename,
              })
              if (data.screenshot) {
                // The clean original stays in the gallery; the chat now references the annotated copy
                setAttachedScreenshot({ filename: data.screenshot.filename, dataUrl })
                setScreenshotCount(prev => prev + 1)
                setEditLogs(prev => [...prev, {type: 'complete', content: '✏️ Annotated screenshot attached to chat'}])
              } else {
                setEditLogs(prev => [...prev, {type: 'error', content: data.error || 'Failed to save annotated screenshot'}])
              }
            } catch (error) {
              setEditLogs(prev => [...prev, {type: 'error', content: `Failed to save annotation: ${error}`}])
            } finally {
              setAnnotating(false)
            }
          }}
        />
      )}
      {/* Diff View Modal. Rendered only while diffData is set so closing discards
          the fetched comparison exactly as before; every dismissal path (X,
          backdrop, Escape, opening a file) funnels through setDiffData(null). */}
      {diffData && (
        <Dialog open onOpenChange={open => { if (!open) setDiffData(null) }}>
          <DialogContent
            showCloseButton={false}
            overlayClassName="bg-scrim"
            className="bg-elevated text-fg rounded-xl border-line-2 w-[calc(100%-4rem)] max-w-4xl sm:max-w-4xl max-h-[80vh] flex flex-col gap-0 p-0 shadow-none"
            onCloseAutoFocus={e => {
              const opener = diffOpenerRef.current
              diffOpenerRef.current = null
              if (opener?.isConnected) { e.preventDefault(); opener.focus() }
            }}
          >
            <DialogHeader className="flex-row items-center justify-between gap-2 text-left p-4 border-b border-line-2">
              <div>
                <DialogTitle className="text-fg text-base font-medium leading-normal">Changes from v{diffData.version} to current{currentVersion !== null ? ` (v${currentVersion})` : ''}</DialogTitle>
                <DialogDescription className="text-fg-40 text-xs mt-0.5">{diffData.file_count} file{diffData.file_count !== 1 ? 's' : ''} changed · {formatSnapshotTime(diffData.timestamp)}</DialogDescription>
              </div>
              <div className="flex items-center gap-2">
                {versions.length > 0 && (
                  <select
                    value={diffData.timestamp}
                    onChange={e => loadDiff(e.target.value)}
                    className="bg-surface-3 text-fg text-xs rounded-lg px-2 py-1.5 border border-line-2 max-w-[260px]"
                  >
                    {versions.filter(v => !v.is_current).map(v => (
                      <option key={v.timestamp} value={v.timestamp}>v{v.version} — {v.message}</option>
                    ))}
                  </select>
                )}
                <button onClick={() => setDiffData(null)} className="p-1.5 hover:bg-surface-3 rounded-lg text-fg-40 hover:text-fg" aria-label="Close">
                  <X className="w-4 h-4" />
                </button>
              </div>
            </DialogHeader>
            <div className="flex-1 overflow-auto p-4 space-y-4">
              {diffData.diffs.length === 0 ? (
                <div className="text-center text-fg-40 py-8">No changes detected</div>
              ) : (
                diffData.diffs.map((d, i) => (
                  <div key={i} className="bg-surface-3 rounded-lg overflow-hidden">
                    <div className="flex items-center gap-2 px-3 py-2 bg-surface-2 border-b border-line-1">
                      <span className={`text-[10px] font-bold uppercase px-1.5 py-0.5 rounded ${
                        d.status === 'added' ? 'bg-green-500/20 text-green-400' :
                        d.status === 'deleted' ? 'bg-red-500/20 text-red-400' :
                        'bg-amber-500/20 text-amber-400'
                      }`}>{d.status}</span>
                      <button
                        onClick={() => { if (d.status !== 'deleted') { setDiffData(null); openCode(d.file) } }}
                        disabled={d.status === 'deleted'}
                        className="text-xs text-fg-70 font-mono hover:text-violet-300 disabled:hover:text-fg-70 disabled:cursor-default text-left"
                        title={d.status === 'deleted' ? 'File no longer exists' : 'Open in code view'}
                      >{d.file}</button>
                      {d.collapsed && <span className="text-[10px] text-fg-40 ml-auto">generated file — changes not shown</span>}
                    </div>
                    {!d.collapsed && (
                      <pre className="p-3 text-xs font-mono overflow-x-auto leading-5">
                        {d.diff.split('\n').map((line, j) => (
                          <div key={j} className={
                            line.startsWith('+') && !line.startsWith('+++') ? 'text-green-400 bg-green-500/10' :
                            line.startsWith('-') && !line.startsWith('---') ? 'text-red-400 bg-red-500/10' :
                            line.startsWith('@@') ? 'text-blue-400' :
                            'text-fg-50'
                          }>{line}</div>
                        ))}
                      </pre>
                    )}
                  </div>
                ))
              )}
            </div>
          </DialogContent>
        </Dialog>
      )}
      <div className="h-screen bg-background text-fg flex flex-col">
        <AppHeader
          appView={appView}
          buildPhase={buildPhase}
          projectName={projectName}
          isMac={isMac}
          goHome={goHome}
          goingHome={goingHome}
          deviceFrame={deviceFrame}
          setDeviceFrame={setDeviceFrame}
          refreshPreview={refreshPreview}
          openInBrowser={openInBrowser}
          themeOverride={themeOverride}
          onToggleTheme={toggleThemeOverride}
          themeToggleAvailable={themeToggleAvailable}
          onOpenSettings={() => setShowProjectSettings(true)}
          builderTheme={appSettings.builder_theme}
          onBuilderThemeChange={setBuilderTheme}
          currentVersion={currentVersion}
          chatCollapsed={chatCollapsed}
          onToggleChat={() => setChatCollapsed(collapsed => !collapsed)}
          iconSrc={appIcon}
        />

        <div className="flex-1 flex flex-col min-h-0">
        {/* Naming Phase */}
        {buildPhase === 'naming' && (
          <div className="flex-1 flex items-center justify-center">
            <div className="w-full max-w-md space-y-6 p-8">
              <div className="text-center space-y-2">
                <div 
                  className="w-16 h-16 rounded-2xl flex items-center justify-center mx-auto mb-4"
                  style={{ background: `linear-gradient(135deg, ${brandColors.primary}, ${brandColors.secondary})` }}
                >
                  <Sparkles className="w-8 h-8 text-fg" />
                </div>
                <h1 className="text-2xl font-semibold text-fg">Name your project</h1>
                <p className="text-fg-50">
                  Choose a name and brand colors
                </p>
              </div>
              <Input
                value={projectName}
                onChange={(e) => setProjectName(e.target.value)}
                placeholder="My Awesome App"
                className="h-12 text-center text-lg bg-surface-1 border-line-2 text-fg placeholder:text-fg-30 focus:border-violet-500 focus:ring-violet-500"
                onKeyDown={(e) => e.key === 'Enter' && startBuild()}
                autoFocus
              />
              {newProjectNameError && (
                <p className="text-sm text-red-400 text-center">{newProjectNameError}</p>
              )}

              {/* Brand Colors */}
              <div className="space-y-3">
                <p className="text-sm text-fg-50 text-center">Brand Colors</p>
                <div className="flex justify-center gap-4">
                  <div className="flex flex-col items-center gap-1">
                    <label className="relative cursor-pointer group">
                      <div 
                        className="w-10 h-10 rounded-lg border-2 border-line-3 group-hover:border-line-3 transition-colors"
                        style={{ backgroundColor: brandColors.primary }}
                      />
                      <input
                        type="color"
                        value={brandColors.primary}
                        onChange={(e) => setBrandColors(prev => ({ ...prev, primary: e.target.value }))}
                        className="absolute inset-0 opacity-0 cursor-pointer"
                      />
                    </label>
                    <span className="text-xs text-fg-40">Primary</span>
                  </div>
                  <div className="flex flex-col items-center gap-1">
                    <label className="relative cursor-pointer group">
                      <div 
                        className="w-10 h-10 rounded-lg border-2 border-line-3 group-hover:border-line-3 transition-colors"
                        style={{ backgroundColor: brandColors.secondary }}
                      />
                      <input
                        type="color"
                        value={brandColors.secondary}
                        onChange={(e) => setBrandColors(prev => ({ ...prev, secondary: e.target.value }))}
                        className="absolute inset-0 opacity-0 cursor-pointer"
                      />
                    </label>
                    <span className="text-xs text-fg-40">Secondary</span>
                  </div>
                  <div className="flex flex-col items-center gap-1">
                    <label className="relative cursor-pointer group">
                      <div 
                        className="w-10 h-10 rounded-lg border-2 border-line-3 group-hover:border-line-3 transition-colors"
                        style={{ backgroundColor: brandColors.accent }}
                      />
                      <input
                        type="color"
                        value={brandColors.accent}
                        onChange={(e) => setBrandColors(prev => ({ ...prev, accent: e.target.value }))}
                        className="absolute inset-0 opacity-0 cursor-pointer"
                      />
                    </label>
                    <span className="text-xs text-fg-40">Accent</span>
                  </div>
                </div>
                {/* Quick presets */}
                <div className="flex justify-center gap-2 pt-2">
                  {[
                    { name: 'Violet', colors: { primary: '#8b5cf6', secondary: '#ec4899', accent: '#06b6d4' } },
                    { name: 'Blue', colors: { primary: '#3b82f6', secondary: '#6366f1', accent: '#14b8a6' } },
                    { name: 'Green', colors: { primary: '#22c55e', secondary: '#10b981', accent: '#f59e0b' } },
                    { name: 'Orange', colors: { primary: '#f97316', secondary: '#ef4444', accent: '#eab308' } },
                    { name: 'Dark', colors: { primary: '#374151', secondary: '#1f2937', accent: '#6b7280' } },
                  ].map(preset => (
                    <button
                      key={preset.name}
                      onClick={() => setBrandColors(preset.colors)}
                      className="px-2 py-1 text-xs text-fg-50 hover:text-fg-80 bg-surface-1 hover:bg-surface-2 rounded transition-colors"
                      title={preset.name}
                    >
                      <div className="flex gap-0.5">
                        <div className="w-3 h-3 rounded-sm" style={{ backgroundColor: preset.colors.primary }} />
                        <div className="w-3 h-3 rounded-sm" style={{ backgroundColor: preset.colors.secondary }} />
                        <div className="w-3 h-3 rounded-sm" style={{ backgroundColor: preset.colors.accent }} />
                      </div>
                    </button>
                  ))}
                </div>
              </div>

              {/* Reference Images */}
              <div className="space-y-3">
                <p className="text-sm text-fg-50 text-center">Reference Images <span className="text-fg-30">(optional)</span></p>
                <input
                  ref={refImageInputRef}
                  type="file"
                  accept="image/png,image/jpeg"
                  className="hidden"
                  onChange={async (e) => {
                    const input = e.target
                    const file = input.files?.[0]
                    // Clear the picker first so choosing the same file again
                    // still fires a change event; the File object stays readable.
                    input.value = ''
                    if (!file) return
                    const dataUrl = await new Promise<string>((resolve, reject) => {
                      const fr = new FileReader()
                      fr.onload = () => resolve(fr.result as string)
                      fr.onerror = () => reject(fr.error)
                      fr.readAsDataURL(file)
                    }).catch(() => null)
                    if (!dataUrl) return
                    setPendingRefDescription('')
                    setPendingRefImage({ image: dataUrl, name: file.name })
                  }}
                />
                {pendingRefImage && (
                  <div className="p-2 bg-surface-2 border border-line-2 rounded-lg space-y-2">
                    {/* A real preview while describing: the user is naming what they see. */}
                    <div className="flex items-center justify-center bg-surface-1 border border-line-2 rounded-md overflow-hidden">
                      <img
                        src={pendingRefImage.image}
                        alt={`Preview of ${pendingRefImage.name}`}
                        className="max-h-48 w-auto max-w-full object-contain"
                      />
                    </div>
                    <div className="flex items-center gap-2">
                      <Input
                        value={pendingRefDescription}
                        onChange={(e) => setPendingRefDescription(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') { e.preventDefault(); addPendingReferenceImage() }
                          else if (e.key === 'Escape') { e.preventDefault(); cancelPendingReferenceImage() }
                        }}
                        placeholder='Describe this image, e.g. "dashboard header mockup"'
                        maxLength={200}
                        aria-label={`Description for ${pendingRefImage.name}`}
                        className="h-9 text-sm bg-surface-1 border-line-2 text-fg placeholder:text-fg-30 focus:border-violet-500 focus:ring-violet-500"
                        autoFocus
                      />
                      <Button
                        size="sm"
                        onClick={addPendingReferenceImage}
                        disabled={!pendingRefDescription.trim()}
                        className="h-9 bg-violet-600 hover:bg-violet-700 text-white disabled:opacity-30"
                      >
                        Add
                      </Button>
                      <button
                        type="button"
                        onClick={cancelPendingReferenceImage}
                        className="text-fg-30 hover:text-red-400 shrink-0"
                        aria-label="Cancel adding reference image"
                      >
                        <X className="w-4 h-4" />
                      </button>
                    </div>
                  </div>
                )}
                {referenceImages.length > 0 && (
                  <div className="grid grid-cols-3 gap-2">
                    {referenceImages.map((ref, i) => (
                      <div key={i} className="relative bg-surface-2 border border-line-2 rounded-lg overflow-hidden text-xs">
                        {ref.image ? (
                          <button
                            type="button"
                            onClick={() => setViewedRefImage({ image: ref.image!, description: ref.description })}
                            className="block w-full aspect-video bg-surface-1 cursor-zoom-in"
                            aria-label={`View reference image: ${ref.description}`}
                          >
                            <img src={ref.image} alt={ref.description} className="w-full h-full object-contain" />
                          </button>
                        ) : (
                          <div className="w-full aspect-video bg-surface-1 flex items-center justify-center">
                            <ImagePlus className="w-4 h-4 text-violet-400" />
                          </div>
                        )}
                        <div className="px-2 py-1.5 text-fg-60 truncate" title={ref.description}>{ref.description}</div>
                        <button
                          onClick={() => removeReferenceImage(i)}
                          className="absolute top-1 right-1 p-0.5 rounded bg-surface-3/90 text-fg-50 hover:text-red-400"
                          aria-label={`Remove reference image: ${ref.description}`}
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
                {viewedRefImage && (
                  <Dialog open onOpenChange={open => { if (!open) setViewedRefImage(null) }}>
                    <DialogContent
                      overlayClassName="bg-scrim backdrop-blur-sm"
                      className="bg-elevated text-fg border-line-2 rounded-2xl w-[calc(100%-4rem)] max-w-4xl sm:max-w-4xl p-4 gap-3 shadow-2xl"
                    >
                      <DialogTitle className="text-sm font-medium text-fg-80 pr-8 truncate">{viewedRefImage.description}</DialogTitle>
                      <DialogDescription className="sr-only">Full-size reference image</DialogDescription>
                      <img src={viewedRefImage.image} alt={viewedRefImage.description} className="max-h-[70vh] w-full object-contain rounded-md bg-surface-1" />
                    </DialogContent>
                  </Dialog>
                )}
                {!pendingRefImage && referenceImages.length < 10 && (
                  <div className="flex justify-center">
                    <button
                      onClick={() => refImageInputRef.current?.click()}
                      className="text-xs text-violet-400 hover:text-violet-300 flex items-center gap-1"
                    >
                      <ImagePlus className="w-3 h-3" />
                      Add reference image
                    </button>
                  </div>
                )}
              </div>

              <Button
                onClick={startBuild}
                disabled={!projectName.trim() || !!newProjectNameError}
                className="w-full h-12 bg-violet-600 hover:bg-violet-700 text-white font-medium disabled:opacity-30"
              >
                Start Building
              </Button>
              
              {/* Debug Mode Toggle */}
              <div className="flex justify-center pt-2">
                <button
                  onClick={() => setDebugMode(!debugMode)}
                  className={`text-xs px-3 py-1 rounded transition-colors ${
                    debugMode 
                      ? 'bg-amber-500/20 text-amber-400' 
                      : 'text-fg-30 hover:text-fg-50'
                  }`}
                >
                  {debugMode ? '🐛 Debug Mode ON' : 'Enable Debug Mode'}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Setup/Starting Phase - no preview yet */}
        {(buildPhase === 'setup' || buildPhase === 'starting') && (
          <div className="flex-1 flex items-center justify-center">
            <div className="w-full max-w-lg space-y-8 p-8">
              <div className="text-center space-y-3">
                <div className="w-20 h-20 rounded-2xl bg-gradient-to-br from-violet-500 to-fuchsia-500 flex items-center justify-center mx-auto mb-6">
                  <Loader2 className="w-10 h-10 text-fg animate-spin" />
                </div>
                <h1 className="text-2xl font-semibold text-fg">Building {projectName}</h1>
                <p className="text-fg-50">
                  {buildPhase === 'setup' && 'Setting up your project...'}
                  {buildPhase === 'starting' && 'Starting preview server...'}
                </p>
              </div>

              {/* Progress Steps */}
              <div className="pt-4">
                <BuildProgressStepper phases={phases} currentPhaseId={buildPhase} />
              </div>

              {/* Debug Logs (collapsible) */}
              {debugMode && debugLogs.length > 0 && (
                <div className="mt-6 bg-surface-3 rounded-lg p-4 max-h-48 overflow-y-auto">
                  <div className="text-xs font-mono text-fg-60 space-y-1">
                    {debugLogs.map((log, i) => (
                      <div key={i} className="text-fg-40">→ {log}</div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}

        {/* Error Phase - show error message with option to go back */}
        {failure && (
          <div className="flex-1 flex items-center justify-center">
            <div className="w-full max-w-lg space-y-6 p-8">
              <div className="text-center space-y-3">
                <div className="w-20 h-20 rounded-2xl bg-gradient-to-br from-red-500 to-orange-500 flex items-center justify-center mx-auto mb-6">
                  <X className="w-10 h-10 text-fg" />
                </div>
                <h1 className="text-2xl font-semibold text-fg">{failure.title}</h1>
                <p className="text-fg-50">{failure.message}</p>
              </div>

              {/* Error Details */}
              {failure.details.length > 0 && (
                <div className="bg-red-500/10 border border-red-500/20 rounded-lg p-4">
                  <div className="text-sm text-red-400 space-y-1">
                    {failure.details.map((log, i) => (
                      <div key={i}>{log}</div>
                    ))}
                  </div>
                </div>
              )}

              <Button 
                onClick={() => {
                  setBuildPhase('naming')
                  setBuildLogs([])
                }}
                className="w-full h-12 bg-violet-600 hover:bg-violet-700 text-white font-medium"
              >
                {failure.backLabel}
              </Button>
            </div>
          </div>
        )}

        {/* Building Phase - show animation while Kiro works */}
        {buildPhase === 'building' && (
          <div className="flex-1 flex items-center justify-center overflow-hidden relative">
            {/* Background glow */}
            <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
              <div className="w-[500px] h-[500px] rounded-full bg-violet-500/5 blur-3xl animate-pulse" />
            </div>

            <div className="w-full max-w-2xl space-y-10 p-8 relative z-10">
              {/* Orbiting animation */}
              <div className="flex justify-center">
                <div className="relative w-40 h-40">
                  {/* Orbiting dots */}
                  {[0, 1, 2].map(i => (
                    <div key={i} className="absolute inset-0 orbit-dot">
                      <div className={`w-3 h-3 rounded-full ${
                        i === 0 ? 'bg-violet-400' : i === 1 ? 'bg-fuchsia-400' : 'bg-cyan-400'
                      } shadow-lg`} style={{ boxShadow: `0 0 12px ${i === 0 ? '#a78bfa' : i === 1 ? '#e879f9' : '#22d3ee'}` }} />
                    </div>
                  ))}
                  {/* Center icon */}
                  <div className="absolute inset-0 flex items-center justify-center">
                    <div className="w-20 h-20 rounded-2xl bg-gradient-to-br from-violet-600 to-fuchsia-600 flex items-center justify-center shadow-2xl shadow-violet-500/30">
                      <Sparkles className="w-10 h-10 text-fg" />
                    </div>
                  </div>
                </div>
              </div>

              {/* Title + rotating status + stats */}
              <div className="text-center space-y-3">
                <h1 className="text-2xl font-semibold text-fg">Building {projectName} ...</h1>
                <p className="text-fg-50 h-6 transition-opacity duration-500">
                  {activeFiles.length > 0
                    ? `Working on: ${activeFiles.slice(-2).join(', ')}`
                    : BUILD_STATUS_MESSAGES[buildStatusIdx]}
                </p>
                <div className="flex items-center justify-center gap-4 text-xs text-fg-30 pt-1">
                  <span>{Math.floor(buildElapsed / 60)}:{(buildElapsed % 60).toString().padStart(2, '0')} elapsed</span>
                  <span className="w-1 h-1 rounded-full bg-surface-5" />
                  <span>{buildLogs.filter(l => l.startsWith('📝')).length} files created</span>
                </div>
              </div>

              {/* Animated code lines mockup */}
              <div className="max-w-sm mx-auto bg-surface-3 rounded-xl border border-line-1 p-4 space-y-2.5">
                {[65, 85, 45, 70, 55, 90, 40].map((w, i) => (
                  <div key={i} className="h-2 rounded-full overflow-hidden" style={{ maxWidth: `${w}%` }}>
                    <div
                      className="h-full rounded-full code-line-anim"
                      style={{
                        background: `linear-gradient(90deg, ${i % 3 === 0 ? '#8b5cf6' : i % 3 === 1 ? '#d946ef' : '#22d3ee'}44, transparent)`,
                        animationDelay: `${i * 0.3}s`,
                        animationIterationCount: 'infinite',
                      }}
                    />
                  </div>
                ))}
              </div>

              {/* File activity tags */}
              {activeFiles.length > 0 && (
                <div className="flex justify-center">
                  <div className="flex flex-wrap justify-center gap-2 max-w-md">
                    {activeFiles.slice(-5).map((file, i) => (
                      <span key={`${file}-${i}`} className="file-tag-enter px-3 py-1.5 bg-violet-500/10 text-violet-300 rounded-lg text-xs flex items-center gap-1.5 border border-violet-500/20 backdrop-blur-sm">
                        <FileCode className="w-3 h-3" />
                        {file}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {/* Progress dots */}
              <BuildProgressStepper phases={phases} currentPhaseId={buildPhase} />

              {/* Tip carousel */}
              <div className="max-w-md mx-auto text-center">
                <p className="text-sm text-fg-40 transition-opacity duration-500">{BUILD_TIPS[buildTipIdx]}</p>
              </div>

              {/* Working Details toggle button */}
              {buildLogs.length > 0 && (
                <div className="flex justify-center">
                  <button
                    onClick={() => setShowDetails(!showDetails)}
                    className="flex items-center gap-2 px-4 py-2 bg-surface-2 hover:bg-surface-3 rounded-lg transition-colors border border-line-2"
                  >
                    <ClipboardList className="w-4 h-4 text-fg-50" />
                    <span className="text-sm text-fg-50">Working Details</span>
                    <span className="text-xs bg-violet-500/30 text-violet-300 px-2 py-0.5 rounded-full">{buildLogs.length}</span>
                  </button>
                </div>
              )}
            </div>

            {/* Working Details Overlay Drawer */}
            {showDetails && (
              <div
                className="fixed inset-0 z-40 bg-surface-3"
                onClick={() => setShowDetails(false)}
              />
            )}
            <div
              className={`fixed top-0 right-0 bottom-0 z-50 bg-elevated backdrop-blur-xl border-l border-line-2 flex flex-col overflow-hidden ${showDetails ? 'translate-x-0' : 'translate-x-full pointer-events-none'}`}
              style={{
                width: detailsWidth,
                transition: detailsResizing.current ? 'none' : 'transform 300ms ease-in-out',
              }}
            >
              {/* Resize drag handle */}
              <div
                onMouseDown={handleDetailsResizeStart}
                className="absolute top-0 left-0 bottom-0 w-2 cursor-col-resize group z-10 flex items-center"
              >
                {/* Visible grip indicator */}
                <div className="w-[3px] h-10 rounded-full bg-violet-400/50 group-hover:bg-violet-400 transition-colors ml-[2px]" />
              </div>
              {/* Drawer header */}
              <div className="relative z-20 flex items-center justify-between px-4 py-3 border-b border-line-2">
                <div className="flex items-center gap-2">
                  <ClipboardList className="w-4 h-4 text-violet-400" />
                  <span className="text-sm font-medium text-fg-80">Working Details</span>
                  <span className="text-xs bg-violet-500/30 text-violet-300 px-2 py-0.5 rounded-full">{buildLogs.length}</span>
                </div>
                <button
                  onClick={() => setShowDetails(false)}
                  className="p-1 hover:bg-surface-3 rounded-md transition-colors"
                >
                  <X className="w-4 h-4 text-fg-50" />
                </button>
              </div>

              {/* Timeline log entries */}
              <div className="flex-1 overflow-y-auto overflow-x-auto p-4">
                <div className="relative">
                  {/* Timeline rail */}
                  <div className="absolute left-[7px] top-2 bottom-2 w-px bg-surface-3" />

                  <div className="space-y-3">
                    {buildLogs.map((log, i) => {
                      const isAction = log.startsWith('⚡')
                      const isWarning = log.startsWith('⚠️')
                      const isFile = log.startsWith('📝')
                      const isRead = log.startsWith('📖')
                      const isSuccess = log.startsWith('✓')

                      const dotColor = isAction ? 'bg-cyan-400' :
                        isWarning ? 'bg-amber-400' :
                        isFile ? 'bg-green-400' :
                        isRead ? 'bg-blue-400' :
                        isSuccess ? 'bg-green-400' :
                        'bg-surface-5'

                      const textColor = isAction ? 'text-cyan-300' :
                        isWarning ? 'text-amber-300' :
                        isFile ? 'text-green-300' :
                        isRead ? 'text-blue-300' :
                        isSuccess ? 'text-green-300' :
                        'text-fg-40'

                      return (
                        <div key={i} className="flex items-start gap-3 pl-0">
                          <div className={`w-[15px] h-[15px] rounded-full ${dotColor} mt-0.5 shrink-0 ring-2 ring-elevated/90`} style={{ minWidth: 15 }} />
                          <span className={`text-xs font-mono leading-relaxed ${textColor}`}>{log}</span>
                        </div>
                      )
                    })}
                    <div ref={buildLogsRef} />
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Ready Phase - Preview + Chat */}
        {buildPhase === 'ready' && (
          <div className="flex-1 flex overflow-hidden">
            {/* Preview Area. Tools panels stay inside it (useFitToBounds). */}
            <div data-panel-bounds className="flex-1 flex flex-col min-w-0">
              {/* Tabs */}
              <div className="relative z-20 h-12 bg-elevated backdrop-blur-sm border-b border-line-1 flex items-center justify-between px-4">
                <div className="flex gap-1 p-1 bg-surface-1 rounded-lg">
                  <button 
                    onClick={() => setActiveTab('preview')}
                    className={`px-4 py-1.5 rounded-md text-sm font-medium flex items-center gap-2 transition-all duration-200 ${activeTab === 'preview' ? 'bg-violet-500/15 text-violet-300 shadow-sm' : 'text-fg-50 hover:text-fg-70 hover:bg-surface-1'}`}
                  >
                    <Play className={`w-3.5 h-3.5 ${activeTab === 'preview' ? 'text-violet-400' : ''}`} />
                    Preview
                  </button>
                  <button 
                    onClick={() => generateArchitecture()}
                    disabled={generatingArchitecture}
                    className={`px-4 py-1.5 rounded-md text-sm font-medium flex items-center gap-2 transition-all duration-200 ${activeTab === 'architecture' ? 'bg-cyan-500/15 text-cyan-300 shadow-sm' : 'text-fg-50 hover:text-fg-70 hover:bg-surface-1'} disabled:opacity-50`}
                  >
                    {generatingArchitecture ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Blocks className={`w-3.5 h-3.5 ${activeTab === 'architecture' ? 'text-cyan-400' : ''}`} />}
                    Documentation
                  </button>
                </div>
                <div className="flex items-center gap-2">
                  <div className="relative">
                    <button
                      onClick={() => {
                        const opening = toolsMenu === 'closed'
                        setToolsMenu(opening ? 'menu' : 'closed')
                        // Mutually exclusive with the accessibility panel.
                        if (opening) setA11yPanelOpen(false)
                      }}
                      className={`px-3 py-2 rounded-lg text-sm font-medium transition-colors flex items-center gap-2 ${toolsMenu !== 'closed' ? 'bg-violet-500/20 text-violet-300' : 'bg-surface-3 hover:bg-surface-5 text-fg'}`}
                      title="Pages, components, and data"
                    >
                      <Blocks className="w-4 h-4" />
                      Tools
                      <ChevronDown className="w-3 h-3 opacity-60" />
                    </button>

                    {toolsMenu === 'menu' && (
                      <div className="absolute top-full left-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl p-1.5 shadow-xl min-w-[200px]">
                        {([
                          { id: 'pages' as const, icon: Map, label: 'Pages', hint: 'Screen flow map and page navigation', open: () => fetchNavigationMap() },
                          { id: 'components' as const, icon: Blocks, label: 'Components', hint: 'Ask Kiro to explain a component', open: () => fetchComponents() },
                          { id: 'data' as const, icon: Database, label: 'Data', hint: 'Edit demo data without code', open: () => {} },
                          { id: 'code' as const, icon: FileCode, label: 'Code', hint: 'Browse the project source (read-only)', open: () => {} },
                        ]).map(item => (
                          <button
                            key={item.id}
                            onClick={() => { setToolsMenu(item.id); item.open() }}
                            className="w-full text-left px-2.5 py-2 rounded-lg hover:bg-surface-3 transition-colors flex items-center gap-3"
                          >
                            <item.icon className="w-4 h-4 text-violet-300" />
                            <div>
                              <div className="text-xs text-fg-80 font-medium">{item.label}</div>
                              <div className="text-[10px] text-fg-30">{item.hint}</div>
                            </div>
                          </button>
                        ))}
                      </div>
                    )}

                    {toolsMenu === 'pages' && currentProjectId && (
                      <Suspense fallback={<div className="absolute top-full left-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl p-4 text-xs text-fg-40">Loading…</div>}>
                      <FlowMapPanel
                        apiUrl={API_URL}
                        projectId={currentProjectId}
                        map={navMap}
                        loading={navMapLoading}
                        onNavigate={(path) => { navigatePreview(path); setToolsMenu('closed') }}
                        onCaptureAll={window.noCodeFrontendBuilder?.captureRoutes ? captureAllPages : undefined}
                        capturing={!!captureProgress}
                        onRefresh={fetchNavigationMap}
                        onClose={() => setToolsMenu('closed')}
                      />
                      </Suspense>
                    )}

                    {toolsMenu === 'code' && currentProjectId && (
                      <Suspense fallback={<div className="absolute top-full left-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl p-4 text-xs text-fg-40">Loading…</div>}>
                      <CodeViewPanel
                        apiUrl={API_URL}
                        projectId={currentProjectId}
                        target={codeTarget}
                        onOpenInKiro={openInKiro}
                        kiroIdeAvailable={kiroIdeAvailable}
                        onClose={() => { setToolsMenu('closed'); setCodeTarget(null) }}
                      />
                      </Suspense>
                    )}

                    {toolsMenu === 'components' && (
                      <div className="absolute top-full left-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl p-3 shadow-xl min-w-[240px] max-w-[340px] max-h-[400px] overflow-auto">
                        <div className="flex items-center justify-between mb-2">
                          <div className="text-xs text-fg-40 font-medium">
                            Components{componentsState === 'loaded' || components.length > 0 ? ` (${components.length})` : ''}
                          </div>
                          <div className="flex items-center gap-1">
                            {componentsState !== 'loading' && (
                              <button onClick={() => fetchComponents()} className="text-fg-40 hover:text-fg-70 text-xs px-1" title="Rescan for components">↻</button>
                            )}
                            <button onClick={() => setToolsMenu('closed')} className="text-fg-40 hover:text-fg-70 text-xs px-1">✕</button>
                          </div>
                        </div>
                        {componentsState === 'loading' ? (
                          <div className="text-xs text-fg-40 py-2 flex items-center gap-2">
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            Scanning for components…
                          </div>
                        ) : componentsState === 'error' ? (
                          <div className="text-xs py-2">
                            <div className="text-rose-300/90">Could not list components</div>
                            {componentsError && <div className="text-fg-40 mt-1 break-words">{componentsError}</div>}
                            <button onClick={() => fetchComponents()} className="mt-2 text-violet-300 hover:text-violet-200 underline">Try again</button>
                          </div>
                        ) : components.length === 0 ? (
                          <div className="text-xs text-fg-30 py-2">
                            No components found. Components are discovered from exported
                            names in <span className="text-fg-50">src/</span>.
                          </div>
                        ) : (
                          <div className="space-y-1">
                            {components.map((comp, i) => (
                              <div key={i} className="flex items-center justify-between px-2.5 py-1.5 rounded-lg hover:bg-surface-3 transition-colors group">
                                <div className="min-w-0">
                                  <div className="text-xs text-fg-80 font-medium">{comp.name}</div>
                                  <div className="text-[10px] text-fg-30 font-mono truncate">{comp.file}</div>
                                </div>
                                <button
                                  onClick={() => explainComponent(comp.name, comp.file)}
                                  aria-label={`Explain ${comp.name}`}
                                  title="Ask Kiro to explain this component (read-only)"
                                  className="ml-2 flex-shrink-0 px-2 py-1 text-[10px] font-medium bg-sky-500/20 text-sky-300 rounded hover:bg-sky-500/30 transition-colors"
                                >
                                  Explain
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    {toolsMenu === 'data' && currentProjectId && (
                      <div className="absolute top-full left-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl p-3 shadow-xl">
                        <MockDataPanel
                          key={currentProjectId}
                          apiUrl={API_URL}
                          projectId={currentProjectId}
                          initialFile={dataInitialFile}
                          busy={editLoading}
                          onRequestMigration={(prompt) => {
                            setEditInput(prev => prev ? prev + '\n\n' + prompt : prompt)
                            setToolsMenu('closed')
                            focusComposer()
                          }}
                          onSaved={(v) => {
                            setCurrentVersion(v.version)
                            setEditLogs(prev => [...prev, {type: 'complete', content: `✓ v${v.version} · Saved demo data`}])
                            // Whether or not Versions is open, as for a chat save.
                            fetchHistory()
                          }}
                          onClose={() => { setToolsMenu('closed'); setDataInitialFile(null) }}
                        />
                      </div>
                    )}
                  </div>

                  {runtimeErrors.length > 0 && (
                    <div className="relative">
                      <button
                        onClick={() => setErrorsPanelOpen(!errorsPanelOpen)}
                        className={`px-2.5 py-1.5 rounded-lg text-xs font-bold transition-colors flex items-center gap-1.5 ${errorsPanelOpen ? 'bg-red-500/30 text-red-300' : 'bg-red-500/20 text-red-400 hover:bg-red-500/30'}`}
                        title="Runtime errors in the preview"
                      >
                        <AlertTriangle className="w-3.5 h-3.5" />
                        {runtimeErrors.length}
                      </button>
                      {errorsPanelOpen && (
                        <div className="absolute top-full right-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl p-3 shadow-xl w-[380px] max-h-[420px] overflow-auto">
                          <div className="flex items-center justify-between mb-2">
                            <div className="text-xs text-fg-40 font-medium">Runtime errors ({runtimeErrors.length})</div>
                            <button onClick={() => { setRuntimeErrors([]); setErrorsPanelOpen(false) }} className="text-[10px] text-fg-40 hover:text-fg-70">Clear</button>
                          </div>
                          <div className="space-y-2">
                            {[...runtimeErrors].reverse().map((err, i) => (
                              <div key={`${err.time}-${i}`} className="bg-surface-3 rounded-lg p-2.5">
                                <div className="flex items-start justify-between gap-2">
                                  <div className="min-w-0 flex-1">
                                    <div className="text-xs text-red-300 font-medium break-words">{err.message}</div>
                                    {(err.source || err.stack) && (
                                      <div className="text-[10px] text-fg-30 font-mono mt-1 truncate">
                                        {err.source ? `${err.source}${err.line ? `:${err.line}` : ''}` : err.stack.split('\n').find(l => l.trim()) || ''}
                                      </div>
                                    )}
                                    <div className="text-[10px] text-fg-20 mt-0.5">
                                      {err.route && <span className="text-amber-300/70 font-mono">{err.route} · </span>}
                                      {err.kind === 'unhandledrejection' ? 'Unhandled promise' : 'Uncaught error'} · {new Date(err.time).toLocaleTimeString()}
                                    </div>
                                  </div>
                                  <div className="flex-shrink-0 flex flex-col gap-1 items-stretch">
                                    <button
                                      onClick={() => fixRuntimeError(err)}
                                      className="px-2 py-1 text-[10px] font-medium bg-violet-500/20 text-violet-300 rounded hover:bg-violet-500/30 transition-colors"
                                      title="Add this error to the chat as a fix request"
                                    >
                                      Fix this
                                    </button>
                                    {looksLikeProjectFile(err.source) && (
                                      <button
                                        onClick={() => { setErrorsPanelOpen(false); openCode(err.source, err.line ?? undefined) }}
                                        className="px-2 py-1 text-[10px] font-medium bg-surface-2 text-fg-60 rounded hover:bg-surface-3 transition-colors"
                                        title="Open this location in the code view"
                                      >
                                        Reveal
                                      </button>
                                    )}
                                  </div>
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                  <div className="relative">
                    <button
                      onClick={() => {
                        // The two panels overlap in the same corner, so only
                        // one is open at a time.
                        if (!a11yPanelOpen) {
                          requestA11yScan()
                          setToolsMenu('closed')
                        }
                        setA11yPanelOpen(!a11yPanelOpen)
                      }}
                      className={`px-2.5 py-1.5 rounded-lg text-xs font-bold transition-colors ${
                        a11yScore === null ? 'bg-surface-3 text-fg-40' :
                        a11yScore >= 90 ? 'bg-green-500/20 text-green-400' :
                        a11yScore >= 70 ? 'bg-amber-500/20 text-amber-400' :
                        'bg-red-500/20 text-red-400'
                      }`}
                      title="Accessibility score (click to scan)"
                    >
                      A11y{a11yScore !== null ? `: ${a11yScore}` : ''}
                    </button>
                    {a11yPanelOpen && (
                      <div className="absolute top-full right-0 mt-2 z-50 bg-elevated border border-line-2 rounded-xl p-3 shadow-xl w-[320px] max-h-[400px] overflow-auto">
                        <div className="flex items-center justify-between mb-2">
                          <div className="text-xs text-fg-40 font-medium">Accessibility</div>
                          <button onClick={() => requestA11yScan()} disabled={a11yScanning} className="text-[10px] text-violet-400 hover:text-violet-300 disabled:opacity-50 flex items-center gap-1">
                            {a11yScanning && <Loader2 className="w-3 h-3 animate-spin" />}
                            {a11yScanning ? 'Scanning…' : 'Re-scan'}
                          </button>
                        </div>
                        {a11yPath && <div className="text-[10px] text-fg-30 font-mono mb-2 truncate">{a11yPath}</div>}
                        {a11yError && <div className="text-xs text-red-400 mb-2">Scan failed: {a11yError}</div>}
                        {a11yScore !== null && (
                          <div className={`text-2xl font-bold mb-3 ${a11yScore >= 90 ? 'text-green-400' : a11yScore >= 70 ? 'text-amber-400' : 'text-red-400'}`}>
                            {a11yScore}/100
                          </div>
                        )}
                        {a11yViolations.length > 0 && (
                          <button onClick={fixA11yWithKiro} className="w-full mb-2 text-xs px-2 py-1.5 rounded-lg bg-violet-500/20 text-violet-200 hover:bg-violet-500/30 transition-colors">
                            Fix with Kiro
                          </button>
                        )}
                        {a11yViolations.length === 0 ? (
                          <div className="text-xs text-fg-30 py-2">{a11yScanning ? 'Scanning…' : a11yScore !== null ? 'No violations found' : 'Click Re-scan to check'}</div>
                        ) : (
                          <div className="space-y-2">
                            {a11yViolations.map((v, i) => (
                              <div key={i} className="bg-surface-3 rounded-lg p-2">
                                <div className="flex items-center gap-1.5 mb-1">
                                  <span className={`text-[10px] font-bold uppercase px-1 py-0.5 rounded ${
                                    v.impact === 'critical' ? 'bg-red-500/20 text-red-400' :
                                    v.impact === 'serious' ? 'bg-orange-500/20 text-orange-400' :
                                    v.impact === 'moderate' ? 'bg-amber-500/20 text-amber-400' :
                                    'bg-surface-3 text-fg-40'
                                  }`}>{v.impact}</span>
                                  <span className="text-xs text-fg-70 font-medium">{v.id}</span>
                                  <span className="text-[10px] text-fg-30">({v.nodes})</span>
                                </div>
                                <div className="text-xs text-fg-50">{v.help}</div>
                                {v.targets.length > 0 && (
                                  <div className="text-[10px] text-fg-20 font-mono mt-1 truncate">{v.targets[0]}</div>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                  <div className="w-px h-5 bg-surface-3" />
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        onClick={() => toggleInspector(!inspectorActive)}
                        disabled={!!versionPreview}
                        aria-label={inspectorActive ? 'Exit inspector mode' : 'Inspect elements'}
                        className={`px-3 py-2 rounded-lg text-sm font-medium transition-colors flex items-center gap-2 disabled:opacity-40 ${
                          inspectorActive
                            ? 'bg-violet-500/20 text-violet-300 border border-violet-500/30'
                            : 'bg-surface-3 hover:bg-surface-5 text-fg'
                        }`}
                      >
                        <Crosshair className="w-4 h-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs max-w-[260px]">
                      {versionPreview ? 'Inspection is unavailable in read-only version previews' : inlineEditing ? 'Editing text in the preview — Enter to save, Esc to cancel' : inspectorActive ? 'Exit inspector mode' : 'Inspect elements — click one to comment, edit its text, or jump to its code'}
                    </TooltipContent>
                  </Tooltip>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        onClick={enterPresentation}
                        disabled={!previewUrl}
                        aria-label="Presentation mode"
                        className="px-3 py-2 rounded-lg text-sm font-medium bg-surface-3 hover:bg-surface-5 text-fg transition-colors flex items-center gap-2 disabled:opacity-50"
                      >
                        <Presentation className="w-4 h-4" />
                      </button>
                    </TooltipTrigger>
                    <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs max-w-[260px]">Presentation mode — fullscreen preview, ← → to switch pages, Esc to exit (⌘⇧P)</TooltipContent>
                  </Tooltip>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <button
                        onClick={captureScreenshot}
                        disabled={capturingMockups}
                        aria-label="Capture current screen"
                        className="px-3 py-2 rounded-lg text-sm font-medium bg-surface-3 hover:bg-surface-5 text-fg transition-colors flex items-center gap-2 disabled:opacity-50"
                      >
                        <Camera className="w-4 h-4" />
                        {screenshotCount > 0 && <span className="text-xs bg-violet-500 px-1.5 rounded">{screenshotCount}</span>}
                      </button>
                    </TooltipTrigger>
                    <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs max-w-[260px]">Capture the current screen — annotate it and attach it to the chat</TooltipContent>
                  </Tooltip>
                  {/* Wrapper span carries the tooltip: disabled buttons don't fire hover events */}
                  <span title={kiroIdeAvailable ? 'Continue editing this project in Kiro IDE' : (kiroIde?.message || KIRO_IDE_MISSING)} className="inline-flex">
                    <button
                      onClick={openInKiro}
                      disabled={!kiroIdeAvailable}
                      aria-disabled={!kiroIdeAvailable}
                      className="px-4 py-2 rounded-lg text-sm font-medium bg-violet-600 hover:bg-violet-500 text-white transition-colors flex items-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-violet-600"
                      data-tour="open-in-kiro-ide"
                    >
                      <ExternalLink className="w-4 h-4" />
                      Open in Kiro IDE
                    </button>
                  </span>
                  {chatCollapsed && actionsMenu}
                </div>
              </div>

              {/* Content */}
              <div className="flex-1 bg-surface-3 p-6 flex justify-center-safe overflow-auto">
                {activeTab === 'preview' ? (
                  <div
                    ref={presentStageRef}
                    tabIndex={presenting ? 0 : -1}
                    onMouseMove={presenting ? showPresentControls : undefined}
                    className={presenting
                      ? 'fixed inset-0 z-[100] bg-background flex items-center-safe justify-center-safe overflow-auto p-6 outline-none'
                      : `${frame ? 'shrink-0' : 'w-full'} h-full transition-all duration-300 relative`}
                    style={!presenting && frame ? {
                      width: frame.width + (deviceFrame === 'laptop' ? 80 : 24),
                    } : undefined}
                  >
                    {presenting && (
                      <div className={`pointer-events-none absolute inset-0 z-[101] transition-opacity duration-300 ${presentControlsVisible ? 'opacity-100' : 'opacity-0'}`}>
                        <div className="pointer-events-auto absolute bottom-5 left-5 flex items-center gap-2 bg-scrim backdrop-blur rounded-xl px-3 py-2 border border-line-2">
                          {navRoutes.length > 1 && (
                            <button onClick={() => presentGo(-1)} className="p-1 text-fg-60 hover:text-fg" title="Previous page (←)"><ChevronLeft className="w-4 h-4" /></button>
                          )}
                          <div className="text-xs text-fg-80 font-medium min-w-[80px] text-center">
                            {navRoutes.length > 0 ? (navRoutes[presentRouteIdx]?.label ?? 'Page') : projectName || 'Preview'}
                            {navRoutes.length > 1 && <span className="text-fg-30 ml-1.5">{presentRouteIdx + 1}/{navRoutes.length}</span>}
                          </div>
                          {navRoutes.length > 1 && (
                            <button onClick={() => presentGo(1)} className="p-1 text-fg-60 hover:text-fg" title="Next page (→)"><ChevronRight className="w-4 h-4" /></button>
                          )}
                        </div>
                        <button
                          onClick={exitPresentation}
                          className="pointer-events-auto absolute top-5 right-5 px-3 py-1.5 text-xs text-fg-70 hover:text-fg bg-scrim backdrop-blur rounded-lg border border-line-2"
                          title="Exit presentation (Esc)"
                        >
                          Esc to exit
                        </button>
                      </div>
                    )}
                    {themeUnsupported && !presenting && !versionPreview && (
                      <div className="absolute top-2 left-1/2 -translate-x-1/2 z-20 flex items-center gap-3 px-3 py-1.5 rounded-full bg-neutral-900/90 border border-violet-400/40 text-xs text-violet-100 shadow-lg backdrop-blur">
                        {themeUnsupported === 'dark' ? <Moon className="w-3.5 h-3.5 text-violet-300" /> : <Sun className="w-3.5 h-3.5 text-violet-300" />}
                        <span>This prototype has no {themeUnsupported}-mode styles yet</span>
                        <button onClick={addColorSchemeSupport} className="px-2 py-0.5 rounded-full bg-violet-500/30 hover:bg-violet-500/45 text-white">Add {themeUnsupported} mode</button>
                        <button onClick={() => setThemeUnsupported(null)} className="p-0.5 rounded-full hover:bg-surface-3 text-fg-60" aria-label="Dismiss"><X className="w-3 h-3" /></button>
                      </div>
                    )}
                    {/* Both floating notices sit directly over the preview iframe, so their
                        fill must be opaque: a translucent tint reads fine over a dark app and
                        vanishes over a light one (the previewed version has its own scheme). */}
                    {versionPreview && !presenting && (
                      <div className="absolute top-2 left-1/2 -translate-x-1/2 z-20 flex items-center gap-3 px-3 py-1.5 rounded-full bg-neutral-900/90 border border-amber-500/40 text-xs text-amber-100 shadow-lg backdrop-blur">
                        <Eye className="w-3.5 h-3.5 text-amber-300" />
                        <span>Previewing <span className="font-mono font-semibold">v{versionPreview.version}</span> · read-only</span>
                        <button onClick={() => stopVersionPreview()} className="px-2 py-0.5 rounded-full bg-surface-3 hover:bg-surface-5 text-fg">Back to current</button>
                        <button
                          onClick={() => { const v = versions.find(x => x.timestamp === versionPreview.timestamp); if (v) rewindToVersion(v) }}
                          disabled={!!rewindingTo || editLoading}
                          className="px-2 py-0.5 rounded-full bg-amber-500/30 hover:bg-amber-500/45 text-white disabled:opacity-50"
                        >
                          Rewind to v{versionPreview.version}
                        </button>
                      </div>
                    )}
                    <div className="contents">
                    {previewUrl ? (
                      frame ? (
                        <div className="flex shrink-0 flex-col items-center">
                          {/* Device frame label */}
                          {!presenting && (
                            <div className="text-fg-30 text-xs mb-2 font-medium">
                              {frame.label} — {frame.width}×{frame.height}
                            </div>
                          )}
                          {/* Device bezel */}
                          <div
                            className={`relative bg-elevated flex shrink-0 items-stretch ${
                              deviceFrame === 'laptop'
                                ? 'rounded-t-xl border-t-[16px] border-x-[16px] border-line-2'
                                : 'rounded-[24px] border-[12px] border-line-2'
                            }`}
                            style={{
                              width: frame.width + (deviceFrame === 'laptop' ? 32 : 24),
                              overflow: 'hidden',
                            }}
                          >
                            <iframe
                              ref={iframeRef}
                              onLoad={onPreviewLoad}
                              src={versionPreview?.url ?? previewUrl}
                              className="w-full h-full bg-elevated"
                              style={{
                                width: frame.width,
                                height: frame.height,
                                borderRadius: deviceFrame === 'laptop' ? '0' : '12px',
                              }}
                              title="Preview"
                            />
                          </div>
                          {deviceFrame === 'laptop' && (
                            <div className="w-full flex flex-col items-center">
                              <div className="h-[4px] bg-surface-4 rounded-b-sm" style={{ width: frame.width + 32 }} />
                              <div className="h-[10px] bg-surface-3 rounded-b-lg" style={{ width: frame.width + 80 }} />
                            </div>
                          )}
                        </div>
                      ) : (
                        <iframe ref={iframeRef}
                              onLoad={onPreviewLoad} src={versionPreview?.url ?? previewUrl} className="w-full h-full bg-elevated rounded-xl shadow-2xl" title="Preview" />
                      )
                    ) : previewUnavailable ? (
                      <PreviewUnavailable message={previewUnavailable} retrying={retryingPreview} onRetry={retryPreview} />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-fg-40">
                        <Loader2 className="w-6 h-6 animate-spin" />
                      </div>
                    )}
                    </div>
                    {/* Inspector overlay: rendered on top of the iframe */}
                    {inspectorActive && !versionPreview && (
                      <InspectorOverlay
                        element={inspectorElement}
                        iframeRect={iframeRef.current?.getBoundingClientRect() ?? null}
                        apiUrl={API_URL}
                        projectId={currentProjectId}
                        onComment={(context, comment) => {
                          // The element context becomes an attachment chip; only the
                          // comment goes into the textarea (multi-element commenting
                          // appends). Both are joined when the message is sent.
                          const label = context.split('\n')[0].replace(/^\[Element: /, '').replace(/\]$/, '').split(' · text ')[0].slice(0, 80)
                          setAttachedElements(prev => [...prev, { id: Date.now(), label, context }])
                          if (comment) setEditInput(prev => prev ? prev + '\n' + comment : comment)
                          setInspectorElement(null)
                          focusComposer()
                        }}
                        onEditText={beginInlineTextEdit}
                        onEditPlaceholder={(loc, oldText, newText) => applySourceTextEdit(loc, 'placeholder', oldText, newText)}
                        onEditInData={openTextInData}
                        onRevealInCode={(file, line) => { setInspectorElement(null); openCode(file, line) }}
                        onDismiss={() => setInspectorElement(null)}
                      />
                    )}
                  </div>
                ) : (
                  <div className="w-full max-w-5xl h-full overflow-auto px-4">
                    {architectureContent || generatingArchitecture ? (
                      <div className="architecture-doc bg-gradient-to-b from-elevated to-elevated rounded-2xl shadow-2xl border border-line-1 overflow-hidden">
                        {/* Header gradient bar */}
                        <div className="h-1 bg-gradient-to-r from-violet-500 via-fuchsia-500 to-cyan-500" />
                        {/* Toolbar */}
                        <div className="flex justify-between items-center px-8 pt-4">
                          <div>
                            {architectureContent && !generatingArchitecture && (
                              <button
                                onClick={() => generateArchitecture({ force: true })}
                                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-fg-50 hover:text-fg-80 hover:bg-surface-2 transition-colors"
                                title="Regenerate from the current state of the project"
                              >
                                <RefreshCw className="w-3.5 h-3.5" />
                                Refresh
                              </button>
                            )}
                          </div>
                          {architectureContent && !generatingArchitecture && (
                            <button
                              onClick={async () => {
                                const el = document.getElementById('architecture-print-content')
                                if (!el) return
                                const printStyles = `<style>
@page { margin: 20mm; size: A4; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px; background: #fff; color: #1a1a1a; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; max-width: 800px; margin: 0 auto; }
h1 { font-size: 28px; font-weight: 700; margin-bottom: 8px; color: #111; }
h2 { font-size: 20px; font-weight: 600; margin-top: 32px; margin-bottom: 12px; color: #111; border-bottom: 1px solid #e5e5e5; padding-bottom: 8px; }
h3 { font-size: 16px; font-weight: 500; margin-top: 20px; margin-bottom: 8px; color: #222; }
p { color: #333; line-height: 1.7; margin-bottom: 12px; }
table { width: 100%; border-collapse: collapse; margin: 16px 0; font-size: 13px; }
th { text-align: left; padding: 8px 12px; background: #f5f5f5; border-bottom: 2px solid #ddd; color: #444; font-size: 11px; text-transform: uppercase; font-weight: 600; }
td { padding: 8px 12px; border-bottom: 1px solid #eee; color: #333; }
pre { background: #f8f8f8; padding: 12px; border-radius: 8px; border: 1px solid #e5e5e5; overflow-x: auto; font-size: 13px; color: #1a1a1a; white-space: pre-wrap; }
code { font-family: ui-monospace, monospace; color: #6d28d9; }
ul, ol { color: #333; margin: 12px 0; padding-left: 20px; }
li { margin-bottom: 6px; }
strong { color: #111; font-weight: 600; }
svg { max-width: 100%; height: auto; }
svg text, svg .nodeLabel, svg .edgeLabel, svg .label, svg tspan, svg .messageText, svg .loopText, svg .labelText, svg .actor { fill: #1a1a1a !important; color: #1a1a1a !important; }
svg .node rect, svg .node circle, svg .node polygon, svg .actor { fill: #f0f0f0 !important; stroke: #333 !important; }
svg .edgePath path, svg line, svg .messageLine0, svg .messageLine1 { stroke: #555 !important; }
svg .cluster rect { fill: #fafafa !important; stroke: #ccc !important; }
svg .loopLine { stroke: #999 !important; }
svg .labelBox { fill: #e8e8e8 !important; stroke: #999 !important; }
blockquote { border-left: 4px solid #7c3aed; padding-left: 12px; margin: 16px 0; color: #555; font-style: italic; }
a { color: #6d28d9; }
</style>`
                                const content = el.cloneNode(true) as HTMLElement
                                const fullHtml = `<!DOCTYPE html><html><head><meta charset="utf-8"><title>Documentation - ${currentProjectId || 'Project'}</title>${printStyles}</head><body>${content.innerHTML}</body></html>`
                                
                                // Use Electron's printToPDF for a clean save dialog (no print dialog)
                                const desktopBridge = window.noCodeFrontendBuilder
                                if (desktopBridge?.isElectron) {
                                  const result = await desktopBridge.exportPDF(fullHtml, `${currentProjectId || 'project'}-architecture.pdf`)
                                  if (!result.success && result.error) {
                                    console.error('PDF export failed:', result.error)
                                  }
                                } else {
                                  // Fallback for web dev mode: use iframe print
                                  const blob = new Blob([fullHtml], { type: 'text/html' })
                                  const url = URL.createObjectURL(blob)
                                  const iframe = document.createElement('iframe')
                                  iframe.style.display = 'none'
                                  iframe.src = url
                                  document.body.appendChild(iframe)
                                  iframe.onload = () => {
                                    iframe.contentWindow?.print()
                                    setTimeout(() => {
                                      document.body.removeChild(iframe)
                                      URL.revokeObjectURL(url)
                                    }, 1000)
                                  }
                                }
                              }}
                              className="flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium text-fg-60 hover:text-fg hover:bg-surface-3 transition-colors"
                            >
                              <Download className="w-3.5 h-3.5" />
                              Export PDF
                            </button>
                          )}
                        </div>
                        <div id="architecture-print-content" className="p-8 md:p-12 pt-2">
                          {architectureContent ? (
                          <Suspense fallback={<div className="my-6 bg-elevated border border-line-2 rounded-xl p-4 text-xs text-fg-40">Loading…</div>}>
                            <ArchitectureMarkdown>{architectureContent}</ArchitectureMarkdown>
                          </Suspense>
                          ) : (
                            <div className="flex flex-col items-center justify-center py-20 gap-4">
                              <Loader2 className="w-8 h-8 animate-spin text-violet-400" />
                              <span className="text-sm text-fg-50 font-medium">{archLoadingPhase}</span>
                            </div>
                          )}
                        </div>
                      </div>
                    ) : (
                      <div className="flex items-center justify-center h-full text-fg-40">
                        Click to generate project documentation
                      </div>
                    )}
                  </div>
                )}
              </div>
              {/* The handoff notice sits over the preview's corner, never over the chat
                  composer, and hides during a screenshot (which captures the window
                  over the preview). The zero-height anchor keeps the column's own
                  positioning, which the tools panels measure, unchanged. */}
              {handoffTask && !capturingMockups && (
                <div className="relative h-0">
                  <div
                    role={handoffTask.status === 'error' ? 'alert' : 'status'}
                    aria-live={handoffTask.status === 'error' ? undefined : 'polite'}
                    className="absolute bottom-6 right-6 z-30 flex items-start gap-3 px-4 py-2.5 bg-elevated border border-line-2 rounded-xl text-sm shadow-xl max-w-[360px]"
                  >
                    {handoffTask.status === 'error' ? (
                      <AlertTriangle className="w-4 h-4 mt-0.5 text-red-400 shrink-0" aria-hidden="true" />
                    ) : handoffTask.status === 'done' ? (
                      <CheckCircle className="w-4 h-4 mt-0.5 text-emerald-400 shrink-0" aria-hidden="true" />
                    ) : (
                      <Loader2 className="w-4 h-4 mt-0.5 text-violet-400 animate-spin shrink-0" aria-hidden="true" />
                    )}
                    <div className="min-w-0">
                      <span className="block text-fg-90">
                        {handoffTask.status === 'error' ? 'Handoff bundle failed'
                          : handoffTask.status === 'done' ? 'Handoff bundle ready'
                          : 'Generating handoff bundle…'}
                      </span>
                      <span className="block text-[11px] text-fg-40 break-words">{handoffTask.detail}</span>
                    </div>
                    {handoffTask.status !== 'running' && (
                      <button onClick={() => setHandoffTask(null)} className="text-fg-30 hover:text-fg-70 shrink-0" aria-label="Dismiss handoff notice">
                        <X className="w-4 h-4" />
                      </button>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Chat Sidebar */}
            <div id="chat-panel" className={chatCollapsed ? 'hidden' : 'w-[400px] bg-elevated border-l border-line-2 flex flex-col'}>
              <div className="p-4 border-b border-line-2 flex items-center justify-between">
                <div className="flex gap-1 p-1 bg-surface-1 rounded-lg">
                  <button
                    onClick={() => setSidebarTab('chat')}
                    aria-pressed={sidebarTab === 'chat'}
                    className={`px-3 py-1.5 rounded-md text-sm font-medium flex items-center gap-1.5 transition-all ${sidebarTab === 'chat' ? 'bg-violet-500/15 text-violet-300' : 'text-fg-50 hover:text-fg-70 hover:bg-surface-1'}`}
                  >
                    <MessageSquare className="w-3.5 h-3.5" />
                    Chat
                  </button>
                  <button
                    onClick={() => {
                      setSidebarTab('review')
                      void openReview()
                    }}
                    aria-pressed={sidebarTab === 'review'}
                    className={`px-3 py-1.5 rounded-md text-sm font-medium flex items-center gap-1.5 transition-all ${sidebarTab === 'review' ? 'bg-amber-500/15 text-amber-300' : 'text-fg-50 hover:text-fg-70 hover:bg-surface-1'}`}
                  >
                    <Eye className="w-3.5 h-3.5" />
                    Review
                    {critiqueFindings.length > 0 && (
                      <span className="text-[10px] bg-amber-500/30 text-amber-300 px-1.5 rounded-full">{critiqueFindings.length}</span>
                    )}
                  </button>
                  {/* Version history was only reachable through the overflow
                      menu, labelled "Build History", so nobody looking for
                      "versions" or a way to rewind ever found it. */}
                  <button
                    aria-pressed={sidebarTab === 'versions'}
                    onClick={() => { if (sidebarTab !== 'versions') { setSidebarTab('versions'); fetchHistory() } }}
                    className={`px-3 py-1.5 rounded-md text-sm font-medium flex items-center gap-1.5 transition-all ${sidebarTab === 'versions' ? 'bg-amber-500/15 text-amber-300' : 'text-fg-50 hover:text-fg-70 hover:bg-surface-1'}`}
                    title="Preview, compare, or rewind to an earlier version"
                  >
                    <History className="w-3.5 h-3.5" />
                    Versions
                    {currentVersion !== null && (
                      <span className="text-[10px] bg-surface-3 text-fg-50 px-1.5 rounded-full">v{currentVersion}</span>
                    )}
                  </button>
                </div>
                {!chatCollapsed && actionsMenu}
              </div>
              
              {/* === REVIEW TAB === */}
              {sidebarTab === 'review' && (
                <div className="flex-1 overflow-y-auto p-4">
                  {critiqueLoading ? (
                    <div className="flex flex-col items-center justify-center py-12 gap-3 text-center" role="status">
                      <Loader2 className="w-6 h-6 animate-spin text-amber-400" aria-hidden="true" />
                      <p className="text-sm text-fg-60">Reviewing the design… <span className="font-mono text-fg-50">{formatElapsed(critiqueStartedAt ? critiqueNow - critiqueStartedAt : 0)}</span></p>
                      <p className="text-xs text-fg-40 max-w-[260px]">Kiro reads the whole project, so this usually takes 2–5 minutes.</p>
                      {critiqueActivity && <p className="text-[11px] text-fg-40 font-mono max-w-[280px] truncate" title={critiqueActivity}>{critiqueActivity}</p>}
                      <button onClick={cancelCritique} className="mt-1 px-3 py-1 text-xs rounded-md border border-line-2 text-fg-60 hover:text-fg-80 hover:bg-surface-2" aria-label="Cancel review">Cancel</button>
                    </div>
                  ) : critiqueFindings.length === 0 ? (
                    <div className="text-center py-12">
                      <Eye className="w-8 h-8 text-amber-400/50 mx-auto mb-3" aria-hidden="true" />
                      {critiqueNotice ? (
                        <p className={`text-sm ${critiqueNotice.kind === 'error' ? 'text-rose-300/90' : 'text-fg-50'}`} role={critiqueNotice.kind === 'error' ? 'alert' : undefined}>{critiqueNotice.text}</p>
                      ) : (
                        <p className="text-sm text-fg-50">No review yet</p>
                      )}
                      <p className="text-xs text-fg-40 mt-1">Kiro reviews spacing, colour, typography, consistency, responsiveness and accessibility.</p>
                      <button onClick={() => void runCritique()} className="mt-3 px-3 py-1.5 text-xs rounded-md bg-amber-500/15 text-amber-300 hover:bg-amber-500/25">
                        {critiqueNotice ? 'Try again' : 'Run review'}
                      </button>
                    </div>
                  ) : (
                    <div className="space-y-3">
                      {critiqueNotice && (
                        <p className={`text-xs px-2.5 py-1.5 rounded-md ${critiqueNotice.kind === 'error' ? 'text-rose-300/90 bg-rose-500/10' : 'text-fg-50 bg-surface-2'}`} role={critiqueNotice.kind === 'error' ? 'alert' : undefined}>
                          {critiqueNotice.text}{critiqueNotice.kind === 'error' ? ' Showing the previous review.' : ''}
                        </p>
                      )}
                      <div className="flex items-center justify-between mb-2">
                        <span className="text-xs text-fg-40">
                          {critiqueFindings.filter(f => f.severity === 'high').length} high · {critiqueFindings.filter(f => f.severity === 'medium').length} medium · {critiqueFindings.filter(f => f.severity === 'low').length} low
                          {critiqueSavedAt && reviewedAgo(critiqueSavedAt) && <> · Reviewed {reviewedAgo(critiqueSavedAt)}</>}
                        </span>
                        <button
                          onClick={() => void runCritique()}
                          className="text-xs text-amber-400 hover:text-amber-300 flex items-center gap-1"
                        >
                          <RotateCcw className="w-3 h-3" aria-hidden="true" />
                          Re-analyze
                        </button>
                      </div>
                      {critiqueFindings.map((finding, i) => (
                        <div key={i} className="p-3 rounded-lg border border-line-2 bg-surface-1 space-y-2">
                          <div className="flex items-start justify-between gap-2">
                            <div className="flex items-center gap-2 min-w-0">
                              <span className={`w-2 h-2 rounded-full flex-shrink-0 ${
                                finding.severity === 'high' ? 'bg-red-400' :
                                finding.severity === 'medium' ? 'bg-amber-400' : 'bg-blue-400'
                              }`} />
                              <span className="text-sm font-medium text-fg truncate">{finding.title}</span>
                            </div>
                            <span className="text-[10px] px-1.5 py-0.5 rounded bg-surface-3 text-fg-50 flex-shrink-0">{finding.category}</span>
                          </div>
                          {finding.description && (
                            <p className="text-xs text-fg-50 leading-relaxed">{finding.description}</p>
                          )}
                          {finding.file && (
                            <p className="text-[11px] text-fg-30 font-mono">{finding.file}</p>
                          )}
                          <button
                            onClick={() => {
                              // Apply fix: prefill chat input and switch to chat tab
                              const prefix = finding.file
                                ? `[Fix in ${finding.file}]\n`
                                : ''
                              setEditInput(prev => prev ? prev + '\n' + prefix + finding.fix : prefix + finding.fix)
                              setSidebarTab('chat')
                            }}
                            className="w-full text-left px-2.5 py-1.5 rounded-md text-xs bg-violet-500/10 text-violet-300 hover:bg-violet-500/20 border border-violet-500/20 transition-colors"
                          >
                            Apply fix: {finding.fix.length > 80 ? finding.fix.slice(0, 77) + '...' : finding.fix}
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* === VERSIONS TAB === */}
              {sidebarTab === 'versions' && (
                <div className="flex-1 overflow-y-auto px-4 py-3 bg-amber-500/5">
                  <div className="flex items-center justify-between mb-3">
                    <div className="flex items-center gap-2 text-sm font-medium text-fg">
                      <History className="w-4 h-4 text-amber-400" />
                      Versions
                      {currentVersion !== null && <span className="text-xs text-fg-40 font-normal">· current v{currentVersion}</span>}
                    </div>
                    {historyBytes > 0 && <span className="text-[10px] text-fg-30">{formatBytes(historyBytes)}</span>}
                  </div>
                  {versions.length === 0 ? (
                    <p className="text-xs text-fg-40">No versions yet. A version is saved after every build, edit, and rewind.</p>
                  ) : (
                    <div className="space-y-1.5">
                      {versions.map((v) => {
                        const KindIcon = VERSION_KIND_ICON[v.kind] || PenLine
                        // The diff always compares a version with the current source, so the
                        // current version's button compares the version just before it.
                        const compareBase = v.is_current
                          ? versions.reduce<typeof v | null>((best, o) => o.version < v.version && (!best || o.version > best.version) ? o : best, null)
                          : v
                        const failed = v.kind === 'failed'
                        const busy = rewindingTo === v.timestamp
                        return (
                          <div key={v.timestamp} className={`p-2 rounded-lg group ${v.is_current ? 'bg-amber-500/10 ring-1 ring-amber-500/30' : 'bg-surface-2'} ${failed ? 'opacity-60' : ''}`}>
                            <div className="flex items-start justify-between gap-2">
                              <div className="flex-1 min-w-0">
                                <div className="flex items-center gap-1.5 text-xs">
                                  <KindIcon className={`w-3 h-3 flex-shrink-0 ${failed ? 'text-red-400' : v.kind === 'rewind' ? 'text-blue-400' : 'text-fg-40'}`} />
                                  <span className="font-mono font-semibold text-fg-80">v{v.version}</span>
                                  <span className="text-fg-70 truncate">{v.message}</span>
                                  {v.is_current && <span className="ml-auto flex-shrink-0 text-[10px] font-bold uppercase text-amber-500">Current</span>}
                                </div>
                                <div className="text-[10px] text-fg-40 mt-0.5 pl-[18px]">
                                  {formatSnapshotTime(v.timestamp)}
                                  {v.files_modified.length > 0 && ` · ${v.files_modified.length} file${v.files_modified.length === 1 ? '' : 's'}`}
                                  {failed && ' · finished with errors'}
                                </div>
                              </div>
                              <div className="flex items-center gap-1 opacity-70 group-hover:opacity-100 transition-opacity">
                                {!v.is_current && (
                                  <button
                                    onClick={() => previewVersion(v)}
                                    disabled={!!versionPreviewLoading || !!rewindingTo}
                                    className={`p-1 rounded disabled:opacity-50 ${versionPreview?.timestamp === v.timestamp ? 'bg-amber-500/25 text-amber-300' : 'hover:bg-amber-500/20 text-amber-300/80'}`}
                                    title={versionPreview?.timestamp === v.timestamp ? 'Stop previewing this version' : `Preview v${v.version} without changing the project`}
                                  >
                                    {versionPreviewLoading === v.timestamp ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Eye className="w-3.5 h-3.5" />}
                                  </button>
                                )}
                                <button
                                  onClick={() => { if (compareBase) loadDiff(compareBase.timestamp) }}
                                  disabled={diffLoading || !compareBase}
                                  className="p-1 hover:bg-blue-500/20 rounded text-blue-400 disabled:opacity-30"
                                  title={!compareBase ? 'No earlier version to compare'
                                    : v.is_current ? `Show changes from v${compareBase.version}` : 'Compare with current'}
                                >
                                  <FileSearch className="w-3.5 h-3.5" />
                                </button>
                                {!v.is_current && (
                                  <>
                                    <button
                                      onClick={() => rewindToVersion(v)}
                                      disabled={!!rewindingTo || editLoading}
                                      className="p-1 hover:bg-amber-500/20 rounded text-amber-400 disabled:opacity-50"
                                      title={`Rewind to v${v.version}`}
                                    >
                                      {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RotateCcw className="w-3.5 h-3.5" />}
                                    </button>
                                    <button
                                      onClick={() => deleteVersion(v)}
                                      disabled={!!rewindingTo}
                                      className="p-1 hover:bg-red-500/20 rounded text-fg-40 hover:text-red-400 disabled:opacity-50"
                                      title="Delete this version"
                                    >
                                      <Trash2 className="w-3.5 h-3.5" />
                                    </button>
                                  </>
                                )}
                              </div>
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>
              )}

              {/* === CHAT TAB === */}
              {sidebarTab === 'chat' && (<>
              
              {/* Active Files During Edit */}
              {editLoading && activeFiles.length > 0 && (
                <div className="px-4 py-3 border-b border-line-2 bg-violet-500/5">
                  <div className="text-xs text-fg-40 mb-2">Currently editing</div>
                  <div className="flex flex-wrap gap-2">
                    {activeFiles.map((file, i) => (
                      <span key={i} className="px-2 py-1 bg-violet-500/20 text-violet-300 rounded text-xs flex items-center gap-1">
                        <FileCode className="w-3 h-3" />
                        {file}
                      </span>
                    ))}
                  </div>
                </div>
              )}
              
              <div className="flex-1 overflow-y-auto p-4">
                {/* Spec Content */}
                {(generatingSpec || generatedSpec) && (
                  <div className="mb-4 p-4 bg-surface-2 rounded-lg border border-line-2">
                    <div className="flex items-center justify-between mb-3">
                      <div className="flex items-center gap-2 text-sm font-medium text-fg">
                        <FileCode className="w-4 h-4 text-violet-400" />
                        Generated Spec
                      </div>
                      {generatedSpec && !generatingSpec && (
                        <button onClick={downloadSpec} className="text-xs text-violet-400 hover:text-violet-300">
                          Download
                        </button>
                      )}
                    </div>
                    {generatingSpec && !generatedSpec && (
                      <div className="flex items-center gap-2 text-fg-50 text-sm">
                        <Loader2 className="w-4 h-4 animate-spin" />
                        Analyzing your app...
                      </div>
                    )}
                    {generatedSpec && (
                      <div className="text-sm text-fg-70 whitespace-pre-wrap max-h-64 overflow-y-auto font-mono text-xs leading-relaxed">
                        {generatedSpec}
                        {generatingSpec && <span className="animate-pulse">▊</span>}
                      </div>
                    )}
                  </div>
                )}

                <div className="space-y-3">
                  {editLogs.length === 0 && !generatedSpec && (
                    <div className="text-center py-8">
                      <div className="w-12 h-12 rounded-xl bg-violet-500/20 flex items-center justify-center mx-auto mb-3">
                        <MessageSquare className="w-6 h-6 text-violet-400" />
                      </div>
                      {previewUnavailable ? (
                        <p className="text-sm text-fg-70">Your source is saved.<br/>Ask Kiro to make changes, or use Retry preview.</p>
                      ) : (
                        <p className="text-sm text-fg-70">Your app is ready!<br/>Ask Kiro to make changes.</p>
                      )}
                    </div>
                  )}
                  {(() => {
                    // Group logs into conversation turns: each 'user' log starts a new group
                    // with subsequent detail/complete/error logs as the AI response
                    const elements: React.ReactNode[] = []
                    let pendingDetails: {type: string, content: string}[] = []

                    const flushDetails = (upToIndex: number) => {
                      if (pendingDetails.length === 0) return
                      const details = [...pendingDetails]
                      pendingDetails = []
                      // Details are always hidden behind toggle, keyed by index
                      const shouldShow = expandedDetails.has(upToIndex)
                      if (shouldShow) {
                        elements.push(
                          <div key={`details-${upToIndex}`} className="flex gap-3">
                            <div className="w-8 h-8 rounded-full bg-gradient-to-br from-violet-400 to-purple-500 flex items-center justify-center flex-shrink-0 shadow-lg">
                              <Sparkles className="w-4 h-4 text-fg" />
                            </div>
                            <div className="bg-surface-2 border border-line-2 p-3 rounded-2xl rounded-tl-md text-sm flex-1 space-y-1">
                              {details.map((d, di) => (
                                <div key={di} className="text-fg-70 text-sm">{d.content}</div>
                              ))}
                            </div>
                          </div>
                        )
                      }
                    }

                    editLogs.forEach((log, i) => {
                      if (log.type === 'user') {
                        // Flush any pending details from previous turn
                        flushDetails(i)
                        elements.push(
                          <div key={i} className="flex justify-end">
                            <div className="bg-gradient-to-r from-violet-600 to-purple-600 text-white p-3 rounded-2xl rounded-br-md text-sm max-w-[85%] shadow-lg">
                              {log.content}
                            </div>
                          </div>
                        )
                      } else if (log.type === 'complete') {
                        // Flush details before the complete message
                        flushDetails(i)
                        elements.push(
                          <div key={i} className="flex gap-3">
                            <div className="w-8 h-8 rounded-full bg-gradient-to-br from-emerald-400 to-green-500 flex items-center justify-center flex-shrink-0 shadow-lg">
                              <CheckCircle className="w-4 h-4 text-fg" />
                            </div>
                            <div className="bg-surface-2 border border-line-2 p-3 rounded-2xl rounded-tl-md text-sm flex-1">
                              <span className="text-green-400 font-medium">{log.content}</span>
                              {editLogs.filter(l => l.type === 'detail').length > 0 && (
                                <button 
                                  onClick={() => setExpandedDetails(prev => {
                                    const next = new Set(prev)
                                    if (next.has(i)) { next.delete(i) } else { next.add(i) }
                                    return next
                                  })}
                                  className="ml-2 text-xs text-fg-40 hover:text-fg-60 underline"
                                >
                                  {expandedDetails.has(i) ? 'Hide details' : 'Show details'}
                                </button>
                              )}
                            </div>
                          </div>
                        )
                      } else if (log.type === 'error') {
                        flushDetails(i)
                        elements.push(
                          <div key={i} className="flex gap-3">
                            <div className="w-8 h-8 rounded-full bg-gradient-to-br from-red-400 to-red-500 flex items-center justify-center flex-shrink-0 shadow-lg">
                              <X className="w-4 h-4 text-fg" />
                            </div>
                            <div className="bg-red-500/10 border border-red-500/30 p-3 rounded-2xl rounded-tl-md text-sm flex-1 text-red-400">
                              {log.content}
                            </div>
                          </div>
                        )
                      } else if (log.type === 'ask') {
                        flushDetails(i)
                        elements.push(
                          <div key={i} className="flex justify-end">
                            <div className="bg-surface-2 border border-line-3 text-fg p-3 rounded-2xl rounded-br-md text-sm max-w-[85%] flex gap-2">
                              <HelpCircle className="w-4 h-4 text-sky-300 flex-shrink-0 mt-0.5" />
                              <span>{log.content}</span>
                            </div>
                          </div>
                        )
                      } else if (log.type === 'answer') {
                        flushDetails(i)
                        elements.push(
                          <div key={i} className="flex gap-3">
                            <div className="w-8 h-8 rounded-full bg-gradient-to-br from-sky-400 to-blue-500 flex items-center justify-center flex-shrink-0 shadow-lg">
                              <HelpCircle className="w-4 h-4 text-fg" />
                            </div>
                            <div className="bg-surface-2 border border-line-2 p-3 rounded-2xl rounded-tl-md text-sm flex-1 min-w-0">
                              <div className="prose prose-sm prose-invert max-w-none text-[13px] leading-relaxed break-words">
                                <Suspense fallback={<div className="text-xs text-fg-40">Loading…</div>}><Markdown>{log.content}</Markdown></Suspense>
                              </div>
                              <div className="mt-2 flex items-center gap-3 text-[11px]">
                                <button
                                  onClick={() => makeThisChange(log.content)}
                                  disabled={editLoading}
                                  className="inline-flex items-center gap-1 text-violet-300 hover:text-violet-200 disabled:opacity-40"
                                  title="Switch to Build with this answer quoted"
                                >
                                  <Hammer className="w-3 h-3" /> Make this change
                                </button>
                                <span className="text-fg-30">Read-only answer · nothing was changed</span>
                              </div>
                            </div>
                          </div>
                        )
                      } else if (log.type === 'detail') {
                        pendingDetails.push(log)
                      } else if (log.type === 'info') {
                        // Neutral notices (a cancelled capture, a skipped step).
                        // These used to have no branch and were silently dropped.
                        flushDetails(i)
                        elements.push(
                          <div key={i} className="flex gap-3">
                            <div className="w-8 h-8 flex-shrink-0" aria-hidden="true" />
                            <div className="text-fg-50 text-sm py-1">{log.content}</div>
                          </div>
                        )
                      }
                    })

                    // Trailing details with nothing after them (a stream that
                    // ended on a detail, or a rewind's "Refreshing dev server…")
                    // used to be invisible: the only toggle lived in the loading
                    // row. Offer the toggle here when nothing is loading.
                    if (pendingDetails.length > 0 && !editLoading) {
                      elements.push(
                        <div key="details-trailing-toggle" className="flex gap-3">
                          <div className="w-8 h-8 flex-shrink-0" aria-hidden="true" />
                          <button
                            onClick={() => setExpandedDetails(prev => {
                              const next = new Set(prev)
                              if (next.has(-1)) { next.delete(-1) } else { next.add(-1) }
                              return next
                            })}
                            className="text-xs text-fg-40 hover:text-fg-60 underline text-left"
                          >
                            {expandedDetails.has(-1) ? 'Hide details' : `Show ${pendingDetails.length} detail${pendingDetails.length === 1 ? '' : 's'}`}
                          </button>
                        </div>
                      )
                    }
                    // Flush any remaining details (streaming in progress) — keyed to -1 for loading toggle
                    if (pendingDetails.length > 0 && expandedDetails.has(-1)) {
                      const details = [...pendingDetails]
                      elements.push(
                        <div key="details-loading" className="flex gap-3">
                          <div className="w-8 h-8 rounded-full bg-gradient-to-br from-violet-400 to-purple-500 flex items-center justify-center flex-shrink-0 shadow-lg">
                            <Sparkles className="w-4 h-4 text-fg" />
                          </div>
                          <div className="bg-surface-2 border border-line-2 p-3 rounded-2xl rounded-tl-md text-sm flex-1 space-y-1">
                            {details.map((d, di) => (
                              <div key={di} className="text-fg-70 text-sm">{d.content}</div>
                            ))}
                          </div>
                        </div>
                      )
                    }

                    return elements
                  })()}
                  {backgroundTask && !editLoading && (
                    <div className="flex gap-3" role="status" aria-live="polite">
                      <div className="w-8 h-8 rounded-full bg-gradient-to-br from-violet-400 to-purple-500 flex items-center justify-center flex-shrink-0">
                        <Sparkles className="w-4 h-4 text-fg" aria-hidden="true" />
                      </div>
                      <div className="bg-surface-2 border border-line-2 p-3 rounded-2xl rounded-tl-md text-sm flex-1">
                        <div className="flex items-center gap-2 text-violet-400">
                          <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                          <span>{backgroundTask.label}…</span>
                        </div>
                      </div>
                    </div>
                  )}
                  {editLoading && (
                    <div className="flex gap-3">
                      <div className="w-8 h-8 rounded-full bg-gradient-to-br from-violet-400 to-purple-500 flex items-center justify-center flex-shrink-0 shadow-lg animate-pulse">
                        <Sparkles className="w-4 h-4 text-fg" />
                      </div>
                      <div className="bg-surface-2 border border-line-2 p-3 rounded-2xl rounded-tl-md text-sm flex-1">
                        <div className="flex items-center gap-2 text-violet-400">
                          <Loader2 className="w-4 h-4 animate-spin" />
                          <span>{composerMode === 'ask' ? 'Looking through the project...' : 'Working on it...'}</span>
                          {editLogs.filter(l => l.type === 'detail').length > 0 && (
                            <button 
                              onClick={() => setExpandedDetails(prev => {
                                const next = new Set(prev)
                                if (next.has(-1)) { next.delete(-1) } else { next.add(-1) }
                                return next
                              })}
                              className="text-xs text-fg-40 hover:text-fg-60 underline"
                            >
                              {expandedDetails.has(-1) ? 'Hide details' : 'Show details'}
                            </button>
                          )}
                        </div>
                        {activeFiles.length > 0 && (
                          <div className="mt-2 flex flex-wrap gap-1">
                            {activeFiles.map((file, idx) => (
                              <span key={idx} className="text-xs bg-violet-500/20 text-violet-300 px-2 py-0.5 rounded-full">
                                {file}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                  <div ref={editLogsRef} />
                </div>
              </div>

              <div className="p-4 border-t border-line-2 space-y-3">
                {/* Attached Screenshot */}
                {attachedScreenshot && (
                  <div className="p-3 bg-violet-500/10 border border-violet-500/30 rounded-lg">
                    <div className="flex items-center justify-between mb-2">
                      <span className="text-xs text-violet-400 font-medium flex items-center gap-1">
                        <Camera className="w-3 h-3" />
                        Screenshot attached{attachedScreenshot.filename.includes('-annotated') && <span className="text-fg-40">· annotated</span>}
                      </span>
                      <div className="flex items-center gap-1">
                        <button
                          onClick={() => { setAnnotating(true); setAnnotateHint(false) }}
                          className="p-1 rounded text-violet-300 hover:text-fg hover:bg-violet-500/30 transition-colors"
                          title="Draw on this screenshot"
                          aria-label="Annotate screenshot"
                        >
                          <PenLine className="w-3.5 h-3.5" />
                        </button>
                        <button 
                          onClick={() => attachScreenshot(null)}
                          className="p-1 text-fg-40 hover:text-fg-60"
                          aria-label="Remove attachment"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </div>
                    </div>
                    {annotateHint && (
                      <div className="mb-2 flex items-start justify-between gap-2 rounded-md bg-violet-500/20 border border-violet-500/30 px-2 py-1.5">
                        <button onClick={() => { setAnnotating(true); setAnnotateHint(false) }} className="text-left text-[11px] text-violet-100 hover:underline flex items-center gap-1.5">
                          <PenLine className="w-3 h-3 flex-shrink-0" /> Draw on your screenshot to point at things
                        </button>
                        <button onClick={() => setAnnotateHint(false)} className="text-violet-200/60 hover:text-fg" aria-label="Dismiss hint"><X className="w-3 h-3" /></button>
                      </div>
                    )}
                    <img 
                      src={attachedScreenshot.dataUrl} 
                      alt="Screenshot" 
                      className="w-full h-24 object-cover rounded border border-line-2 cursor-pointer"
                      onClick={() => { setAnnotating(true); setAnnotateHint(false) }}
                      title="Click to annotate"
                    />
                    <p className="text-xs text-fg-40 mt-2">Kiro will see this screenshot when you send your message</p>
                  </div>
                )}
                {attachedElements.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {attachedElements.map(a => (
                      <span key={a.id} className="inline-flex items-center gap-1 max-w-full pl-2 pr-1 py-0.5 rounded-full bg-violet-500/15 border border-violet-500/30 text-[11px] text-violet-200" title={a.context}>
                        <Crosshair className="w-3 h-3 flex-shrink-0 text-violet-400" />
                        <span className="truncate font-mono">{a.label}</span>
                        <button onClick={() => setAttachedElements(prev => prev.filter(x => x.id !== a.id))} className="p-0.5 rounded-full hover:bg-surface-3 text-fg-50 hover:text-fg" aria-label={`Remove ${a.label}`}><X className="w-3 h-3" /></button>
                      </span>
                    ))}
                  </div>
                )}
                {/* Thread indicator. "New thread" arms the next message to
                    start a fresh Kiro conversation; it no longer needs text in
                    the composer first, and it shows with a screenshot attached. */}
                {hasConversation && composerMode === 'build' && (
                  <div className="flex items-center justify-between text-xs text-fg-40">
                    {freshThread ? (
                      <>
                        <span className="text-violet-300" title="Your next message starts a new Kiro conversation. Files and versions are kept.">Context cleared: Kiro won't see this chat</span>
                        <button
                          onClick={() => setFreshThread(false)}
                          disabled={editLoading}
                          className="text-fg-50 hover:text-fg-80 disabled:opacity-30 transition-colors"
                        >
                          Keep context
                        </button>
                      </>
                    ) : (
                      <>
                        <span>Continuing conversation</span>
                        <button
                          onClick={() => { setFreshThread(true); editInputRef.current?.focus() }}
                          disabled={editLoading}
                          className="flex items-center gap-1 text-fg-40 hover:text-violet-400 disabled:opacity-30 disabled:hover:text-fg-40 transition-colors"
                          title="Kiro forgets this chat from your next message on. Files, versions, and the log here are kept. (Cmd+Shift+Enter sends in a new thread.)"
                        >
                          <RotateCcw className="w-3 h-3" aria-hidden="true" />
                          New thread: clear context
                        </button>
                      </>
                    )}
                  </div>
                )}
                {/* Paste hint when no screenshot */}
                {!attachedScreenshot && !hasConversation && (
                  <div className="text-xs text-fg-50 text-center">
                    Tip: Paste an image (Cmd+V) to reference the UI
                  </div>
                )}
                {referenceImages.length > 0 && (
                  <div className="text-xs text-fg-40 text-center flex items-center justify-center gap-1">
                    <ImagePlus className="w-3 h-3 text-violet-400" />
                    {referenceImages.length} reference image{referenceImages.length !== 1 ? 's' : ''} attached
                  </div>
                )}
                <div className="flex gap-2 items-end">
                  <label
                    className="flex items-center justify-center h-9 w-9 flex-shrink-0 self-end rounded-md border border-line-2 bg-surface-1 text-fg-40 hover:text-fg-70 hover:border-line-3 cursor-pointer transition-colors"
                    title="Upload image"
                  >
                    <Camera className="w-4 h-4" />
                    <input
                      type="file"
                      accept="image/*"
                      className="hidden"
                      onChange={async (e) => {
                        const file = e.target.files?.[0]
                        if (!file || !currentProjectId) return

                        const reader = new FileReader()
                        reader.onload = async (event) => {
                          const dataUrl = event.target?.result as string
                          try {
                            const { data } = await api.screenshots.save(API_URL, currentProjectId, { image: dataUrl, description: 'Uploaded image', source: 'manual' })
                            if (data.screenshot) {
                              attachScreenshot({ filename: data.screenshot.filename, dataUrl })
                              setScreenshotCount(prev => prev + 1)
                              // Keep the uploaded image as a persistent reference too.
                              try {
                                const { data: refData } = await api.screenshots.uploadReferenceImage(API_URL, currentProjectId, { image: dataUrl, description: 'Uploaded image' })
                                if (!refData.error) {
                                  const { data: listData } = await api.screenshots.referenceImages(API_URL, currentProjectId)
                                  setReferenceImages(listData.references || [])
                                }
                              } catch { /* non-fatal: the edit still has the attached screenshot */ }
                            } else {
                              setEditLogs(prev => [...prev, { type: 'error', content: data.error || 'Could not attach that image' }])
                            }
                          } catch (error) {
                            console.error('Failed to upload image:', error)
                            setEditLogs(prev => [...prev, { type: 'error', content: 'Could not attach that image' }])
                          }
                        }
                        reader.readAsDataURL(file)
                        e.target.value = '' // Reset input
                      }}
                    />
                  </label>
                  <div className="relative flex-1">
                    <Textarea
                      ref={editInputRef}
                      value={editInput}
                      onChange={(e) => {
                        setEditInput(e.target.value)
                        // Auto-resize textarea
                        e.target.style.height = 'auto'
                        e.target.style.height = Math.min(e.target.scrollHeight, 200) + 'px'
                      }}
                      placeholder={composerMode === 'ask' ? 'Ask about this project — nothing will change...' : attachedScreenshot ? 'Describe what to change...' : 'Make the header blue...'}
                      className="bg-surface-1 border-line-2 text-fg placeholder:text-fg-45 focus:border-violet-500 focus:ring-violet-500 min-h-[40px] max-h-[200px] resize-none overflow-y-auto"
                      rows={1}
                      onKeyDown={(e) => {
                        // Enter sends; Cmd/Ctrl+Shift+Enter sends in a new
                        // thread; Shift+Enter alone is a newline. (The old
                        // check required !shiftKey, so the new-thread
                        // shortcut could never fire.)
                        const newThreadShortcut = e.key === 'Enter' && e.shiftKey && (e.metaKey || e.ctrlKey)
                        if (e.key === 'Enter' && (!e.shiftKey || newThreadShortcut)) {
                          e.preventDefault()
                          if (composerMode === 'ask') sendAskMessage()
                          else sendEditMessage(newThreadShortcut)
                        }
                      }}
                    />
                  </div>
                  <Button
                    onClick={() => composerMode === 'ask' ? sendAskMessage() : sendEditMessage()}
                    disabled={editLoading || !editInput.trim()}
                    className={`${composerMode === 'ask' ? 'bg-sky-600 hover:bg-sky-700' : 'bg-violet-600 hover:bg-violet-700'} disabled:opacity-30 self-end`}
                    title={composerMode === 'ask' ? 'Ask (read-only)' : 'Build'}
                  >
                    {composerMode === 'ask' ? <HelpCircle className="w-4 h-4" /> : <Send className="w-4 h-4" />}
                  </Button>
                </div>
                {/* Per-project model/effort switcher: persists to the project, applies to every Kiro call.
                    The selects size to their value (flex-auto) and wrap to a second row
                    rather than truncate; their text is one step below the composer's. */}
                <div className="flex flex-wrap items-center gap-2 mt-2 min-w-0">
                  <div className="inline-flex rounded-md border border-line-2 bg-surface-1 p-0.5 text-[11px]" role="group" aria-label="Composer mode" data-tour="composer-mode">
                    <button
                      onClick={() => setComposerMode('build')}
                      disabled={editLoading}
                      className={`px-2 py-0.5 rounded ${composerMode === 'build' ? 'bg-violet-600 text-white' : 'text-fg-50 hover:text-fg-80'} disabled:opacity-50`}
                      title="Build: Kiro edits the project and saves a version"
                      aria-pressed={composerMode === 'build'}
                    >
                      Build
                    </button>
                    <button
                      onClick={() => setComposerMode('ask')}
                      disabled={editLoading}
                      className={`px-2 py-0.5 rounded ${composerMode === 'ask' ? 'bg-sky-600 text-white' : 'text-fg-50 hover:text-fg-80'} disabled:opacity-50`}
                      title="Ask: Kiro answers with read-only tools; nothing changes"
                      aria-pressed={composerMode === 'ask'}
                    >
                      Ask
                    </button>
                  </div>
                  <Select
                    value={projectSettings?.model || 'default'}
                    onValueChange={(v) => patchProjectSettings({ model: v === 'default' ? '' : v })}
                    disabled={!projectSettings || editLoading}
                  >
                    <SelectTrigger className="h-7 w-auto min-w-0 max-w-full flex-auto truncate bg-surface-1 border-line-2 rounded-md text-[10px] text-fg-60 hover:text-fg-80 focus:ring-0 px-2" title="Model for this project">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent position="popper" className="bg-elevated border-line-2 rounded-lg max-h-72">
                      <SelectItem value="default">Default model</SelectItem>
                      {availableModels.map(m => (
                        <SelectItem key={m.model_name} value={m.model_name}>{m.model_name} · {m.rate_multiplier}x</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Select
                    value={projectSettings?.effort || 'default'}
                    onValueChange={(v) => patchProjectSettings({ effort: v === 'default' ? '' : v })}
                    disabled={!projectSettings || editLoading}
                  >
                    <SelectTrigger className="h-7 w-auto min-w-0 max-w-full flex-auto truncate bg-surface-1 border-line-2 rounded-md text-[10px] text-fg-60 hover:text-fg-80 focus:ring-0 px-2" title="Effort for this project">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent position="popper" className="bg-elevated border-line-2 rounded-lg">
                      <SelectItem value="default">{EFFORT_LABELS['']}</SelectItem>
                      {settingsOptions.effort_levels.map(e => (
                        <SelectItem key={e} value={e}>{EFFORT_LABELS[e] ?? e}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              </>)}
            </div>
          </div>
        )}
      </div>
      </div>

      {/* Resize window modal for screenshots. This is a forced choice: the
          pending capture in pendingAfterResize only runs from
          handleResizeConfirm, so Escape and backdrop clicks are prevented
          rather than turned into a dismissal. Rendered only while open so
          the overlay is gone instantly before the capture starts. */}
      {showResizeModal && (
        <Dialog open>
          <DialogContent
            showCloseButton={false}
            overlayClassName="bg-scrim backdrop-blur-sm"
            className="bg-elevated text-fg border-line-2 rounded-2xl w-[calc(100%-2rem)] max-w-md sm:max-w-md p-6 gap-0 shadow-2xl block"
            onEscapeKeyDown={e => e.preventDefault()}
            onPointerDownOutside={e => e.preventDefault()}
          >
            <DialogTitle className="text-lg font-semibold text-fg leading-normal mb-2">Resize window?</DialogTitle>
            <DialogDescription className="text-fg-60 text-sm mb-6">
              We recommend taking screenshots in full screen mode for the best quality.
              Can we resize the window?
            </DialogDescription>
            <div className="flex gap-3 justify-end">
              <button
                onClick={() => handleResizeConfirm(false)}
                className="px-4 py-2 rounded-lg text-sm text-fg-60 hover:text-fg hover:bg-surface-3 transition-colors"
              >
                No, capture as-is
              </button>
              <button
                onClick={() => handleResizeConfirm(true)}
                className="px-4 py-2 rounded-lg text-sm bg-violet-600 hover:bg-violet-500 text-white font-medium transition-colors"
              >
                Yes, resize & capture
              </button>
            </div>
          </DialogContent>
        </Dialog>
      )}

      </TooltipProvider>
    )
  }

  // Home View
  return (
    <>
    <DisclaimerModal onAcknowledge={() => setDisclaimerAccepted(true)} />
    {homeError && (
      <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 flex items-center gap-3 px-4 py-2.5 bg-red-950/90 border border-red-500/30 rounded-xl text-sm text-red-200 shadow-xl max-w-[80vw]">
        <span className="truncate">{homeError}</span>
        <button onClick={() => setHomeError(null)} className="text-red-300/60 hover:text-red-200 shrink-0" aria-label="Dismiss error">
          <X className="w-4 h-4" />
        </button>
      </div>
    )}
    {backgroundBuild && (
      <div className="fixed bottom-6 right-6 z-50 flex items-center gap-3 px-4 py-2.5 bg-elevated border border-line-2 rounded-xl text-sm shadow-xl max-w-[360px]">
        {backgroundBuild.phase === 'error' ? (
          <AlertTriangle className="w-4 h-4 text-red-400 shrink-0" />
        ) : backgroundBuild.phase === 'ready' ? (
          <CheckCircle className="w-4 h-4 text-emerald-400 shrink-0" />
        ) : (
          <Loader2 className="w-4 h-4 text-violet-400 animate-spin shrink-0" />
        )}
        <button onClick={resumeBackgroundBuild} className="text-left min-w-0 hover:opacity-80" aria-label={`Open background build ${backgroundBuild.name}`}>
          <span className="block text-fg-90 truncate">{backgroundBuild.name}</span>
          <span className="block text-[11px] text-fg-40">
            {backgroundBuild.phase === 'error' ? 'Build failed — click to view'
              : backgroundBuild.phase === 'ready' ? 'Ready — click to open'
              : 'Building in the background…'}
          </span>
        </button>
        {(backgroundBuild.phase === 'ready' || backgroundBuild.phase === 'error') && (
          <button
            onClick={() => { setBackgroundBuild(null); buildSessionRef.current = null }}
            className="text-fg-30 hover:text-fg-70 shrink-0" aria-label="Dismiss background build"
          >
            <X className="w-4 h-4" />
          </button>
        )}
      </div>
    )}
    <SettingsPanel
      open={showAppSettings}
      onOpenChange={setShowAppSettings}
      scope="app"
      apiUrl={API_URL}
      value={appSettings}
      options={settingsOptions}
      models={availableModels}
      agents={availableAgents}
      onSave={handleSaveAppSettings}
    />
    <DesignSystemsDialog
      open={showDesignSystems}
      onOpenChange={setShowDesignSystems}
      apiUrl={API_URL}
      selectedId={selectedDesignSystemId}
      onSelect={(sys) => { applyDesignSystem(sys); reloadDesignSystems() }}
      saveFromProject={currentProjectId ? (async () => {
        const created = await saveProjectAsDesignSystem(API_URL, currentProjectId, {})
        await reloadDesignSystems()
        return created
      }) : undefined}
    />
    {projectSettings && (
      <SettingsPanel
        open={showProjectSettings}
        onOpenChange={setShowProjectSettings}
        scope="project"
        projectName={projectName}
        value={projectSettings}
        options={settingsOptions}
        models={availableModels}
        agents={availableAgents}
        onSave={handleSaveProjectSettings}
      />
    )}
    <ConfirmDialog
      open={confirmDialog.open}
      onOpenChange={(open) => setConfirmDialog(prev => ({ ...prev, open }))}
      onConfirm={confirmDialog.onConfirm}
      title={confirmDialog.title}
      description={confirmDialog.description}
      confirmText={confirmDialog.confirmText || "Delete"}
      variant={confirmDialog.variant || "danger"}
      loading={confirmDialog.isDeleteConfirm && deletingProjects.size > 0}
      secondaryText={confirmDialog.secondaryText}
      onSecondary={confirmDialog.onSecondary}
    />
    <ProjectNameDialog
      open={projectNameDialog.open}
      onOpenChange={(open) => setProjectNameDialog(prev => ({ ...prev, open }))}
      onSubmit={submitProjectName}
      mode={projectNameDialog.mode}
      initialName={projectNameDialog.projectId}
      loading={projectNameLoading}
      error={projectNameError}
    />

    <div className="h-screen bg-background text-fg flex flex-col overflow-hidden">
      <AppHeader
        appView={appView}
        buildPhase={buildPhase}
        projectName={projectName}
        isMac={isMac}
        goHome={goHome}
        goingHome={goingHome}
        deviceFrame={deviceFrame}
        setDeviceFrame={setDeviceFrame}
        refreshPreview={refreshPreview}
        openInBrowser={openInBrowser}
        onOpenSettings={() => setShowAppSettings(true)}
        builderTheme={appSettings.builder_theme}
        onBuilderThemeChange={setBuilderTheme}
        iconSrc={appIcon}
      />
      <div className="flex-1 flex overflow-hidden">
      {/* Sidebar */}
      <aside className={`${sidebarCollapsed ? 'w-16' : 'w-64'} border-r border-line-1 flex flex-col bg-elevated backdrop-blur-xl transition-all duration-300 ease-in-out relative z-20`}>
        {/* Collapse toggle button */}
        <button 
          onClick={() => setSidebarCollapsed(!sidebarCollapsed)}
          className="absolute -right-5 top-1/2 -translate-y-1/2 z-30 w-10 h-10 bg-surface-3 border border-line-2 rounded-full flex items-center justify-center hover:bg-surface-4 transition-colors cursor-pointer"
          title={sidebarCollapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {sidebarCollapsed ? (
            <PanelLeft className="w-4 h-4 text-violet-400" />
          ) : (
            <PanelLeftClose className="w-4 h-4 text-violet-400" />
          )}
        </button>
        
        <nav className="flex-1 px-3 pt-3 space-y-0.5 overflow-y-auto">
          <button onClick={() => setShowProjectsDashboard(false)} className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg ${!showProjectsDashboard ? 'bg-violet-500/10 text-fg' : 'hover:bg-surface-2 text-fg-70 hover:text-fg'} text-[14px] font-medium ${sidebarCollapsed ? 'justify-center' : ''} transition-colors`} title="Home">
            <Home className="w-4 h-4 text-violet-400 flex-shrink-0" />
            {!sidebarCollapsed && <span>Home</span>}
          </button>

          {!sidebarCollapsed && (
            <>
              <SidebarProjectList
                projectsList={projectsList}
                projectsOpen={projectsOpen}
                setProjectsOpen={setProjectsOpen}
                openProject={openProject}
                deleteProject={deleteProject}
                renameProject={renameProject}
                duplicateProject={duplicateProject}
                deletingProjects={deletingProjects}
                openImportDialog={openImportDialog}
                onViewAllProjects={() => setShowProjectsDashboard(true)}
              />
            </>
          )}
          
          {/* Collapsed state icons */}
          {sidebarCollapsed && (
            <>
              <button 
                onClick={() => { setSidebarCollapsed(false); setProjectsOpen(true) }} 
                className="w-full flex items-center justify-center px-3 py-2.5 rounded-lg hover:bg-surface-2 text-fg-70 hover:text-fg transition-colors"
                title="Projects"
              >
                <FolderOpen className="w-4 h-4 text-amber-400/70" />
              </button>
            </>
          )}
        </nav>


      </aside>

      {/* Main */}
      <main className="flex-1 flex flex-col p-6 lg:p-8 pt-8 lg:pt-10 pb-10 lg:pb-12 min-h-0 relative bg-dot-pattern">
        {/* Ambient glow */}
        <div className="ambient-glow top-[-200px] left-1/2 -translate-x-1/2" />
        <div className="w-full max-w-4xl xl:max-w-5xl 2xl:max-w-6xl mx-auto flex-1 flex flex-col min-h-0 relative z-10">

        {showProjectsDashboard ? (
          <ProjectsDashboard
            projectsList={projectsList}
            openProject={openProject}
            deleteProject={deleteProject}
            renameProject={renameProject}
            duplicateProject={duplicateProject}
            deletingProjects={deletingProjects}
            openImportDialog={openImportDialog}
            onBack={() => setShowProjectsDashboard(false)}
            deleteSelectedProjects={deleteSelectedProjects}
            selectAllProjects={selectAllProjects}
            deselectAllProjects={deselectAllProjects}
            toggleProjectSelection={toggleProjectSelection}
            selectedProjects={selectedProjects}
            selectMode={selectMode}
            setSelectMode={setSelectMode}
            setSelectedProjects={setSelectedProjects}
          />
        ) : (
        <>
          {/* Header — compact row with title + mode tabs */}
          <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4 sm:gap-6 mb-5 lg:mb-6 flex-shrink-0">
            <motion.div initial={{ opacity: 0, y: -10 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.4 }}>
              <h1 className="text-[32px] font-semibold tracking-[-0.03em] leading-tight bg-gradient-to-r from-fg via-fg to-fg-70 bg-clip-text text-transparent">What will you build ?</h1>
              <p className="text-[14px] text-fg-70 mt-1">
                {buildMode === 'freeflow' && 'Describe your app idea in plain language. The more detail you give, the better the result.'}
                {buildMode === 'spec' && 'Upload a spec document (.txt or .md). We\'ll build exactly what you define.'}
                {buildMode === 'backwards' && 'Not sure yet? We\'ll ask questions to shape your idea into a detailed spec.'}
              </p>
            </motion.div>

            <motion.div initial={{ opacity: 0, y: -10 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.4, delay: 0.1 }} className="flex gap-1.5 p-1 bg-surface-1 rounded-xl glass" data-tour="build-modes">
              {[
                { id: 'freeflow', label: 'Describe', icon: PenLine, color: 'text-violet-400' },
                { id: 'spec', label: 'Upload', icon: FileUp, color: 'text-emerald-400' },
                { id: 'backwards', label: 'Discover', icon: Compass, color: 'text-amber-400' },
              ].map(mode => (
                <button key={mode.id} onClick={() => setBuildMode(mode.id as BuildMode)} className={`relative flex items-center gap-2 px-4 py-2 rounded-lg text-[13px] font-medium transition-all duration-200 ${buildMode === mode.id ? 'bg-surface-4 text-fg glow-violet tab-active' : 'text-fg-60 hover:text-fg-80 hover:bg-surface-1'}`}>
                  <mode.icon className={`w-3.5 h-3.5 ${buildMode === mode.id ? mode.color : ''}`} />{mode.label}
                </button>
              ))}
            </motion.div>
          </div>

          {/* Mode content with AnimatePresence */}
          <AnimatePresence mode="wait">

          {/* Describe Mode */}
          {buildMode === 'freeflow' && (
            <motion.div key="freeflow" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -12 }} transition={{ duration: 0.25 }} className="flex-1 flex flex-col min-h-[200px] gap-4">
              <StarterGallery apiUrl={API_URL} onSelect={applyStarter} selectedId={selectedStarterId} />
              {starterNotice && (
                <div className="text-[12px] text-violet-200/90 bg-violet-500/10 border border-violet-500/20 rounded-lg px-3 py-1.5 flex-shrink-0" role="status">{starterNotice}</div>
              )}
              <div className="flex-1 min-h-0 textarea-glow rounded-xl">
                <Textarea 
                  ref={textareaRef}
                  data-tour="describe-input" 
                  placeholder="A dashboard that visualizes real-time analytics with live charts, user authentication, and a settings panel..." 
                  value={prompt} 
                  onChange={(e) => { setPrompt(e.target.value); if (selectedStarterId) setSelectedStarterId(null) }}
                  className="w-full h-full bg-gradient-to-b from-surface-1 to-surface-1 border-line-2 rounded-xl text-[15px] text-fg placeholder:text-fg-40 resize-none focus:border-violet-500/30 focus:ring-0 p-5 leading-relaxed" 
                />
              </div>
              {/* Toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-3 flex-shrink-0">
                <div className="flex items-center gap-2 lg:gap-3">
                  <div className="flex items-center gap-1" data-tour="component-lib">
                    <Select value={componentLib} onValueChange={setComponentLib}>
                      <SelectTrigger className="w-44 lg:w-48 h-9 bg-gradient-to-r from-cyan-500/[0.08] to-blue-500/[0.06] border border-cyan-500/20 rounded-lg text-[13px] text-cyan-100/80 focus:ring-0 focus:border-cyan-400/30 hover:from-cyan-500/[0.12] hover:to-blue-500/[0.10] transition-all">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent className="bg-elevated border-line-2 rounded-lg">
                        <SelectItem value="cloudscape">Cloudscape</SelectItem>
                        <SelectItem value="shadcn">ShadCN</SelectItem>
                        <SelectItem value="mui">Material UI</SelectItem>
                        <SelectItem value="chakra">Chakra UI</SelectItem>
                        <SelectItem value="antd">Ant Design</SelectItem>
                      </SelectContent>
                    </Select>
                    <button onClick={() => setShowComponentPreview(true)} className="h-9 w-9 flex items-center justify-center bg-gradient-to-br from-violet-500/10 to-fuchsia-500/10 border border-violet-500/20 rounded-lg text-violet-400/70 hover:text-violet-300 hover:border-violet-500/30 hover:from-violet-500/15 hover:to-fuchsia-500/15 transition-all" title="Preview components">
                      <Palette className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <button
                    onClick={() => setShowDesignSystems(true)}
                    data-tour="design-system"
                    className={`h-9 px-3 flex items-center gap-1.5 rounded-lg text-[13px] transition-all ${selectedDesignSystemId ? 'bg-gradient-to-r from-violet-500/15 to-fuchsia-500/10 border border-violet-400/30 text-violet-200' : 'bg-gradient-to-r from-violet-500/[0.06] to-fuchsia-500/[0.04] border border-violet-500/15 text-violet-200/60 hover:text-violet-200/90 hover:border-violet-500/25'}`}
                    title="Design system"
                  >
                    <Palette className="w-3.5 h-3.5" />
                    {(() => { const ds = designSystems.find(d => d.id === selectedDesignSystemId); return ds ? ds.name : 'Design system' })()}
                  </button>
                  <Select value={selectedModel || 'default'} onValueChange={(v) => setSelectedModel(v === 'default' ? '' : v)}>
                    <SelectTrigger className="w-44 lg:w-52 h-9 bg-gradient-to-r from-emerald-500/[0.08] to-teal-500/[0.06] border border-emerald-500/20 rounded-lg text-[13px] text-emerald-100/80 focus:ring-0 focus:border-emerald-400/30 hover:from-emerald-500/[0.12] hover:to-teal-500/[0.10] transition-all" title="AI model for this build">
                      <SelectValue />
                    </SelectTrigger>
                    {/* popper mode: item-aligned's scroll management snaps long lists back to the top */}
                    <SelectContent position="popper" className="bg-elevated border-line-2 rounded-lg max-h-72">
                      <SelectItem value="default">Default model</SelectItem>
                      {availableModels.map(m => (
                        <SelectItem key={m.model_name} value={m.model_name}>
                          {m.model_name} · {m.rate_multiplier}x
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Select value={buildSettings.effort || 'default'} onValueChange={(v) => setBuildSettings(b => ({ ...b, effort: v === 'default' ? '' : v }))}>
                    <SelectTrigger className="w-32 lg:w-40 h-9 bg-gradient-to-r from-sky-500/[0.08] to-indigo-500/[0.06] border border-sky-500/20 rounded-lg text-[13px] text-sky-100/80 focus:ring-0 focus:border-sky-400/30 hover:from-sky-500/[0.12] hover:to-indigo-500/[0.10] transition-all" title="Reasoning effort for this build">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent position="popper" className="bg-elevated border-line-2 rounded-lg">
                      <SelectItem value="default">{EFFORT_LABELS['']}</SelectItem>
                      {settingsOptions.effort_levels.map(e => (
                        <SelectItem key={e} value={e}>{EFFORT_LABELS[e] ?? e}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="flex items-center gap-2 lg:gap-3">
                  <Button onClick={handleBuildClick} disabled={!prompt.trim()} className="h-9 px-5 rounded-lg bg-fg-solid text-background hover:opacity-90 text-[13px] font-medium disabled:opacity-30 btn-shine">
                    Build<ChevronRight className="w-3.5 h-3.5 ml-1" />
                  </Button>
                </div>
              </div>
            </motion.div>
          )}

          {/* Upload Mode */}
          {buildMode === 'spec' && (
            <motion.div key="spec" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -12 }} transition={{ duration: 0.25 }} className="flex-1 flex flex-col min-h-[200px] gap-4">
              <input type="file" ref={fileInputRef} onChange={handleFileUpload} accept=".txt,.md" className="hidden" />
              <div className="flex-1 min-h-0">
                {!specContent ? (
                  <button 
                    onClick={() => fileInputRef.current?.click()} 
                    onDragOver={(e) => { e.preventDefault(); setIsDragOver(true) }}
                    onDragLeave={() => setIsDragOver(false)}
                    onDrop={handleFileDrop}
                    className={`w-full h-full border border-dashed rounded-xl flex flex-col items-center justify-center gap-4 transition-all group ${
                      isDragOver 
                        ? 'border-violet-500/50 bg-violet-500/[0.06]' 
                        : 'border-line-2 hover:border-violet-500/30 hover:bg-violet-500/[0.02]'
                    }`}
                  >
                    <div className="w-14 h-14 rounded-2xl bg-surface-1 border border-line-2 flex items-center justify-center group-hover:border-violet-500/20 group-hover:bg-violet-500/[0.06] transition-colors">
                      <Upload className="w-6 h-6 text-fg-30 group-hover:text-violet-400 transition-colors" />
                    </div>
                    <div className="text-center">
                      <p className="text-[14px] text-fg-70 font-medium">Drop a spec file or click to browse</p>
                      <p className="text-[12px] text-fg-45 mt-1">Supports .txt and .md files</p>
                    </div>
                  </button>
                ) : (
                  <div className="relative h-full textarea-glow rounded-xl">
                    <Textarea value={specContent} onChange={(e) => setSpecContent(e.target.value)} className="w-full h-full bg-gradient-to-b from-surface-1 to-surface-1 border-line-2 rounded-xl text-[14px] font-mono text-fg-90 resize-none focus:border-violet-500/30 focus:ring-0 p-5 leading-relaxed" />
                    <button 
                      onClick={() => setSpecContent('')}
                      className="absolute top-3 right-3 p-1.5 rounded-md bg-surface-3 hover:bg-surface-5 text-fg-50 hover:text-fg transition-colors"
                      title="Clear spec"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>
                )}
              </div>
              {/* Toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-3 flex-shrink-0">
                <div className="flex items-center gap-2 lg:gap-3">
                  <div className="flex items-center gap-1" data-tour="component-lib">
                    <Select value={componentLib} onValueChange={setComponentLib}>
                      <SelectTrigger className="w-44 lg:w-48 h-9 bg-gradient-to-r from-cyan-500/[0.08] to-blue-500/[0.06] border border-cyan-500/20 rounded-lg text-[13px] text-cyan-100/80 focus:ring-0 focus:border-cyan-400/30 hover:from-cyan-500/[0.12] hover:to-blue-500/[0.10] transition-all">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent className="bg-elevated border-line-2 rounded-lg">
                        <SelectItem value="cloudscape">Cloudscape</SelectItem>
                        <SelectItem value="shadcn">ShadCN</SelectItem>
                        <SelectItem value="mui">Material UI</SelectItem>
                        <SelectItem value="chakra">Chakra UI</SelectItem>
                        <SelectItem value="antd">Ant Design</SelectItem>
                      </SelectContent>
                    </Select>
                    <button onClick={() => setShowComponentPreview(true)} className="h-9 w-9 flex items-center justify-center bg-gradient-to-br from-violet-500/10 to-fuchsia-500/10 border border-violet-500/20 rounded-lg text-violet-400/70 hover:text-violet-300 hover:border-violet-500/30 hover:from-violet-500/15 hover:to-fuchsia-500/15 transition-all" title="Preview components">
                      <Palette className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <button
                    onClick={() => setShowDesignSystems(true)}
                    data-tour="design-system"
                    className={`h-9 px-3 flex items-center gap-1.5 rounded-lg text-[13px] transition-all ${selectedDesignSystemId ? 'bg-gradient-to-r from-violet-500/15 to-fuchsia-500/10 border border-violet-400/30 text-violet-200' : 'bg-gradient-to-r from-violet-500/[0.06] to-fuchsia-500/[0.04] border border-violet-500/15 text-violet-200/60 hover:text-violet-200/90 hover:border-violet-500/25'}`}
                    title="Design system"
                  >
                    <Palette className="w-3.5 h-3.5" />
                    {(() => { const ds = designSystems.find(d => d.id === selectedDesignSystemId); return ds ? ds.name : 'Design system' })()}
                  </button>
                  <Select value={selectedModel || 'default'} onValueChange={(v) => setSelectedModel(v === 'default' ? '' : v)}>
                    <SelectTrigger className="w-44 lg:w-52 h-9 bg-gradient-to-r from-emerald-500/[0.08] to-teal-500/[0.06] border border-emerald-500/20 rounded-lg text-[13px] text-emerald-100/80 focus:ring-0 focus:border-emerald-400/30 hover:from-emerald-500/[0.12] hover:to-teal-500/[0.10] transition-all" title="AI model for this build">
                      <SelectValue />
                    </SelectTrigger>
                    {/* popper mode: item-aligned's scroll management snaps long lists back to the top */}
                    <SelectContent position="popper" className="bg-elevated border-line-2 rounded-lg max-h-72">
                      <SelectItem value="default">Default model</SelectItem>
                      {availableModels.map(m => (
                        <SelectItem key={m.model_name} value={m.model_name}>
                          {m.model_name} · {m.rate_multiplier}x
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <Select value={buildSettings.effort || 'default'} onValueChange={(v) => setBuildSettings(b => ({ ...b, effort: v === 'default' ? '' : v }))}>
                    <SelectTrigger className="w-32 lg:w-40 h-9 bg-gradient-to-r from-sky-500/[0.08] to-indigo-500/[0.06] border border-sky-500/20 rounded-lg text-[13px] text-sky-100/80 focus:ring-0 focus:border-sky-400/30 hover:from-sky-500/[0.12] hover:to-indigo-500/[0.10] transition-all" title="Reasoning effort for this build">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent position="popper" className="bg-elevated border-line-2 rounded-lg">
                      <SelectItem value="default">{EFFORT_LABELS['']}</SelectItem>
                      {settingsOptions.effort_levels.map(e => (
                        <SelectItem key={e} value={e}>{EFFORT_LABELS[e] ?? e}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="flex items-center gap-2 lg:gap-3">
                  <Button onClick={handleBuildClick} disabled={!specContent.trim()} className="h-9 px-5 rounded-lg bg-fg-solid text-background hover:opacity-90 text-[13px] font-medium disabled:opacity-30 btn-shine">
                    Build<ChevronRight className="w-3.5 h-3.5 ml-1" />
                  </Button>
                </div>
              </div>
            </motion.div>
          )}

          {/* Discover Mode */}
          {buildMode === 'backwards' && (
            <motion.div key="backwards" initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -12 }} transition={{ duration: 0.25 }} className="flex-1 flex flex-col min-h-[200px] bg-gradient-to-b from-surface-1 to-transparent border border-line-2 rounded-xl overflow-hidden glass">
              <div className="flex-1 min-h-0 overflow-y-auto p-5 space-y-4 custom-scrollbar">
                {messages.map((msg, i) => (
                  <div key={i} className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'} gap-3 msg-enter`}>
                    {msg.role === 'assistant' && (
                      <div className="w-8 h-8 rounded-full bg-gradient-to-br from-violet-500 to-fuchsia-500 flex items-center justify-center flex-shrink-0">
                        <Sparkles className="w-4 h-4 text-fg" />
                      </div>
                    )}
                    <div className={`max-w-[80%] xl:max-w-[70%] ${
                      msg.role === 'user' 
                        ? 'bg-gradient-to-r from-violet-600 to-violet-500 text-white shadow-lg shadow-violet-500/20' 
                        : 'bg-surface-2 text-fg-90 border border-line-2'
                    } rounded-2xl ${msg.role === 'user' ? 'rounded-br-sm' : 'rounded-bl-sm'} px-4 py-3`}>
                      {msg.role === 'assistant' ? (
                        <div className="prose prose-sm prose-invert max-w-none text-[14px] leading-relaxed">
                          <Suspense fallback={<div className="text-xs text-fg-40">Loading…</div>}><Markdown>{msg.content}</Markdown></Suspense>
                        </div>
                      ) : (
                        <p className="text-[14px] leading-relaxed whitespace-pre-wrap">{msg.content}</p>
                      )}
                    </div>
                  </div>
                ))}
                {streamingContent && (
                  <div className="flex justify-start gap-3">
                    <div className="w-8 h-8 rounded-full bg-gradient-to-br from-violet-500 to-fuchsia-500 flex items-center justify-center flex-shrink-0 animate-pulse">
                      <Sparkles className="w-4 h-4 text-fg" />
                    </div>
                    <div className="max-w-[80%] xl:max-w-[70%] bg-surface-2 text-fg-90 border border-line-2 rounded-2xl rounded-bl-sm px-4 py-3">
                      <div className="prose prose-sm prose-invert max-w-none text-[14px] leading-relaxed">
                        <Suspense fallback={<div className="text-xs text-fg-40">Loading…</div>}><Markdown>{streamingContent}</Markdown></Suspense>
                        <span className="inline-block w-2 h-4 bg-violet-400 rounded-sm animate-pulse ml-0.5 align-middle" />
                      </div>
                    </div>
                  </div>
                )}
                {chatLoading && !streamingContent && (
                  <div className="flex justify-start gap-3">
                    <div className="w-8 h-8 rounded-full bg-gradient-to-br from-violet-500 to-fuchsia-500 flex items-center justify-center flex-shrink-0">
                      <Sparkles className="w-4 h-4 text-fg" />
                    </div>
                    <div className="bg-surface-2 border border-line-2 rounded-2xl rounded-bl-sm px-4 py-3">
                      <div className="flex gap-1">
                        <span className="w-2 h-2 bg-violet-400 rounded-full animate-bounce" />
                        <span className="w-2 h-2 bg-violet-400 rounded-full animate-bounce" style={{ animationDelay: '150ms' }} />
                        <span className="w-2 h-2 bg-violet-400 rounded-full animate-bounce" style={{ animationDelay: '300ms' }} />
                      </div>
                    </div>
                  </div>
                )}
                <div ref={messagesEndRef} />
              </div>
              <div className="border-t border-line-2 p-4 flex gap-3">
                <Textarea value={chatInput} onChange={(e) => setChatInput(e.target.value)} placeholder="Type here..." className="bg-surface-1 border-line-2 rounded-lg text-[14px] text-fg placeholder:text-fg-45 focus:border-line-3 focus:ring-0 min-h-[44px] max-h-[120px] resize-none py-2.5" rows={1} onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendChatMessage() } }} />
                <Button onClick={sendChatMessage} disabled={chatLoading || !chatInput.trim()} size="icon" className="h-11 w-11 rounded-lg bg-violet-500 hover:bg-violet-400 disabled:opacity-30">
                  <Send className="w-4 h-4" />
                </Button>
              </div>
            </motion.div>
          )}

          </AnimatePresence>
        </>
        )}
        </div>
      </main>

      {/* Command Palette */}
      <CommandPalette
        isOpen={showCommandPalette}
        onClose={() => setShowCommandPalette(false)}
        projectsList={projectsList}
        openProject={openProject}
      />


      {/* Import Project Modal. Rendered only while open so closing unmounts the
          form instantly and closeImportModal's state reset never shows through
          a fade-out. Close paths: X and Escape (both closeImportModal), or a
          successful import. A backdrop click is not a dismissal, as before:
          it would discard a typed path or a finished analysis. */}
      {showImportModal && (
        <Dialog open onOpenChange={open => { if (!open) closeImportModal() }}>
          <DialogContent
            showCloseButton={false}
            overlayClassName="bg-scrim backdrop-blur-sm"
            className="bg-elevated text-fg border-line-2 rounded-2xl w-full max-w-lg sm:max-w-lg p-6 gap-0 space-y-5 shadow-none block"
            onPointerDownOutside={e => e.preventDefault()}
            aria-describedby={undefined}
          >
            <DialogHeader className="flex-row items-center justify-between gap-0 text-left">
              <DialogTitle className="text-lg font-semibold text-fg leading-normal">Import Existing Project</DialogTitle>
              <button onClick={closeImportModal} className="text-fg-40 hover:text-fg-70" aria-label="Close">
                <X className="w-5 h-5" />
              </button>
            </DialogHeader>

            {/* Path Input (for web) or Display (for Electron) */}
            <div className="space-y-2">
              <label className="text-sm text-fg-60">Project Path</label>
              {window.noCodeFrontendBuilder?.isElectron ? (
                <div className="flex gap-2">
                  <div className="flex-1 px-3 py-2 bg-surface-1 border border-line-2 rounded-lg text-fg-80 text-sm truncate">
                    {importPath || 'No folder selected'}
                  </div>
                  <Button 
                    onClick={async () => {
                      const path = await window.noCodeFrontendBuilder?.selectFolder()
                      if (path) {
                        setImportPath(path)
                        analyzeProject(path)
                      }
                    }}
                    variant="outline"
                    className="border-line-3 text-fg-70 hover:bg-surface-3"
                  >
                    Browse
                  </Button>
                </div>
              ) : (
                <div className="flex gap-2">
                  <Input
                    value={importPath}
                    onChange={(e) => setImportPath(e.target.value)}
                    placeholder="/path/to/your/project"
                    className="bg-surface-1 border-line-2 text-fg placeholder:text-fg-30"
                  />
                  <Button 
                    onClick={() => analyzeProject(importPath)}
                    disabled={!importPath.trim() || importAnalyzing}
                    className="bg-violet-600 hover:bg-violet-700 disabled:opacity-30"
                  >
                    {importAnalyzing ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Analyze'}
                  </Button>
                </div>
              )}
            </div>

            {/* What import supports, before the user commits to a folder. */}
            <div className="p-3 bg-surface-1 border border-line-2 rounded-lg text-xs text-fg-60 space-y-1.5" data-testid="import-prereqs">
              <p className="text-fg-70 font-medium">Before you import</p>
              <ul className="list-disc pl-4 space-y-1">
                <li>Import only projects you trust. Analysis sends project content to Kiro, and installs, previews and Kiro&apos;s commands run with your user account&apos;s access.</li>
                <li>Choose a frontend app folder with a <code>package.json</code> and a dev or start script. HTML-only folders are not supported.</li>
                <li>Its dev server must start from an npm, pnpm, yarn or bun script.</li>
                <li>The element inspector, inline text editing, the accessibility score and runtime error capture work only in projects created here.</li>
                <li>Linking edits your original folder and adds the app&apos;s own folders to it. Copy leaves the original untouched.</li>
              </ul>
            </div>

            {/* Analysis Status */}
            {importAnalyzing && (
              <div className="flex items-center gap-3 p-4 bg-violet-500/10 border border-violet-500/20 rounded-lg">
                <Loader2 className="w-5 h-5 text-violet-400 animate-spin" />
                <div>
                  <p className="text-sm text-fg-80">Kiro is analyzing the project...</p>
                  <p className="text-xs text-fg-50">This may take a moment</p>
                </div>
              </div>
            )}

            {/* Error */}
            {importError && (
              <div className="p-4 bg-red-500/10 border border-red-500/20 rounded-lg">
                <p className="text-sm text-red-400">{importError}</p>
              </div>
            )}

            {/* Analysis Results */}
            {importConfig && !importAnalyzing && (
              <div className="space-y-4">
                <div className="p-4 bg-surface-1 border border-line-2 rounded-lg space-y-3">
                  <div className="flex items-center gap-2">
                    <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-violet-500 to-fuchsia-500 flex items-center justify-center">
                      <FileCode className="w-4 h-4 text-fg" />
                    </div>
                    <div>
                      <p className="text-sm font-medium text-fg">{importConfig.name}</p>
                      <p className="text-xs text-fg-50">{importConfig.type} • {importConfig.framework} • {importConfig.language}</p>
                    </div>
                  </div>
                  
                  <p className="text-sm text-fg-70">{importConfig.description}</p>
                  
                  <div className="grid grid-cols-2 gap-2 text-xs">
                    <div className="p-2 bg-surface-1 rounded">
                      <span className="text-fg-40">Dev Command:</span>
                      <span className="text-fg-80 ml-1">{importConfig.dev_command}</span>
                    </div>
                    <div className="p-2 bg-surface-1 rounded">
                      <span className="text-fg-40">Port:</span>
                      <span className="text-fg-80 ml-1">{importConfig.default_port}</span>
                    </div>
                  </div>

                  {importConfig.main_files.length > 0 && (
                    <div className="text-xs">
                      <span className="text-fg-40">Main Files: </span>
                      <span className="text-fg-60">{importConfig.main_files.slice(0, 3).join(', ')}</span>
                    </div>
                  )}

                  {importConfig.notes && (
                    <div className="p-2 bg-amber-500/10 border border-amber-500/20 rounded text-xs text-amber-400">
                      ⚠️ {importConfig.notes}
                    </div>
                  )}
                </div>

                {/* Import Options */}
                <div className="flex items-center gap-3">
                  <label className="flex items-center gap-2 text-sm text-fg-70 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={importCopyMode}
                      onChange={(e) => setImportCopyMode(e.target.checked)}
                      className="rounded border-line-3 bg-surface-3 text-violet-500 focus:ring-violet-500"
                    />
                    Copy project files (instead of linking to the original)
                  </label>
                </div>

                <Button 
                  onClick={importProject}
                  className="w-full bg-violet-600 hover:bg-violet-700 text-white"
                >
                  Import & Open Project
                </Button>
              </div>
            )}
          </DialogContent>
        </Dialog>
      )}

      {/* Component Library Preview Modal. Rendered only while open so the
          preview iframe mounts once per opening and is torn down instantly
          on close, exactly as before. Close paths: X and Escape (Escape is
          handled by the dialog itself). A backdrop click is not a
          dismissal, as before. */}
      {showComponentPreview && (
        <Dialog open onOpenChange={open => { if (!open) setShowComponentPreview(false) }}>
          <DialogContent
            showCloseButton={false}
            overlayClassName="bg-scrim backdrop-blur-sm"
            className="bg-elevated text-fg border-line-2 rounded-2xl w-[calc(100%-4rem)] max-w-5xl sm:max-w-5xl h-[80vh] flex flex-col gap-0 p-0 overflow-hidden shadow-2xl shadow-violet-500/10"
            onPointerDownOutside={e => e.preventDefault()}
            aria-describedby={undefined}
          >
            <DialogHeader className="relative flex-row items-center justify-between gap-0 text-left p-4 border-b border-line-2 bg-gradient-to-r from-violet-500/[0.08] via-fuchsia-500/[0.06] to-transparent">
              <div className="flex items-center gap-3">
                <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-violet-500 to-fuchsia-500 flex items-center justify-center shadow-lg shadow-violet-500/25">
                  <Palette className="w-4 h-4 text-fg" />
                </div>
                <DialogTitle className="text-lg font-semibold leading-normal bg-gradient-to-r from-fg to-fg-70 bg-clip-text text-transparent">Component Library Preview</DialogTitle>
              </div>
              <div className="flex items-center gap-2">
                <div className="flex items-center h-9 bg-surface-2 border border-line-2 rounded-full overflow-hidden">
                  <button
                    onClick={() => setPreviewTheme('light')}
                    className={`flex items-center gap-1.5 px-3.5 h-full text-[13px] rounded-full transition-all ${previewTheme === 'light' ? 'bg-gradient-to-r from-amber-400/20 to-orange-400/20 text-amber-300' : 'text-fg-40 hover:text-fg-60'}`}
                  >
                    <Sun className="w-3.5 h-3.5" />
                    Light
                  </button>
                  <button
                    onClick={() => setPreviewTheme('dark')}
                    className={`flex items-center gap-1.5 px-3.5 h-full text-[13px] rounded-full transition-all ${previewTheme === 'dark' ? 'bg-gradient-to-r from-indigo-400/20 to-violet-400/20 text-indigo-300' : 'text-fg-40 hover:text-fg-60'}`}
                  >
                    <Moon className="w-3.5 h-3.5" />
                    Dark
                  </button>
                </div>
                <Select value={componentLib} onValueChange={setComponentLib}>
                  <SelectTrigger className="w-40 h-9 bg-surface-1 border-line-2 rounded-lg text-[14px] text-fg-70 focus:ring-0 focus:border-line-3">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent className="bg-elevated border-line-2 rounded-lg">
                    <SelectItem value="cloudscape">Cloudscape</SelectItem>
                    <SelectItem value="shadcn">ShadCN</SelectItem>
                    <SelectItem value="mui">Material UI</SelectItem>
                    <SelectItem value="chakra">Chakra UI</SelectItem>
                    <SelectItem value="antd">Ant Design</SelectItem>
                  </SelectContent>
                </Select>
                <button 
                  onClick={() => setShowComponentPreview(false)} 
                  className="p-2 text-fg-40 hover:text-fg-70 hover:bg-surface-3 rounded-lg transition-colors"
                  aria-label="Close"
                >
                  <X className="w-5 h-5" />
                </button>
              </div>
            </DialogHeader>
            <div className="flex-1 overflow-hidden">
              <iframe 
                src={`./component-previews/${componentLib}.html?theme=${previewTheme}`}
                className="w-full h-full border-0"
                title={`${componentLib} component preview`}
              />
            </div>
          </DialogContent>
        </Dialog>
      )}

      {/* Onboarding Tour — shown after the disclaimer is accepted */}
      {showTour && disclaimerAccepted && <Tour onComplete={endTour} />}

      {/* Help button to restart tour */}
      <button
        onClick={resetTour}
        className="fixed bottom-4 right-4 p-3 bg-surface-2 hover:bg-surface-3 border border-line-2 rounded-full text-fg-50 hover:text-fg-70 transition-colors z-40"
        title="Show tour"
      >
        <HelpCircle className="w-5 h-5" />
      </button>
      
      {/* Debug logs download button (only show in debug mode). Electron drops
          a failed <a download> navigation without any message, so this goes
          through the same fetch-and-save path as the ZIP export and can show
          the backend's error. */}
      {debugMode && (
        <div className="fixed bottom-4 right-16 z-40 flex items-center gap-2">
          {debugLogsError && (
            <div role="alert" className="text-[12px] text-red-300 bg-surface-2 border border-red-500/30 rounded-lg px-3 py-1.5 max-w-xs">
              Could not download logs: {debugLogsError}
            </div>
          )}
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                onClick={downloadDebugLogs}
                disabled={debugLogsDownloading}
                className="p-3 bg-amber-500/20 hover:bg-amber-500/30 border border-amber-500/30 rounded-full text-amber-400 hover:text-amber-300 transition-colors disabled:opacity-60"
                aria-label="Download debug logs"
              >
                {debugLogsDownloading ? <Loader2 className="w-5 h-5 animate-spin" /> : <Download className="w-5 h-5" />}
              </button>
            </TooltipTrigger>
            <TooltipContent side="top" className="bg-elevated border-line-2 text-fg text-xs max-w-[260px]">
              Download the app&apos;s log file to attach when you report a problem. It includes project names, file paths and the start of your chat requests, so check it before you share it.
            </TooltipContent>
          </Tooltip>
        </div>
      )}
    </div>
    </div>

    </>
  )
}

export default App
