// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Typed client for the local Flask backend.
 *
 * Every function takes the API base URL as its first argument — the same
 * threading `lib/settings.ts` established and that components and hooks
 * already receive as `apiUrl`. The renderer never sets an auth header: the
 * Electron preload injects the per-launch token via onBeforeSendHeaders.
 *
 * The client is deliberately thin. It owns URL construction, JSON parsing and
 * the one error-normalisation path ({@link ApiError}, {@link errorMessage}),
 * and nothing else: no retries, timeouts, caching or abort handling that the
 * call sites do not already have. Three result shapes mirror the three ways
 * call sites read a response today, so migrating a site does not change which
 * failures throw, which are inspected, and which are ignored:
 *
 * - {@link JsonResult}: `fetch()` then `response.json()` regardless of status.
 *   A non-JSON body rejects, exactly as `response.json()` does.
 * - {@link OkResult}: `response.json()` only for a 2xx; a non-2xx carries no
 *   body (the site never parsed it).
 * - `Response`: streaming endpoints, which callers hand to readSseStream, and
 *   endpoints whose callers never read a body.
 *
 * Functions that throw do so with an {@link ApiError} carrying the status and
 * the parsed body, using the message text the migrated site already showed.
 */

import type { Version } from '../types/api.ts'
import type {
  DesignSystem, DesignSystemInput, DesignSystemOptions, KiroAgent, ProjectSettings, ProjectSettingsPatch,
  AppSettings, Settings, SettingsOptions,
} from './settings.ts'
import type { Starter, StarterSummary } from './starters.ts'

// 127.0.0.1, not `localhost`: Flask binds only IPv4 loopback, and `localhost`
// may resolve to [::1] first, where any local process could listen on 5050
// and receive the token-bearing requests.
export const API_URL = 'http://127.0.0.1:5050/api'

// ---------------------------------------------------------------------------
// Core
// ---------------------------------------------------------------------------

/** A non-2xx response from an endpoint whose callers treat that as a failure. */
export class ApiError extends Error {
  readonly status: number
  /** The parsed JSON body when there was one; `{}` when the body was not JSON. */
  readonly body: unknown

  constructor(message: string, status: number, body: unknown) {
    // `name` is left as 'Error' on purpose: the sites this replaces threw a
    // plain Error, and several callers stringify errors into log lines
    // (`${error}` → "Error: …"). Renaming would change that text.
    super(message)
    this.status = status
    this.body = body
  }
}

/** Backend error payload: every error response carries `error`, some add a hint. */
export type ErrorBody = { error?: string; hint?: string }

/**
 * The one place a backend error payload becomes user-facing text: the
 * payload's `error` field when present and truthy, otherwise the caller's
 * fallback. Tolerates a missing or non-object body.
 */
export function errorMessage(body: unknown, fallback: string): string {
  const error = (body as ErrorBody | null | undefined)?.error
  return error || fallback
}

/** `fetch()` then `response.json()` whatever the status. */
export type JsonResult<T> = { ok: boolean; status: number; statusText: string; data: T }

/** `response.json()` only for a 2xx response. */
export type OkResult<T> =
  | { ok: true; status: number; statusText: string; data: T }
  | { ok: false; status: number; statusText: string }

const JSON_HEADERS = { 'Content-Type': 'application/json' }

/** The single place a path is joined to the base URL. */
export function apiFetch(apiUrl: string, path: string, init?: RequestInit): Promise<Response> {
  return fetch(`${apiUrl}${path}`, init)
}

/** `response.json()` typed. Rejects on a non-JSON body, as the raw call did. */
export function readJson<T>(response: Response): Promise<T> {
  return response.json() as Promise<T>
}

/** `response.json().catch(() => ({}))`: the tolerant read sites use for error bodies. */
export function readJsonOrEmpty<T extends object>(response: Response): Promise<Partial<T>> {
  return response.json().catch(() => ({})) as Promise<Partial<T>>
}

async function requestJson<T>(apiUrl: string, path: string, init?: RequestInit): Promise<JsonResult<T>> {
  const response = await apiFetch(apiUrl, path, init)
  const data = await readJson<T>(response)
  return { ok: response.ok, status: response.status, statusText: response.statusText, data }
}

async function requestJsonIfOk<T>(apiUrl: string, path: string, init?: RequestInit): Promise<OkResult<T>> {
  const response = await apiFetch(apiUrl, path, init)
  const { ok, status, statusText } = response
  if (!ok) return { ok: false, status, statusText }
  return { ok: true, status, statusText, data: await readJson<T>(response) }
}

