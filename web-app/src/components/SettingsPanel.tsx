// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react'
import { Loader2, Settings2, Cpu, Gauge, Bot, ShieldCheck, RefreshCw, Palette, SunMoon } from 'lucide-react'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { api, type KiroEngineCapabilities } from '@/lib/api'
import {
  COMPONENT_LIB_LABELS,
  DEFAULT_BRAND_COLORS,
  EFFORT_LABELS,
  type AppSettings,
  type BrandColors,
  type ComponentLib,
  type KiroAgent,
  type KiroModel,
  type Settings,
  type SettingsOptions,
  type ThemeMode,
  type BuilderTheme,
  type ToolTrust,
} from '@/lib/settings'

type SettingsPanelProps = {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** 'app' edits the defaults new projects inherit; 'project' edits one project. */
  projectName?: string
  options: SettingsOptions
  models: KiroModel[]
  agents: KiroAgent[]
} & (
  | { scope: 'app'; apiUrl: string; value: AppSettings; onSave: (next: AppSettings) => Promise<void> }
  | { scope: 'project'; apiUrl?: never; value: Settings; onSave: (next: Settings) => Promise<void> }
)

const SELECT_TRIGGER = 'h-9 bg-surface-1 border-line-2 text-[13px] text-fg-85 focus:ring-0 focus:border-violet-400/40'
const SELECT_CONTENT = 'bg-elevated border-line-2 rounded-lg max-h-72'

function Field({ icon: Icon, label, hint, children }: {
  icon: typeof Cpu
  label: string
  hint?: string
  children: React.ReactNode
}) {
  return (
    <div className="grid grid-cols-[150px_1fr] items-start gap-3">
      <div className="pt-2">
        <div className="flex items-center gap-1.5 text-[13px] text-fg-80">
          <Icon className="w-3.5 h-3.5 text-violet-300/80" />
          {label}
        </div>
        {hint && <p className="mt-0.5 text-[11px] leading-snug text-fg-40">{hint}</p>}
      </div>
      <div className="min-w-0">{children}</div>
    </div>
  )
}

