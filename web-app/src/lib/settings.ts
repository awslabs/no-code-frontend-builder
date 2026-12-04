// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Settings shared by the build screen, the settings dialog and the chat-mode
 * model/effort switcher. Mirrors backend/settings_service.py.
 *
 * App-level defaults are inherited by new projects; each project then owns
 * its own copy so changing the defaults never alters an existing project.
 */

import type { BuilderTheme } from './builderTheme'
import { api } from './api.ts'

export type ToolTrust = 'files_and_shell' | 'all_tools'
export type ComponentLib = 'cloudscape' | 'shadcn' | 'mui' | 'chakra' | 'antd'
export type ThemeMode = 'dark' | 'light'
export type { BuilderTheme }

export interface BrandColors {
  primary: string
  secondary: string
  accent: string
}

export interface Settings {
  version: number
  /** '' = kiro-cli's configured default model */
  model: string
  /** '' = kiro-cli's configured default effort */
  effort: string
  /** '' = kiro-cli's configured default agent */
  agent: string
  tool_trust: ToolTrust
  reflection: { enabled: boolean; max_iterations: number }
  component_lib: ComponentLib
  theme_mode: ThemeMode
  /** The builder window's own appearance; independent of theme_mode (the generated app's). */
  builder_theme: BuilderTheme
  /** null = no brand palette known (legacy/imported projects) */
  brand_colors: BrandColors | null
  design_system: string
}

export interface SettingsOptions {
  effort_levels: string[]
  tool_trust_presets: { id: ToolTrust; label: string; description: string; experimental?: boolean }[]
  component_libs: ComponentLib[]
  theme_modes: ThemeMode[]
  builder_themes: BuilderTheme[]
  max_reflection_iterations: number
}

export interface AppSettings extends Settings {
  generation_engine: 'v2' | 'v3'
}

export interface KiroModel {
  model_name: string
  model_id: string
  description: string
  rate_multiplier: number
}

export interface KiroAgent {
  name: string
  scope: 'Global' | 'Workspace'
  description: string
  default: boolean
}

export const DEFAULT_BRAND_COLORS: BrandColors = {
  primary: '#8b5cf6',
  secondary: '#ec4899',
  accent: '#06b6d4',
}

export const DEFAULT_SETTINGS: Settings = {
  version: 1,
  model: '',
  effort: '',
  agent: '',
  tool_trust: 'files_and_shell',
  reflection: { enabled: true, max_iterations: 3 },
  component_lib: 'cloudscape',
  theme_mode: 'dark',
  builder_theme: 'system',
  brand_colors: DEFAULT_BRAND_COLORS,
  design_system: '',
}

export const DEFAULT_SETTINGS_OPTIONS: SettingsOptions = {
  effort_levels: ['low', 'medium', 'high', 'xhigh', 'max'],
  tool_trust_presets: [
    { id: 'files_and_shell', label: 'Files and shell only (default)', description: "Kiro edits this project's files and runs commands, such as npm, without asking. Commands are not limited to this folder. MCP servers and web search are off." },
    { id: 'all_tools', label: 'All tools (experimental)', experimental: true, description: "Also lets Kiro use your MCP servers and web search without asking. Kiro's agent settings scope its file tools to this project, but on Kiro CLI 3.x they may not stay inside it." },
  ],
  component_libs: ['cloudscape', 'shadcn', 'mui', 'chakra', 'antd'],
  theme_modes: ['dark', 'light'],
  builder_themes: ['dark', 'light', 'system'],
  max_reflection_iterations: 5,
}

export const COMPONENT_LIB_LABELS: Record<ComponentLib, string> = {
  cloudscape: 'Cloudscape',
  shadcn: 'ShadCN',
  mui: 'Material UI',
  chakra: 'Chakra UI',
  antd: 'Ant Design',
}

export const EFFORT_LABELS: Record<string, string> = {
  '': 'Default effort',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  xhigh: 'Extra high',
  max: 'Max',
}

/** Fields a project inherits from app defaults but that the build screen
 *  edits directly (they were per-build inputs before settings existed). */
export type BuildSettings = Pick<Settings, 'model' | 'effort' | 'agent' | 'tool_trust' | 'reflection'>

export function pickBuildSettings(s: Settings): BuildSettings {
  return { model: s.model, effort: s.effort, agent: s.agent, tool_trust: s.tool_trust, reflection: s.reflection }
}

/** The fields of `next` that differ from `base`, the settings a dialog was
 *  opened with. The project dialog saves only these, so a tool trust or agent
 *  it showed from an earlier read (the folder since replaced outside the
 *  app) is never written back as a new grant unless the user picks it. */
export function changedSettings(base: Settings, next: Settings): Partial<Settings> {
  const changed: Record<string, unknown> = {}
  for (const key of Object.keys(DEFAULT_SETTINGS) as (keyof Settings)[]) {
    if (JSON.stringify(next[key]) !== JSON.stringify(base[key])) changed[key] = next[key]
  }
  return changed as Partial<Settings>
}

/** Project settings as the backend returns them, with an opaque token for
 *  the directory they were read from (null when its identity is unknown). */