/**
 * Tolerant JSON read that throws an {@link ApiError} on a non-2xx: the
 * `readJson` contract `lib/settings.ts` used for every settings and
 * design-system call. A non-JSON body reads as `{}` whatever the status.
 */
async function requestOrThrow<T extends object>(apiUrl: string, path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(apiUrl, path, init)
  const body = await readJsonOrEmpty<T>(response)
  if (!response.ok) throw new ApiError(errorMessage(body, `HTTP ${response.status}`), response.status, body)
  return body as T
}

/**
 * Download a file the API builds on request (ZIP export, standalone-HTML
 * export). An `<a download>` cannot show progress or a non-2xx body, and a
 * slow download navigation is quietly dropped by Electron, so this fetches,
 * checks the status, and hands the blob to `save` (defaults to a blob-URL
 * click). Throws {@link ApiError} with the backend's `error` text on a
 * non-2xx; a timeout a little above the backend's own build timeout turns an
 * abort into a readable error.
 */
export async function downloadFromApi(
  apiUrl: string,
  path: string,
  filename: string,
  options: { save?: (blob: Blob, filename: string) => Promise<void> | void; timeoutMs?: number } = {},
): Promise<void> {
  const { save = saveBlobAsFile, timeoutMs = 130_000 } = options
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  let response: Response
  try {
    response = await apiFetch(apiUrl, path, { signal: controller.signal })
  } catch (e) {
    if (controller.signal.aborted) throw new Error(`Export timed out after ${Math.round(timeoutMs / 1000)} s`)
    throw e
  } finally {
    clearTimeout(timer)
  }
  if (!response.ok) {
    const body = await readJsonOrEmpty<ErrorBody>(response)
    throw new ApiError(errorMessage(body, `HTTP ${response.status}`), response.status, body)
  }
  await save(await response.blob(), filename)
}

