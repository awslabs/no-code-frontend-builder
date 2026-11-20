// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Shared application types, lifted verbatim from App.tsx so components and
// tests can import them without pulling in the whole App module.

export type BuildMode = 'freeflow' | 'spec' | 'backwards'
export type Message = { role: 'user' | 'assistant'; content: string }
export type AppView = 'home' | 'building' | 'importing'
export type BuildPhase = 'naming' | 'setup' | 'starting' | 'building' | 'ready' | 'error'
export type Viewport = 'desktop' | 'tablet' | 'mobile'
export type DeviceFrame = 'none' | 'iphone15' | 'galaxy-s24' | 'macbook'
export type VersionKind = 'build' | 'edit' | 'failed' | 'rewind' | 'data' | 'external'
export type Version = {
  timestamp: string
  version: number
  kind: VersionKind
  message: string
  created_at: string
  files_modified: string[]
  summary: string | null
  rewind_of: number | null
  is_current: boolean
}

// Project config from Kiro analysis
export type ProjectConfig = {
  type: string
  framework: string
  language: string
  dev_command: string
  dev_cwd: string
  port_arg: string | null
  default_port: number
  main_files: string[]
  install_commands: { cmd: string; cwd: string }[]
  description: string
  notes: string | null
  source_path?: string
  name?: string
}

// Parsed `data:` payload from a backend server-sent-events stream. One loose
// shape covers every stream. Events come from `JSON.parse(...) as StreamEvent`,
// so this type is a trust cast, not a validation: the string fields are
// declared non-optional because handlers only touch them behind runtime
// guards (`if (data.error)`, `data.type === 'file_write'`, …) that TypeScript
// cannot carry into the setState closures where the values are used.
export type StreamEvent = {
  status?: string
  type?: string
  thread?: string
  done?: boolean
  config?: ProjectConfig
  version?: { version: number; kind?: string }
  // Present on a chat 'complete' event: false when the run changed no
  // project files, so no version was saved.
  changed?: boolean
  error: string
  hint: string
  text: string
  message: string
  answer: string
  // Present on file_write / file_edit / file_read events
  file: string
  // Present on the handoff 'complete' event: project-relative paths actually
  // written this run (HANDOFF.md is always present; steering/transcript are
  // best-effort, so a swallowed failure omits them here).
  files?: string[]
  // Present on preview_ready events
  url: string
  project_id: string
}

export type ChatHistoryEntry = {
  editLogs: {type: string, content: string}[]
  hasConversation: boolean
  lastUpdated: string
}
