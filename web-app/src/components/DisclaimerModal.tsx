// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState } from 'react'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { AlertTriangle, Shield } from 'lucide-react'

// Module-level flag to track if disclaimer was acknowledged this session
let disclaimerAcknowledgedThisSession = false

export function DisclaimerModal({ onAcknowledge }: { onAcknowledge?: () => void } = {}) {
  const [open, setOpen] = useState(() => !disclaimerAcknowledgedThisSession)

  const handleAcknowledge = () => {
    disclaimerAcknowledgedThisSession = true
    setOpen(false)
    onAcknowledge?.()
  }

  return (
    <Dialog open={open} onOpenChange={() => {}}>
      <DialogContent 
        className="sm:max-w-2xl max-h-[90vh] overflow-y-auto bg-elevated border-line-2 shadow-2xl shadow-black/20" 
        showCloseButton={false}
        onPointerDownOutside={(e) => e.preventDefault()}
        onEscapeKeyDown={(e) => e.preventDefault()}
      >
        {/* Header with gradient accent */}
        <div className="absolute top-0 left-0 right-0 h-1 bg-gradient-to-r from-amber-500 via-orange-500 to-amber-500 rounded-t-lg" />
        
        <DialogHeader className="pt-2">
          <DialogTitle className="flex items-center gap-3 text-amber-400 text-xl">
            <div className="p-2 bg-amber-500/20 rounded-lg">
              <AlertTriangle className="h-5 w-5" />
            </div>
            Important Notice - Beta Software
          </DialogTitle>
        </DialogHeader>
        
        <div className="space-y-5 text-sm">
          {/* Main description */}
          <p className="text-fg-80 leading-relaxed">
            <span className="text-fg font-semibold">No-Code Frontend Builder</span> is sample
            software for AI-assisted frontend code generation. It may generate incomplete or
            incorrect code.
          </p>
          
          {/* Security Notice Card */}
          <div className="bg-surface-3 border border-line-2 rounded-xl p-4 space-y-2">
            <div className="flex items-center gap-2">
              <Shield className="h-4 w-4 text-amber-400" />
              <span className="text-amber-400 font-semibold">Security Notice</span>
            </div>
            <p className="text-fg-80 leading-relaxed">
              Review, test, and secure generated code before using it in a production
              environment. Do not place secrets or sensitive data in prompts or generated
              projects without independently assessing the resulting code and data flow.
            </p>
          </div>
        </div>
        
        <DialogFooter className="pt-2">
          <Button 
            onClick={handleAcknowledge} 
            className="w-full sm:w-auto bg-gradient-to-r from-violet-600 to-purple-600 hover:from-violet-500 hover:to-purple-500 text-white font-medium px-8 py-2 shadow-lg shadow-violet-500/25 transition-all duration-200"
          >
            I Understand and Accept
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
