// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react'
import { Loader2, Plus, Trash2, Palette, Check, ArrowLeft } from 'lucide-react'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import {
  COMPONENT_LIB_LABELS, DENSITY_LABELS, FONT_LABELS, RADIUS_LABELS,
  createDesignSystem, deleteDesignSystem, fetchDesignSystems, updateDesignSystem,
  type ComponentLib, type DesignSystem, type DesignSystemDensity, type DesignSystemFont,
  type DesignSystemInput, type DesignSystemRadius, type ThemeMode,
} from '@/lib/settings'

interface Props {
  open: boolean
  onOpenChange: (open: boolean) => void
  apiUrl: string
  /** Currently selected system id (from settings), so it can show a checkmark. */
  selectedId?: string
  /** Called when the user clicks "Use" on a system, or after delete of the active one. */
  onSelect?: (system: DesignSystem | null) => void
  /** When set, offers a one-click "Save this project's settings as a system". */
  saveFromProject?: () => Promise<DesignSystem>
}

const COMPONENT_LIBS: ComponentLib[] = ['cloudscape', 'shadcn', 'mui', 'chakra', 'antd']
const FONTS: DesignSystemFont[] = ['system', 'humanist', 'geometric', 'serif', 'mono']
const RADII: DesignSystemRadius[] = ['none', 'sm', 'md', 'lg', 'full']
const DENSITIES: DesignSystemDensity[] = ['compact', 'comfortable', 'spacious']

const BLANK: DesignSystemInput = {
  name: '', description: '', component_lib: 'cloudscape', theme_mode: 'dark',
  brand_colors: { primary: '#8b5cf6', secondary: '#ec4899', accent: '#06b6d4' },
  font: 'system', radius: 'md', density: 'comfortable', notes: '',
}

