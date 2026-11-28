// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { PenLine, Copy, Loader2 } from 'lucide-react'

interface ProjectNameDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  onSubmit: (name: string) => void
  mode: 'rename' | 'duplicate'
  initialName: string
  loading?: boolean
  error?: string | null
}

export function ProjectNameDialog({
  open,
  onOpenChange,
  onSubmit,
  mode,
  initialName,
  loading = false,
  error = null,
}: ProjectNameDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        {/* The dialog content unmounts when closed, and the key remounts the
            form when the target project or mode changes, so the name field
            starts fresh each time without effect-driven state resets. */}
        <ProjectNameForm
          key={`${mode}:${initialName}`}
          onOpenChange={onOpenChange}
          onSubmit={onSubmit}
          mode={mode}
          initialName={initialName}
          loading={loading}
          error={error}
        />
      </DialogContent>
    </Dialog>
  )
}

function ProjectNameForm({
  onOpenChange,
  onSubmit,
  mode,
  initialName,
  loading,
  error,
}: Omit<ProjectNameDialogProps, 'open' | 'loading' | 'error'> & {
  loading: boolean
  error: string | null
}) {
  const [name, setName] = useState(
    mode === 'duplicate' ? `${initialName}-copy` : initialName
  )

  const isRename = mode === 'rename'
  const Icon = isRename ? PenLine : Copy
  const canSubmit = name.trim().length > 0 && !loading

  const submit = () => {
    if (canSubmit) onSubmit(name.trim())
  }

  return (
    <>
      <DialogHeader>
        <div className="flex items-center gap-3">
          <div className="p-2 rounded-full bg-violet-500/10">
            <Icon className="h-5 w-5 text-violet-400" />
          </div>
          <DialogTitle className="text-lg">
            {isRename ? 'Rename Project' : 'Duplicate Project'}
          </DialogTitle>
        </div>
      </DialogHeader>

      <DialogDescription className="text-sm text-muted-foreground">
        {isRename
          ? `Enter a new name for "${initialName}". Running dev servers will be stopped.`
          : `Create a copy of "${initialName}" with a new name.`}
      </DialogDescription>

      <Input
        value={name}
        onChange={e => setName(e.target.value)}
        onKeyDown={e => {
          if (e.key === 'Enter') submit()
        }}
        placeholder="Project name"
        autoFocus
        disabled={loading}
      />

      {error && <p className="text-sm text-red-400">{error}</p>}

      <DialogFooter className="flex gap-2 sm:gap-2">
        <Button
          variant="outline"
          onClick={() => onOpenChange(false)}
          disabled={loading}
          className="flex-1 sm:flex-none"
        >
          Cancel
        </Button>
        <Button
          onClick={submit}
          disabled={!canSubmit}
          className="flex-1 sm:flex-none bg-violet-600 hover:bg-violet-700"
        >
          {loading ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              {isRename ? 'Renaming...' : 'Duplicating...'}
            </>
          ) : isRename ? 'Rename' : 'Duplicate'}
        </Button>
      </DialogFooter>
    </>
  )
}