/** Default saver: a blob URL on a transient anchor, revoked after the click. */
export function saveBlobAsFile(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  // Give the download a tick to start before the URL goes away.
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

const jsonInit = (method: string, body: unknown, signal?: AbortSignal): RequestInit => ({
  method, headers: JSON_HEADERS, body: JSON.stringify(body), ...(signal ? { signal } : {}),
})

// ---------------------------------------------------------------------------
// Payload types. Fields a call site guards with `|| []` / `|| {}` / `?.` are
// optional here; `error` appears wherever a site reads it.
// ---------------------------------------------------------------------------

export type ProjectSummary = { id: string; name: string; port?: number; mtime?: number; status?: string }

export type StartProjectResponse = ErrorBody & { url?: string; type?: string }

export type DeleteProjectResponse = ErrorBody & { status?: string; warning?: string }

export type BulkDeleteResponse = { deleted?: string[] }

export type ProjectNameResponse = ErrorBody & { project_id: string }

export type ImportProjectResponse = ErrorBody & { project_id: string }

export type OpenInKiroResponse = ErrorBody & { installed?: boolean }

export type KiroModel = { model_name: string; model_id: string; description: string; rate_multiplier: number }

export type KiroModelsResponse = { models?: KiroModel[] }

export type KiroEngineCapabilities = { v3: boolean; version: string | null; reason?: string }

export type KiroIdeStatus = { installed: boolean; message?: string }

export type KiroAuthStatus = { installed: boolean; logged_in: boolean }

export type HistoryResponse = { versions?: Version[]; current_version?: number | null; history_bytes?: number }

export type VersionPreviewResponse = ErrorBody & { url?: string }

export type DiffEntry = { file: string; status: string; collapsed: boolean; diff: string }

export type DiffData = { timestamp: string; version: number; file_count: number; diffs: DiffEntry[] }

/** A successful diff, or an error body — which has no `diffs`. */
export type DiffResponse = DiffData | (ErrorBody & { diffs?: undefined })

/**
 * `redirect` is true when the route's element navigates instead of rendering
 * (react-router's `<Navigate>`, or v5's `<Redirect>`), so it has no screen of
 * its own. The navigation-map endpoint already omits these; the routes
 * endpoint reports them, because link resolution needs the catch-all.
 */
/** `sample` is a visitable path for a parameterised route, filled from the
 *  project's demo data (`/patients/:patientId` -> `/patients/pt-001`), or null. */
export type NavRoute = { path: string; component: string | null; label: string; redirect?: boolean; sample?: string | null }

export type RoutesResponse = { routes?: NavRoute[] }

export type NavigationMapResponse = {
  routes?: NavRoute[]
  edges?: { from: string; to: string; label: string }[]
  unresolved?: number
  thumbnails?: Record<string, string>
}

export type ComponentEntry = { name: string; file: string }

export type ComponentsResponse = { components?: ComponentEntry[] }

export type ScreenshotsResponse = { manualCount?: number }

export type SaveScreenshotResponse = ErrorBody & { screenshot?: { filename: string } }

export type ReferenceImage = { filename: string; description: string; added_at: string; image?: string }

export type ReferenceImagesResponse = { references?: ReferenceImage[] }

export type UploadReferenceImageResponse = ErrorBody & { reference?: ReferenceImage; count?: number }

export type DeleteReferenceImageResponse = ErrorBody & { status?: string; count?: number }

export type ArchitectureResponse = { content?: string }

export type TranscriptResponse = ErrorBody & { markdown?: string }

export type SourceContextResponse = { excerpt?: { line: number; text: string }[] }

export type SourceTextEditResponse = ErrorBody & { status?: string; version?: { version: number } }

export type MockDataFindResponse = { file?: string }

export type MockDataShape = 'table' | 'records' | 'object' | 'invalid'

export type MockDataFile = { path: string; size: number; shape: MockDataShape; rows: number | null; editable: boolean; error?: string }

export type MockDataListResponse = { files?: MockDataFile[] }

export type MockDataFileResponse<TData> = ErrorBody & { data: TData; shape: MockDataShape }

export type MockDataSaveResponse = ErrorBody & { version: { version: number } }

export type FileNode = { name: string; path: string; type: 'file' | 'dir'; size?: number; children?: FileNode[] }

export type FileTreeResponse = { tree?: FileNode[] }

export type FileContentResponse = ErrorBody & { path: string; language: string; content: string | null; reason?: string; size: number }

export type SaveExportResponse = ErrorBody & { filename: string; path: string; bytes: number }

// ---------------------------------------------------------------------------
// Endpoints, grouped by resource
// ---------------------------------------------------------------------------

type ProjectSettingsBody = { settings: Settings; directory_token?: unknown }

const projectSettingsBody = (body: ProjectSettingsBody): ProjectSettings => ({
  settings: body.settings,
  directory_token: typeof body.directory_token === 'string' && body.directory_token ? body.directory_token : null,
})

const appSettingsBody = (settings: AppSettings): AppSettings => ({
  ...settings, generation_engine: settings.generation_engine === 'v3' ? 'v3' : 'v2',
})

export const api = {
  projects: {
    list: (apiUrl: string) =>
      requestJson<ProjectSummary[]>(apiUrl, '/projects'),
    start: (apiUrl: string, projectId: string, signal: AbortSignal) =>
      requestJson<StartProjectResponse>(apiUrl, `/projects/${projectId}/start`, { method: 'POST', signal }),
    /** Callers never read the body. */
    stop: (apiUrl: string, projectId: string) =>
      apiFetch(apiUrl, `/projects/${projectId}/stop`, { method: 'POST' }),
    delete: (apiUrl: string, projectId: string) =>
      requestJson<DeleteProjectResponse>(apiUrl, `/projects/${projectId}`, { method: 'DELETE' }),
    bulkDelete: (apiUrl: string, projectIds: string[]) =>
      requestJsonIfOk<BulkDeleteResponse>(apiUrl, '/projects/bulk-delete', jsonInit('POST', { project_ids: projectIds })),
    rename: (apiUrl: string, projectId: string, name: string) =>
      requestJson<ProjectNameResponse>(apiUrl, `/projects/${projectId}/rename`, jsonInit('POST', { name })),
    duplicate: (apiUrl: string, projectId: string, name: string) =>
      requestJson<ProjectNameResponse>(apiUrl, `/projects/${projectId}/duplicate`, jsonInit('POST', { name })),
    /** Streams Kiro's analysis of an existing project folder. */
    analyzeStream: (apiUrl: string, path: string) =>
      apiFetch(apiUrl, '/projects/analyze', jsonInit('POST', { path })),
    import: (apiUrl: string, body: { path: string; name?: string; config: unknown; copy: boolean }) =>
      requestJson<ImportProjectResponse>(apiUrl, '/projects/import', jsonInit('POST', body)),
    openInKiro: (apiUrl: string, projectId: string) =>
      requestJson<OpenInKiroResponse>(apiUrl, `/projects/${projectId}/open-in-kiro`, { method: 'POST' }),
    transcript: (apiUrl: string, projectId: string) =>
      requestJson<TranscriptResponse>(apiUrl, `/projects/${projectId}/transcript`),
  },

  build: {
    /** Streams a new project build. */
    stream: (apiUrl: string, body: unknown, signal: AbortSignal) =>
      apiFetch(apiUrl, '/build/stream', jsonInit('POST', body, signal)),
    /** Streams the discovery-mode chat. */
    backwardsStream: (apiUrl: string, body: unknown) =>
      apiFetch(apiUrl, '/backwards/stream', jsonInit('POST', body)),
  },

  chat: {
    /** Streams a Kiro edit of the project. */
    stream: (apiUrl: string, projectId: string, body: { message: string; new_thread: boolean; screenshot?: string }, signal: AbortSignal) =>
      apiFetch(apiUrl, `/projects/${projectId}/chat`, jsonInit('POST', body, signal)),
    /** Streams a read-only question about the project. */
    askStream: (apiUrl: string, projectId: string, message: string, signal: AbortSignal) =>
      apiFetch(apiUrl, `/projects/${projectId}/ask`, jsonInit('POST', { message }, signal)),
    generateSpecStream: (apiUrl: string, projectId: string, signal: AbortSignal) =>
      apiFetch(apiUrl, `/projects/${projectId}/generate-spec`, jsonInit('POST', {}, signal)),
    generateHandoffStream: (apiUrl: string, projectId: string, signal: AbortSignal) =>
      apiFetch(apiUrl, `/projects/${projectId}/generate-handoff`, { method: 'POST', headers: JSON_HEADERS, signal }),
    /** The last saved review; a 404 means none yet. */
    designCritiqueSaved: (apiUrl: string, projectId: string, signal?: AbortSignal) =>
      requestJsonIfOk<unknown>(apiUrl, `/projects/${projectId}/design-critique`, signal ? { signal } : undefined),
    designCritiqueStream: (apiUrl: string, projectId: string, signal: AbortSignal) =>
      apiFetch(apiUrl, `/projects/${projectId}/design-critique`, { method: 'POST', headers: JSON_HEADERS, signal }),
  },

  architecture: {
    get: (apiUrl: string, projectId: string) =>
      requestJsonIfOk<ArchitectureResponse>(apiUrl, `/projects/${projectId}/architecture`),
    /**
     * Start generation. Without `force` the backend streams back an existing
     * document instead of re-running Kiro, so the post-build background
     * trigger is safe to fire unconditionally; Refresh passes force.
     */
    generateStream: (apiUrl: string, projectId: string, signal: AbortSignal, force = false) =>
      apiFetch(apiUrl, `/projects/${projectId}/architecture/generate`, jsonInit('POST', { force }, signal)),
  },

  versions: {
    list: (apiUrl: string, projectId: string, signal: AbortSignal) =>
      requestJson<HistoryResponse>(apiUrl, `/projects/${projectId}/history`, { signal }),
    /** Callers read the body only on failure. */
    delete: (apiUrl: string, projectId: string, timestamp: string) =>
      apiFetch(apiUrl, `/projects/${projectId}/history/${timestamp}`, { method: 'DELETE' }),
    diff: (apiUrl: string, projectId: string, timestamp: string) =>
      requestJson<DiffResponse>(apiUrl, `/projects/${projectId}/history/${timestamp}/diff`),
    startPreview: (apiUrl: string, projectId: string, timestamp: string, signal: AbortSignal) =>
      requestJson<VersionPreviewResponse>(apiUrl, `/projects/${projectId}/history/${timestamp}/preview`, { method: 'POST', signal }),
    /** Callers never read the body. */
    stopPreview: (apiUrl: string, projectId: string, timestamp: string) =>
      apiFetch(apiUrl, `/projects/${projectId}/history/${timestamp}/preview`, { method: 'DELETE' }),
    /** Streams the non-destructive rewind (the backend also restarts the dev server). */
    restoreStream: (apiUrl: string, projectId: string, timestamp: string, signal: AbortSignal) =>
      apiFetch(apiUrl, `/projects/${projectId}/history/${timestamp}/restore`, { method: 'POST', signal }),
  },

  navigation: {
    routes: (apiUrl: string, projectId: string) =>
      requestJson<RoutesResponse>(apiUrl, `/projects/${projectId}/routes`),
    map: (apiUrl: string, projectId: string) =>
      requestJson<NavigationMapResponse>(apiUrl, `/projects/${projectId}/navigation-map`),
    /** The same endpoint, read only on a 2xx (the deck export's flow-map thumbnail). */
    mapIfOk: (apiUrl: string, projectId: string) =>
      requestJsonIfOk<NavigationMapResponse>(apiUrl, `/projects/${projectId}/navigation-map`),
  },

  components: {
    list: (apiUrl: string, projectId: string) =>
      requestJson<ComponentsResponse>(apiUrl, `/projects/${projectId}/components`),
    /** The same endpoint, read only on a 2xx, so the panel can tell a real
     *  empty result apart from a 404 on a project that is not ready yet. */
    listIfOk: (apiUrl: string, projectId: string) =>
      requestJsonIfOk<ComponentsResponse>(apiUrl, `/projects/${projectId}/components`),
  },

  screenshots: {
    list: (apiUrl: string, projectId: string) =>
      requestJson<ScreenshotsResponse>(apiUrl, `/projects/${projectId}/screenshots`),
    save: (apiUrl: string, projectId: string, body: { image: string; description: string; source: string; annotates?: string }) =>
      requestJson<SaveScreenshotResponse>(apiUrl, `/projects/${projectId}/screenshot`, jsonInit('POST', body)),
    /** The bulk result identifies the files that were actually saved. */
    saveBulk: (apiUrl: string, projectId: string, items: { route: string; image: string }[]) =>
      apiFetch(apiUrl, `/projects/${projectId}/screenshots/bulk`, jsonInit('POST', { items })),
    /** The stored image file itself (a binary body, not JSON). */
    file: (apiUrl: string, projectId: string, filename: string) =>
      apiFetch(apiUrl, `/projects/${projectId}/screenshots/${filename}`),
    referenceImages: (apiUrl: string, projectId: string) =>
      requestJson<ReferenceImagesResponse>(apiUrl, `/projects/${projectId}/reference-images`),
    uploadReferenceImage: (apiUrl: string, projectId: string, body: { image: string; description: string }) =>
      requestJson<UploadReferenceImageResponse>(apiUrl, `/projects/${projectId}/reference-images`, jsonInit('POST', body)),
    deleteReferenceImage: (apiUrl: string, projectId: string, filename: string) =>
      requestJson<DeleteReferenceImageResponse>(apiUrl, `/projects/${projectId}/reference-images/${encodeURIComponent(filename)}`, { method: 'DELETE' }),
  },

  source: {
    context: (apiUrl: string, projectId: string, file: string, line: number, signal: AbortSignal) =>
      requestJsonIfOk<SourceContextResponse>(
        apiUrl, `/projects/${projectId}/source/context?file=${encodeURIComponent(file)}&line=${line}`, { signal }),
    editText: (apiUrl: string, projectId: string, body: { loc: string; kind: 'children' | 'placeholder'; old: string; new: string }, signal: AbortSignal) =>
      requestJson<SourceTextEditResponse>(apiUrl, `/projects/${projectId}/source/text`, jsonInit('POST', body, signal)),
  },

  mockData: {
    list: (apiUrl: string, projectId: string, signal: AbortSignal) =>
      requestJson<MockDataListResponse>(apiUrl, `/projects/${projectId}/mock-data`, { signal }),
    get: <TData>(apiUrl: string, projectId: string, path: string, signal: AbortSignal) =>
      requestJson<MockDataFileResponse<TData>>(apiUrl, `/projects/${projectId}/mock-data/${path}`, { signal }),
    save: (apiUrl: string, projectId: string, path: string, data: unknown, signal: AbortSignal) =>
      requestJson<MockDataSaveResponse>(apiUrl, `/projects/${projectId}/mock-data/${path}`, jsonInit('PUT', { data }, signal)),
    find: (apiUrl: string, projectId: string, text: string, signal: AbortSignal) =>
      requestJson<MockDataFindResponse>(apiUrl, `/projects/${projectId}/mock-data/find?text=${encodeURIComponent(text)}`, { signal }),
  },

  files: {
    tree: (apiUrl: string, projectId: string) =>
      requestJson<FileTreeResponse>(apiUrl, `/projects/${projectId}/files`),
    get: (apiUrl: string, projectId: string, path: string) =>
      requestJson<FileContentResponse>(
        apiUrl, `/projects/${projectId}/files/${path.split('/').map(encodeURIComponent).join('/')}`),
  },

  exports: {
    save: (apiUrl: string, projectId: string, filename: string, data: string) =>
      requestJson<SaveExportResponse>(apiUrl, `/projects/${projectId}/exports`, jsonInit('POST', { filename, data })),
  },

  kiro: {
    engineCapabilities: async (apiUrl: string, signal: AbortSignal): Promise<KiroEngineCapabilities> => {
      const body = await requestOrThrow<{ v3?: unknown; version?: unknown; reason?: unknown }>(apiUrl, '/kiro/engine-capabilities', { signal })
      const reason = typeof body?.reason === 'string' ? body.reason.trim() : ''
      return {
        v3: body?.v3 === true && (typeof body.version === 'string' || body.version === null),
        version: typeof body?.version === 'string' ? body.version : null,
        ...(reason ? { reason } : {}),
      }
    },
    models: (apiUrl: string) =>
      requestJson<KiroModelsResponse>(apiUrl, '/kiro/models'),
    ideStatus: (apiUrl: string) =>
      requestJsonIfOk<KiroIdeStatus>(apiUrl, '/kiro/ide-status'),
    authStatus: (apiUrl: string) =>
      requestJsonIfOk<KiroAuthStatus>(apiUrl, '/kiro/auth-status'),
    /** Throws an {@link ApiError} on a non-2xx. */
    agents: async (apiUrl: string): Promise<KiroAgent[]> =>
      (await requestOrThrow<{ agents: KiroAgent[] }>(apiUrl, '/kiro/agents')).agents,
  },

  // Settings and design systems throw an ApiError on a non-2xx, with the
  // body's `error` or `HTTP <status>` as the message.
  settings: {
    getApp: async (apiUrl: string) => {
      const body = await requestOrThrow<{ settings: AppSettings; options: SettingsOptions }>(apiUrl, '/settings')
      return { ...body, settings: appSettingsBody(body.settings) }
    },
    saveApp: async (apiUrl: string, patch: Partial<AppSettings>): Promise<AppSettings> =>
      appSettingsBody((await requestOrThrow<{ settings: AppSettings }>(apiUrl, '/settings', jsonInit('PUT', patch))).settings),
    getProject: async (apiUrl: string, projectId: string): Promise<ProjectSettings> =>
      projectSettingsBody(await requestOrThrow<ProjectSettingsBody>(apiUrl, `/projects/${projectId}/settings`)),
    saveProject: async (apiUrl: string, projectId: string, patch: ProjectSettingsPatch): Promise<ProjectSettings> =>
      projectSettingsBody(await requestOrThrow<ProjectSettingsBody>(apiUrl, `/projects/${projectId}/settings`, jsonInit('PUT', patch))),
  },

  designSystems: {
    list: (apiUrl: string) =>
      requestOrThrow<{ design_systems: DesignSystem[]; options: DesignSystemOptions }>(apiUrl, '/design-systems'),
    create: async (apiUrl: string, body: DesignSystemInput): Promise<DesignSystem> =>
      (await requestOrThrow<{ design_system: DesignSystem }>(apiUrl, '/design-systems', jsonInit('POST', body))).design_system,
    update: async (apiUrl: string, id: string, body: DesignSystemInput): Promise<DesignSystem> =>
      (await requestOrThrow<{ design_system: DesignSystem }>(apiUrl, `/design-systems/${id}`, jsonInit('PUT', body))).design_system,
    delete: async (apiUrl: string, id: string): Promise<void> => {
      await requestOrThrow(apiUrl, `/design-systems/${id}`, { method: 'DELETE' })
    },
    saveFromProject: async (apiUrl: string, projectId: string, body: DesignSystemInput): Promise<DesignSystem> =>
      (await requestOrThrow<{ design_system: DesignSystem }>(
        apiUrl, `/projects/${projectId}/design-systems/save-as`, jsonInit('POST', body))).design_system,
  },

  // Starters check the status before reading the body and use their own
  // message text; a non-JSON 2xx body rejects, as it always did.
  starters: {
    list: async (apiUrl: string): Promise<StarterSummary[]> => {
      const r = await apiFetch(apiUrl, '/starters')
      if (!r.ok) throw new ApiError(`Failed to load starters (${r.status})`, r.status, undefined)
      return (await readJson<{ starters: StarterSummary[] }>(r)).starters
    },
    get: async (apiUrl: string, id: string): Promise<Starter> => {
      const r = await apiFetch(apiUrl, `/starters/${encodeURIComponent(id)}`)
      if (!r.ok) throw new ApiError(`Failed to load starter (${r.status})`, r.status, undefined)
      return (await readJson<{ starter: Starter }>(r)).starter
    },
  },
}