export function DesignSystemsDialog({ open, onOpenChange, apiUrl, selectedId, onSelect, saveFromProject }: Props) {
  const [systems, setSystems] = useState<DesignSystem[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState<DesignSystem | 'new' | null>(null)
  const [draft, setDraft] = useState<DesignSystemInput>(BLANK)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setEditing(null); setError(null); setLoading(true)
    fetchDesignSystems(apiUrl)
      .then((r) => setSystems(r.design_systems))
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false))
  }, [open, apiUrl])

  const startEdit = (s: DesignSystem) => { setDraft({ ...s }); setEditing(s); setError(null) }
  const startNew = () => { setDraft(BLANK); setEditing('new'); setError(null) }

  const reload = async () => {
    const r = await fetchDesignSystems(apiUrl)
    setSystems(r.design_systems)
    return r.design_systems
  }

  const save = async () => {
    setSaving(true); setError(null)
    try {
      if (editing === 'new') await createDesignSystem(apiUrl, draft)
      else if (editing) await updateDesignSystem(apiUrl, editing.id, draft)
      await reload()
      setEditing(null)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  const [confirmDelete, setConfirmDelete] = useState<string | null>(null)

  const remove = async (s: DesignSystem) => {
    setError(null)
    try {
      await deleteDesignSystem(apiUrl, s.id)
      await reload()
      if (selectedId === s.id) onSelect?.(null)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const doSaveFromProject = async () => {
    if (!saveFromProject) return
    setSaving(true); setError(null)
    try {
      await saveFromProject()
      await reload()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setSaving(false)
    }
  }

  const inList = editing === null

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      {/* sm:max-w-3xl, not max-w-*: DialogContent's own sm:max-w-lg outranks an
          unprefixed width at every desktop size. */}
      <DialogContent className="bg-elevated border-line-2 sm:max-w-3xl max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-fg">
            {!inList && (
              <button onClick={() => setEditing(null)} className="text-fg-50 hover:text-fg-90" aria-label="Back">
                <ArrowLeft className="w-4 h-4" />
              </button>
            )}
            <Palette className="w-4 h-4 text-violet-400" />
            {inList ? 'Design Systems' : editing === 'new' ? 'New Design System' : `Edit ${(editing as DesignSystem).name}`}
          </DialogTitle>
          <DialogDescription className="text-fg-50">
            {inList
              ? 'Reusable design direction — brand colors, typography, shape and density — applied to every build that selects it.'
              : 'System fonts only; no web fonts are loaded. Notes are guidance for the generator.'}
          </DialogDescription>
        </DialogHeader>

        {error && <p className="text-sm text-red-400">{error}</p>}

        {inList ? (
          // min-w-0 lets this grid cell shrink, so long names truncate instead
          // of pushing the row's buttons past the dialog's edge.
          <div className="space-y-3 min-w-0">
            {loading ? (
              <div className="flex justify-center py-8"><Loader2 className="w-5 h-5 animate-spin text-fg-40" /></div>
            ) : systems.length === 0 ? (
              <p className="text-sm text-fg-40 py-6 text-center">No design systems yet. Create one, or save the current project's look.</p>
            ) : (
              systems.map((s) => (
                <div key={s.id} className="flex items-center gap-3 rounded-lg border border-line-2 bg-surface-1 p-3">
                  <div className="flex gap-1">
                    {[s.brand_colors.primary, s.brand_colors.secondary, s.brand_colors.accent].map((c, i) => (
                      <div key={i} className="w-4 h-8 rounded" style={{ backgroundColor: c }} />
                    ))}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="text-sm text-fg-90 truncate">{s.name}</span>
                      {selectedId === s.id && <Check className="w-3.5 h-3.5 text-emerald-400" />}
                    </div>
                    <p className="text-xs text-fg-40 truncate">
                      {COMPONENT_LIB_LABELS[s.component_lib]} · {FONT_LABELS[s.font]} · {RADIUS_LABELS[s.radius]} · {DENSITY_LABELS[s.density]}
                    </p>
                  </div>
                  {onSelect && (
                    <Button size="sm" variant="ghost" className="text-violet-300 hover:text-violet-200"
                      onClick={() => { onSelect(s); onOpenChange(false) }}>Use</Button>
                  )}
                  <Button size="sm" variant="ghost" className="text-fg-60 hover:text-fg-90" onClick={() => startEdit(s)}>Edit</Button>
                  {confirmDelete === s.id ? (
                    <span className="flex items-center gap-1 text-[11px]">
                      <button onClick={() => { setConfirmDelete(null); remove(s) }} className="text-red-400 hover:text-red-300 px-1 font-medium" aria-label={`Confirm delete ${s.name}`}>Delete?</button>
                      <button onClick={() => setConfirmDelete(null)} className="text-fg-40 hover:text-fg-70 px-1" aria-label="Cancel delete">Cancel</button>
                    </span>
                  ) : (
                    <button onClick={() => setConfirmDelete(s.id)} className="text-fg-40 hover:text-red-400 p-1" aria-label={`Delete ${s.name}`}>
                      <Trash2 className="w-4 h-4" />
                    </button>
                  )}
                </div>
              ))
            )}
            <div className="flex gap-2 pt-1">
              <Button onClick={startNew} className="bg-violet-600 hover:bg-violet-500 text-white">
                <Plus className="w-4 h-4 mr-1" /> New system
              </Button>
              {saveFromProject && (
                <Button variant="ghost" className="text-fg-70 hover:text-fg-90 border border-line-2" onClick={doSaveFromProject} disabled={saving}>
                  {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Save this project as a system'}
                </Button>
              )}
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            <Field label="Name">
              <Input value={draft.name ?? ''} onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                placeholder="Acme Bold" className="bg-surface-1 border-line-2 text-fg" />
            </Field>
            <Field label="Description">
              <Input value={draft.description ?? ''} onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                placeholder="Optional one-line summary" className="bg-surface-1 border-line-2 text-fg" />
            </Field>

            <div className="grid grid-cols-3 gap-3">
              {(['primary', 'secondary', 'accent'] as const).map((key) => (
                <Field key={key} label={key[0].toUpperCase() + key.slice(1)}>
                  <div className="flex items-center gap-2">
                    <input type="color" value={draft.brand_colors?.[key] ?? '#000000'}
                      onChange={(e) => setDraft({ ...draft, brand_colors: { ...draft.brand_colors!, [key]: e.target.value } })}
                      className="h-9 w-9 rounded border border-line-3 bg-transparent" />
                    <Input value={draft.brand_colors?.[key] ?? ''} onChange={(e) => setDraft({ ...draft, brand_colors: { ...draft.brand_colors!, [key]: e.target.value } })}
                      className="bg-surface-1 border-line-2 text-fg text-xs" />
                  </div>
                </Field>
              ))}
            </div>

            <div className="grid grid-cols-2 gap-3">
              <Field label="Component library">
                <PickerSelect value={draft.component_lib!} onChange={(v) => setDraft({ ...draft, component_lib: v as ComponentLib })}
                  items={COMPONENT_LIBS.map((c) => [c, COMPONENT_LIB_LABELS[c]])} />
              </Field>
              <Field label="Color mode">
                <PickerSelect value={draft.theme_mode!} onChange={(v) => setDraft({ ...draft, theme_mode: v as ThemeMode })}
                  items={[['dark', 'Dark'], ['light', 'Light']]} />
              </Field>
              <Field label="Typography">
                <PickerSelect value={draft.font!} onChange={(v) => setDraft({ ...draft, font: v as DesignSystemFont })}
                  items={FONTS.map((f) => [f, FONT_LABELS[f]])} />
              </Field>
              <Field label="Corner radius">
                <PickerSelect value={draft.radius!} onChange={(v) => setDraft({ ...draft, radius: v as DesignSystemRadius })}
                  items={RADII.map((r) => [r, RADIUS_LABELS[r]])} />
              </Field>
              <Field label="Density">
                <PickerSelect value={draft.density!} onChange={(v) => setDraft({ ...draft, density: v as DesignSystemDensity })}
                  items={DENSITIES.map((d) => [d, DENSITY_LABELS[d]])} />
              </Field>
            </div>

            <Field label="Style notes">
              <Textarea value={draft.notes ?? ''} onChange={(e) => setDraft({ ...draft, notes: e.target.value })}
                placeholder="e.g. Editorial feel, generous whitespace, strong typographic hierarchy."
                className="bg-surface-1 border-line-2 text-fg min-h-[80px]" />
            </Field>

            <DialogFooter>
              <Button variant="ghost" className="text-fg-60" onClick={() => setEditing(null)}>Cancel</Button>
              <Button onClick={save} disabled={saving} className="bg-violet-600 hover:bg-violet-500 text-white">
                {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : 'Save'}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <label className="text-xs text-fg-50">{label}</label>
      {children}
    </div>
  )
}

function PickerSelect({ value, onChange, items }: { value: string; onChange: (v: string) => void; items: [string, string][] }) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="h-9 bg-surface-1 border-line-2 text-fg text-sm"><SelectValue /></SelectTrigger>
      <SelectContent position="popper" className="bg-elevated border-line-2">
        {items.map(([v, label]) => <SelectItem key={v} value={v}>{label}</SelectItem>)}
      </SelectContent>
    </Select>
  )
}