export function SettingsPanel({
  open,
  onOpenChange,
  scope,
  apiUrl,
  projectName,
  value,
  options,
  models,
  agents,
  onSave,
}: SettingsPanelProps) {
  const [draft, setDraft] = useState<Settings & Partial<Pick<AppSettings, 'generation_engine'>>>(value)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // An experimental tool-trust preset is confirmed before it is applied.
  const [confirmTrust, setConfirmTrust] = useState<ToolTrust | null>(null)
  const [capability, setCapability] = useState<KiroEngineCapabilities | null>(null)
  useEffect(() => {
    if (!open || scope !== 'app') {
      setCapability(null)
      return
    }
    const controller = new AbortController()
    api.kiro.engineCapabilities(apiUrl, controller.signal).then(result => {
      if (!controller.signal.aborted) setCapability(result)
    }).catch(() => {
      if (!controller.signal.aborted) setCapability({ v3: false, version: null })
    })
    return () => controller.abort()
  }, [apiUrl, open, scope])

  // Reset the draft whenever the dialog opens with a new value. The error is
  // cleared only on opening: a failed project save can reload the value
  // (another folder is at the project's path) and its message must stay.
  useEffect(() => {
    if (open) setDraft(value)
  }, [open, value])
  useEffect(() => {
    if (open) setError(null)
  }, [open])

  const patch = (p: Partial<Settings>) => setDraft(d => ({ ...d, ...p }))
  const brand: BrandColors = draft.brand_colors ?? DEFAULT_BRAND_COLORS
  const patchBrand = (key: keyof BrandColors, color: string) =>
    patch({ brand_colors: { ...brand, [key]: color } })

  const isApp = scope === 'app'
  const useV3 = isApp && draft.generation_engine === 'v3'
  const compatible = draft.agent === '' && draft.tool_trust === 'files_and_shell'
  const canEnableV3 = capability?.v3 === true && compatible
  const handleSave = async () => {
    if (useV3 && !canEnableV3) return
    setSaving(true)
    setError(null)
    try {
      if (scope === 'app') await onSave({ ...draft, generation_engine: useV3 ? 'v3' : 'v2' })
      else await onSave(draft)
      onOpenChange(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to save settings')
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl bg-elevated border-line-2 text-fg">
        <DialogHeader>
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-full bg-violet-500/10">
              <Settings2 className="h-5 w-5 text-violet-400" />
            </div>
            <div>
              <DialogTitle className="text-lg">
                {isApp ? 'Default settings' : `Project settings${projectName ? ` · ${projectName}` : ''}`}
              </DialogTitle>
              <DialogDescription className="text-fg-50">
                {isApp
                  ? 'Applied to every new project. Existing projects keep their own settings.'
                  : 'Applied to every Kiro operation for this project: builds, chat edits, specs and reviews.'}
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>

        <div className="space-y-5 py-2 max-h-[65vh] overflow-y-auto pr-1">
          <div className="text-[11px] font-medium uppercase tracking-wider text-fg-40">Kiro CLI</div>

          <Field icon={Cpu} label="Model" hint="Overrides the kiro-cli default for this scope only.">
            <Select value={draft.model || 'default'} onValueChange={v => patch({ model: v === 'default' ? '' : v })}>
              <SelectTrigger className={`${SELECT_TRIGGER}`}><SelectValue /></SelectTrigger>
              <SelectContent position="popper" className={SELECT_CONTENT}>
                <SelectItem value="default">Default model</SelectItem>
                {models.map(m => (
                  <SelectItem key={m.model_name} value={m.model_name}>
                    {m.model_name} · {m.rate_multiplier}x
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          <Field icon={Gauge} label="Effort" hint="How much reasoning Kiro spends per turn.">
            <Select value={draft.effort || 'default'} onValueChange={v => patch({ effort: v === 'default' ? '' : v })}>
              <SelectTrigger className={SELECT_TRIGGER}><SelectValue /></SelectTrigger>
              <SelectContent position="popper" className={SELECT_CONTENT}>
                <SelectItem value="default">{EFFORT_LABELS['']}</SelectItem>
                {options.effort_levels.map(e => (
                  <SelectItem key={e} value={e}>{EFFORT_LABELS[e] ?? e}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          {isApp && (
            <Field icon={Cpu} label="Generation engine" hint="New projects only. V2 is the default.">
              <label className="flex items-center gap-2 py-2 text-[13px] text-fg-85">
                <input type="checkbox" className="accent-violet-500" checked={useV3}
                  disabled={!useV3 && !canEnableV3} aria-describedby="generation-engine-status"
                  onChange={e => {
                    const engine = e.currentTarget.checked ? 'v3' : 'v2'
                    setDraft(d => ({ ...d, generation_engine: engine }))
                  }} />
                Use V3 for new projects
              </label>
              <p id="generation-engine-status" role="status" className="text-[11px] text-fg-50">
                {capability === null ? 'Checking Kiro CLI support…'
                  : !capability.v3 ? <>V3 is unavailable{capability.version ? ` in Kiro CLI ${capability.version}` : ''}.
                    {capability.reason && ` ${capability.reason}`}{useV3 && ' Uncheck to use V2.'}</>
                  : !compatible ? 'Choose Default agent and Files and shell only to enable V3.'
                  : 'V3 uses a files-only profile for generation. Shell, MCP and web tools are off.'}
              </p>
            </Field>
          )}
          <Field icon={Bot} label="Agent" hint={useV3 ? 'V3 uses its files-only profile.' : 'A kiro-cli agent profile from ~/.kiro/agents.'}>
            <Select disabled={useV3} value={draft.agent || 'default'} onValueChange={v => patch({ agent: v === 'default' ? '' : v })}>
              <SelectTrigger aria-label="Agent" className={SELECT_TRIGGER}><SelectValue /></SelectTrigger>
              <SelectContent position="popper" className={SELECT_CONTENT}>
                <SelectItem value="default">{useV3 ? 'Files-only generation profile' : 'Default agent'}</SelectItem>
                {agents.map(a => (
                  <SelectItem key={a.name} value={a.name}>
                    {a.name}{a.default ? ' · kiro default' : ''}{a.scope === 'Workspace' ? ' · workspace' : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          <Field icon={ShieldCheck} label="Tool trust" hint="Which tools Kiro may run without confirmation.">
            <div className="space-y-1.5">
              {options.tool_trust_presets.map(p => (
                <label key={p.id} className={`flex items-start gap-2.5 rounded-lg border px-3 py-2 cursor-pointer transition-colors ${draft.tool_trust === p.id ? 'border-violet-400/40 bg-violet-500/10' : 'border-line-2 hover:border-line-3'}`}>
                  <input
                    type="radio"
                    name="tool_trust"
                    disabled={useV3}
                    className="mt-1 accent-violet-500"
                    checked={draft.tool_trust === p.id}
                    onChange={() => {
                      if (p.experimental && draft.tool_trust !== p.id) setConfirmTrust(p.id)
                      else patch({ tool_trust: p.id })
                    }}
                  />
                  <span>
                    <span className="block text-[13px] text-fg-90">{useV3 && p.id === 'files_and_shell' ? 'Files only during generation' : p.label}</span>
                    <span className="block text-[11px] text-fg-45">{useV3 && p.id === 'files_and_shell' ? 'Shell commands are not enabled for V3 generation.' : p.description}</span>
                  </span>
                </label>
              ))}
            </div>
          </Field>

          <Field icon={RefreshCw} label="Reflection" hint="Validate generated code and let Kiro fix issues.">
            <div className="flex items-center gap-3">
              <label className="flex items-center gap-2 text-[13px] text-fg-80">
                <input
                  type="checkbox"
                  className="accent-violet-500"
                  checked={draft.reflection.enabled}
                  onChange={e => patch({ reflection: { ...draft.reflection, enabled: e.target.checked } })}
                />
                Enabled
              </label>
              <label className="flex items-center gap-2 text-[13px] text-fg-60">
                Max passes
                <input
                  type="number"
                  min={0}
                  max={options.max_reflection_iterations}
                  disabled={!draft.reflection.enabled}
                  value={draft.reflection.max_iterations}
                  onChange={e => {
                    const n = Math.max(0, Math.min(options.max_reflection_iterations, Number(e.target.value) || 0))
                    patch({ reflection: { ...draft.reflection, max_iterations: n } })
                  }}
                  className="w-16 h-8 rounded-md bg-surface-1 border border-line-2 px-2 text-[13px] text-fg-85 disabled:opacity-40"
                />
              </label>
            </div>
          </Field>

          <div className="pt-2 text-[11px] font-medium uppercase tracking-wider text-fg-40">Design</div>

          <Field icon={Palette} label="Component library" hint={isApp ? 'Pre-selected on the build screen.' : 'Changing this does not rewrite existing code; start a new build for a different library.'}>
            <Select value={draft.component_lib} onValueChange={v => patch({ component_lib: v as ComponentLib })}>
              <SelectTrigger className={SELECT_TRIGGER}><SelectValue /></SelectTrigger>
              <SelectContent position="popper" className={SELECT_CONTENT}>
                {options.component_libs.map(lib => (
                  <SelectItem key={lib} value={lib}>{COMPONENT_LIB_LABELS[lib]}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          <Field icon={Palette} label="Color mode">
            <Select value={draft.theme_mode} onValueChange={v => patch({ theme_mode: v as ThemeMode })}>
              <SelectTrigger className={SELECT_TRIGGER}><SelectValue /></SelectTrigger>
              <SelectContent position="popper" className={SELECT_CONTENT}>
                {options.theme_modes.map(t => (
                  <SelectItem key={t} value={t}>{t === 'dark' ? 'Dark' : 'Light'}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          {isApp && (
            <Field icon={SunMoon} label="Builder appearance" hint="The builder window itself. Does not affect projects or the preview.">
              <Select value={draft.builder_theme} onValueChange={v => patch({ builder_theme: v as BuilderTheme })}>
                <SelectTrigger className={SELECT_TRIGGER} aria-label="Builder appearance"><SelectValue /></SelectTrigger>
                <SelectContent position="popper" className={SELECT_CONTENT}>
                  {options.builder_themes.map(t => (
                    <SelectItem key={t} value={t}>{t === 'dark' ? 'Dark' : t === 'light' ? 'Light' : 'Follow system'}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          )}

          <Field icon={Palette} label="Brand colors">
            <div className="flex items-center gap-3">
              {(['primary', 'secondary', 'accent'] as const).map(key => (
                <label key={key} className="flex items-center gap-2 text-[12px] text-fg-60 capitalize">
                  <span className="relative w-7 h-7 rounded-md border border-line-3 overflow-hidden" style={{ backgroundColor: brand[key] }}>
                    <input
                      type="color"
                      value={brand[key]}
                      onChange={e => patchBrand(key, e.target.value)}
                      className="absolute inset-0 w-full h-full opacity-0 cursor-pointer"
                      aria-label={`${key} color`}
                    />
                  </span>
                  {key}
                </label>
              ))}
              {draft.brand_colors === null && (
                <span className="text-[11px] text-fg-40">No palette recorded for this project.</span>
              )}
            </div>
          </Field>
        </div>

        {error && <p className="text-[13px] text-red-400">{error}</p>}

        <DialogFooter className="flex gap-2 sm:gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={saving} className="border-line-3 bg-transparent text-fg-80 hover:bg-surface-3 hover:text-fg">
            Cancel
          </Button>
          <Button onClick={handleSave} disabled={saving || (useV3 && !canEnableV3)} className="bg-violet-600 hover:bg-violet-700 text-white">
            {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Save'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <ConfirmDialog
      open={confirmTrust !== null}
      onOpenChange={(o) => { if (!o) setConfirmTrust(null) }}
      variant="warning"
      title="Turn on All tools (experimental)?"
      description="Kiro will use your MCP servers and web search without asking. MCP servers act with your access, so Kiro could post, push or send as you."
      confirmText="Turn on"
      cancelText="Cancel"
      onConfirm={() => { if (confirmTrust) patch({ tool_trust: confirmTrust }); setConfirmTrust(null) }}
    />
    </>
  )
}