export interface ProjectSettings {
  settings: Settings
  directory_token: string | null
}

/** A project settings save: changed fields, plus the directory token when
 *  it chooses the tool trust or agent. */
export type ProjectSettingsPatch = Partial<Settings> & { directory_token?: string }

/** What the project dialog saves: the fields the user changed (see
 *  changedSettings) and, when the tool trust or agent is among them, the
 *  directory token of the read the dialog showed. The backend grants a trust
 *  or agent choice only to that directory and refuses it (409) without the
 *  token or once another folder is at the project's path. */
export function projectSettingsPatch(opened: Settings, next: Settings, directoryToken: string | null): ProjectSettingsPatch {
  const patch: ProjectSettingsPatch = changedSettings(opened, next)
  if (directoryToken && ('tool_trust' in patch || 'agent' in patch)) patch.directory_token = directoryToken
  return patch
}

// The HTTP calls live in lib/api.ts; these keep the signatures callers use.
// Every one of them throws an ApiError with the body's `error` (or
// `HTTP <status>`) on a non-2xx, and reads a non-JSON body as `{}`.

export function fetchAppSettings(apiUrl: string): Promise<{ settings: AppSettings; options: SettingsOptions }> {
  return api.settings.getApp(apiUrl)
}

export function saveAppSettings(apiUrl: string, patch: Partial<AppSettings>): Promise<AppSettings> {
  return api.settings.saveApp(apiUrl, patch)
}

export function fetchProjectSettings(apiUrl: string, projectId: string): Promise<ProjectSettings> {
  return api.settings.getProject(apiUrl, projectId)
}

export function saveProjectSettings(apiUrl: string, projectId: string, patch: ProjectSettingsPatch): Promise<ProjectSettings> {
  return api.settings.saveProject(apiUrl, projectId, patch)
}

export function fetchAgents(apiUrl: string): Promise<KiroAgent[]> {
  return api.kiro.agents(apiUrl)
}

// ---------------------------------------------------------------------------
// Design systems
// ---------------------------------------------------------------------------

export type DesignSystemFont = 'system' | 'humanist' | 'geometric' | 'serif' | 'mono'
export type DesignSystemRadius = 'none' | 'sm' | 'md' | 'lg' | 'full'
export type DesignSystemDensity = 'compact' | 'comfortable' | 'spacious'

export interface DesignSystemNeutrals {
  background?: string
  surface?: string
  text?: string
}

// A design system has no component library: the library belongs to the
// project and app settings and the composer. The backend ignores a
// component_lib that an earlier version wrote or sent.
export interface DesignSystem {
  id: string
  name: string
  description: string
  theme_mode: ThemeMode
  brand_colors: BrandColors
  neutrals: DesignSystemNeutrals | null
  font: DesignSystemFont
  radius: DesignSystemRadius
  density: DesignSystemDensity
  notes: string
  created_at?: string
  updated_at?: string
}

export interface DesignSystemOptions {
  fonts: { id: DesignSystemFont; stack: string }[]
  radius_levels: DesignSystemRadius[]
  density_levels: DesignSystemDensity[]
}

export type DesignSystemInput = Partial<Omit<DesignSystem, 'id' | 'created_at' | 'updated_at'>>

/**
 * What selecting a design system changes on the build screen: its color mode
 * and brand colors. The component library is left as the user chose it, even
 * when the system's record still carries one from an earlier version.
 */
export function designSystemComposerValues(system: DesignSystem): { theme_mode: ThemeMode; brand_colors: BrandColors } {
  return { theme_mode: system.theme_mode, brand_colors: system.brand_colors }
}

export const FONT_LABELS: Record<DesignSystemFont, string> = {
  system: 'System default',
  humanist: 'Humanist sans',
  geometric: 'Geometric sans',
  serif: 'Serif',
  mono: 'Monospace',
}

export const DENSITY_LABELS: Record<DesignSystemDensity, string> = {
  compact: 'Compact',
  comfortable: 'Comfortable',
  spacious: 'Spacious',
}

export const RADIUS_LABELS: Record<DesignSystemRadius, string> = {
  none: 'Square', sm: 'Slight', md: 'Rounded', lg: 'Soft', full: 'Pill',
}

export function fetchDesignSystems(apiUrl: string): Promise<{ design_systems: DesignSystem[]; options: DesignSystemOptions }> {
  return api.designSystems.list(apiUrl)
}

export function createDesignSystem(apiUrl: string, body: DesignSystemInput): Promise<DesignSystem> {
  return api.designSystems.create(apiUrl, body)
}

export function updateDesignSystem(apiUrl: string, id: string, body: DesignSystemInput): Promise<DesignSystem> {
  return api.designSystems.update(apiUrl, id, body)
}

export function deleteDesignSystem(apiUrl: string, id: string): Promise<void> {
  return api.designSystems.delete(apiUrl, id)
}

export function saveProjectAsDesignSystem(apiUrl: string, projectId: string, body: DesignSystemInput): Promise<DesignSystem> {
  return api.designSystems.saveFromProject(apiUrl, projectId, body)
}
