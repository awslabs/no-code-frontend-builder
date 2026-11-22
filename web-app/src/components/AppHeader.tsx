// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { Loader2, ArrowLeft, Monitor, Tablet, Smartphone, RefreshCw, ExternalLink, Settings2, Sun, Moon, Laptop, SunMoon, PanelRightClose, PanelRightOpen } from 'lucide-react'
import type { BuilderTheme } from '@/lib/builderTheme'
import { previewFrames, type DeviceFrame } from '@/lib/previewFrames'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'

type AppView = 'home' | 'building' | 'importing'
type BuildPhase = 'naming' | 'setup' | 'starting' | 'building' | 'ready' | 'error'
const frameIcons = { phone: Smartphone, tablet: Tablet, laptop: Laptop }
const deviceOptions = [
  { value: 'none' as const, label: 'Full width', size: '', Icon: Monitor },
  ...previewFrames.map(({ frame, label, width, height }) => ({
    value: frame, label, size: `${width} × ${height}`, Icon: frameIcons[frame],
  })),
]

interface AppHeaderProps {
  appView: AppView
  buildPhase: BuildPhase
  projectName: string
  isMac: boolean
  // Navigation
  goHome: () => void
  goingHome: boolean
  // Device frame
  deviceFrame: DeviceFrame
  setDeviceFrame: (d: DeviceFrame) => void
  refreshPreview: () => void
  openInBrowser: () => void
  // Preview-only dark/light override (null = as generated). Hidden when the project is single-theme.
  themeOverride?: 'light' | 'dark' | null
  onToggleTheme?: () => void
  themeToggleAvailable?: boolean
  // Split view: a 390 px phone pane mirrors the main preview's navigation
  // Settings: app defaults on the home screen, project settings when a project is open
  onOpenSettings?: () => void
  /** The builder window's own appearance. Not the preview override (Sun/Moon
   *  mid-header) — that flips the preview iframe; this flips the builder. */
  builderTheme?: BuilderTheme
  onBuilderThemeChange?: (theme: BuilderTheme) => void
  // Current app version number (shown next to the project name when ready)
  currentVersion?: number | null
  // The chat panel beside the preview: hidden, the preview fills the window
  chatCollapsed?: boolean
  onToggleChat?: () => void
  // Branding
  iconSrc: string
}

export function AppHeader({
  appView,
  buildPhase,
  projectName,
  isMac,
  goHome,
  goingHome,
  deviceFrame,
  setDeviceFrame,
  refreshPreview,
  openInBrowser,
  themeOverride = null,
  onToggleTheme,
  themeToggleAvailable = false,
  onOpenSettings,
  builderTheme,
  onBuilderThemeChange,
  currentVersion,
  chatCollapsed = false,
  onToggleChat,
  iconSrc,
}: AppHeaderProps) {
  const isBuilding = appView === 'building'
  const shown = deviceOptions.find(o => o.value === deviceFrame) ?? deviceOptions[0]

  return (
    <div className="flex-shrink-0">
      <header
        className={`h-12 bg-elevated border-b border-line-2 flex items-center justify-between px-4 ${isMac ? 'pl-20' : ''}`}
        style={isMac ? { WebkitAppRegion: 'drag' } as React.CSSProperties : undefined}
      >
        {/* Left section */}
        <div className="flex items-center gap-3" style={{ WebkitAppRegion: 'no-drag' } as React.CSSProperties}>
          {isBuilding && (
            <button
              onClick={goHome}
              disabled={goingHome}
              className="flex items-center justify-center w-7 h-7 rounded-full bg-surface-3 border border-line-3 text-fg-80 hover:bg-surface-5 hover:text-fg transition-all duration-200 disabled:opacity-60"
              title="Back to Home"
            >
              {goingHome ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ArrowLeft className="w-3.5 h-3.5" />}
            </button>
          )}
          <div className="flex items-center gap-2.5">
            <img src={iconSrc} alt="No-Code Frontend Builder" className="w-7 h-7" />
            <span className="font-semibold text-[14px] text-fg">
              {isBuilding ? (projectName || 'New Project') : 'No-Code Frontend Builder'}
            </span>
            {isBuilding && buildPhase === 'ready' && currentVersion !== null && currentVersion !== undefined && (
              <span className="px-1.5 py-0.5 rounded-md bg-surface-2 text-[11px] font-mono text-fg-50" title="Current app version">
                v{currentVersion}
              </span>
            )}
          </div>
        </div>

        {/* Right section */}
        <div className="flex items-center gap-3" style={{ WebkitAppRegion: 'no-drag' } as React.CSSProperties}>
          {/* Preview controls — only in building/ready */}
          {isBuilding && buildPhase === 'ready' && (
            <>
              <button onClick={refreshPreview} className="p-1.5 rounded-lg text-fg-40 hover:text-emerald-400 hover:bg-emerald-500/10 transition-all duration-200" title="Refresh">
                <RefreshCw className="w-3.5 h-3.5" />
              </button>
              {onToggleTheme && themeToggleAvailable && (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      onClick={onToggleTheme}
                      aria-pressed={themeOverride !== null}
                      className={`p-1.5 rounded-lg transition-all duration-200 ${themeOverride ? 'text-amber-300 bg-amber-500/10' : 'text-fg-40 hover:text-fg-70 hover:bg-surface-2'}`}
                      data-tour="theme-override"
                    >
                      {themeOverride === 'dark' ? <Moon className="w-3.5 h-3.5" /> : <Sun className="w-3.5 h-3.5" />}
                    </button>
                  </TooltipTrigger>
                  <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs max-w-[220px]">
                    {themeOverride ? `Previewing in ${themeOverride} mode (preview only — click to reset)` : 'Preview in dark/light mode. Preview only; project settings are unchanged.'}
                  </TooltipContent>
                </Tooltip>
              )}
              <Select value={deviceFrame} onValueChange={value => {
                const option = deviceOptions.find(o => o.value === value)
                if (option) setDeviceFrame(option.value)
              }}>
                <SelectTrigger
                  aria-label="Device"
                  title="Choose a preview frame or return to full width"
                  className={`h-7 w-auto gap-1.5 rounded-lg border-0 px-2 text-xs focus:ring-0 transition-all duration-200 ${deviceFrame !== 'none' ? 'bg-violet-500/10 text-violet-300' : 'bg-transparent text-fg-40 hover:text-fg-70 hover:bg-surface-2'}`}
                >
                  <SelectValue>
                    <span className="inline-flex items-center gap-1.5">
                      <shown.Icon className="w-3.5 h-3.5" />
                      <span>{deviceFrame === 'none' ? 'Device' : shown.label}</span>
                    </span>
                  </SelectValue>
                </SelectTrigger>
                <SelectContent position="popper" className="bg-elevated border-line-2 rounded-lg min-w-[220px]">
                  {deviceOptions.map(o => (
                    <SelectItem key={o.value} value={o.value}>
                      <span className="inline-flex items-center gap-2">
                        <o.Icon className="w-3.5 h-3.5 text-fg-50" />
                        <span>{o.label}</span>
                        {o.size && <span className="text-fg-40 text-[11px]">{o.size}</span>}
                      </span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Tooltip>
                <TooltipTrigger asChild>
                  <button onClick={openInBrowser} className="p-1.5 rounded-lg text-fg-40 hover:text-blue-400 hover:bg-blue-500/10 transition-all duration-200">
                    <ExternalLink className="w-3.5 h-3.5" />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs max-w-[200px]">
                  Open in browser. Use this for apps with microphone or camera — they don't work in the preview.
                </TooltipContent>
              </Tooltip>
            </>
          )}
          {builderTheme && onBuilderThemeChange && (
            // Sits with the gear, away from the preview cluster, with a
            // different icon and a different accessible name from the preview
            // override so the two controls are never mistaken for each other.
            <Select value={builderTheme} onValueChange={v => onBuilderThemeChange(v as BuilderTheme)}>
              <Tooltip>
                <TooltipTrigger asChild>
                  <SelectTrigger
                    aria-label="Builder theme"
                    data-tour="builder-theme"
                    className="h-auto w-auto gap-1 border-0 bg-transparent p-1.5 shadow-none text-fg-40 hover:text-violet-300 hover:bg-violet-500/10 focus:ring-0 focus-visible:ring-2 focus-visible:ring-violet-400/50 [&>svg:last-child]:hidden"
                  >
                    <SunMoon className="w-3.5 h-3.5" aria-hidden="true" />
                  </SelectTrigger>
                </TooltipTrigger>
                <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs max-w-[220px]">
                  Builder appearance: dark, light, or follow system. Does not affect the preview.
                </TooltipContent>
              </Tooltip>
              <SelectContent position="popper" align="end" className="bg-elevated border-line-2 rounded-lg min-w-[10rem]">
                <SelectItem value="dark">Dark</SelectItem>
                <SelectItem value="light">Light</SelectItem>
                <SelectItem value="system">Follow system</SelectItem>
              </SelectContent>
            </Select>
          )}
          {onOpenSettings && (!isBuilding || buildPhase === 'ready') && (
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  onClick={onOpenSettings}
                  className="p-1.5 rounded-lg text-fg-40 hover:text-violet-300 hover:bg-violet-500/10 transition-all duration-200"
                  aria-label={isBuilding ? 'Project settings' : 'Default settings'}
                  data-tour="settings"
                >
                  <Settings2 className="w-3.5 h-3.5" />
                </button>
              </TooltipTrigger>
              <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs">
                {isBuilding ? 'Project settings (model, effort, agent, tool trust)' : 'Default settings for new projects'}
              </TooltipContent>
            </Tooltip>
          )}
          {onToggleChat && isBuilding && buildPhase === 'ready' && (
            <Tooltip>
              <TooltipTrigger asChild>
                <button
                  onClick={onToggleChat}
                  className="p-1.5 rounded-lg text-fg-40 hover:text-violet-300 hover:bg-violet-500/10 transition-all duration-200"
                  aria-label={chatCollapsed ? 'Show chat' : 'Hide chat'}
                  aria-expanded={!chatCollapsed}
                  aria-controls="chat-panel"
                >
                  {chatCollapsed ? <PanelRightOpen className="w-3.5 h-3.5" /> : <PanelRightClose className="w-3.5 h-3.5" />}
                </button>
              </TooltipTrigger>
              <TooltipContent side="bottom" className="bg-elevated border-line-2 text-fg text-xs">
                {chatCollapsed ? 'Show the chat' : 'Hide the chat so the preview fills the window'}
              </TooltipContent>
            </Tooltip>
          )}
        </div>
      </header>
    </div>
  )
}
