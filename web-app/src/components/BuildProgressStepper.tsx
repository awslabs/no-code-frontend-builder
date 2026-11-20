// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { motion, AnimatePresence } from 'framer-motion'
import { Settings, Rocket, Hammer, CheckCircle } from 'lucide-react'

type Phase = { id: string; label: string }

const PHASE_ICONS: Record<string, React.ComponentType<{ className?: string }>> = {
  setup: Settings,
  starting: Rocket,
  building: Hammer,
  ready: CheckCircle,
}

export function BuildProgressStepper({
  phases,
  currentPhaseId,
}: {
  phases: Phase[]
  currentPhaseId: string
}) {
  const currentIdx = phases.findIndex(p => p.id === currentPhaseId)

  return (
    <div className="flex items-center justify-center gap-0">
      {phases.map((phase, i) => {
        const isComplete = i < currentIdx
        const isCurrent = phase.id === currentPhaseId
        const isPending = i > currentIdx
        const Icon = PHASE_ICONS[phase.id] ?? Settings

        return (
          <div key={phase.id} className="flex items-center gap-0">
            {/* Step node */}
            <div className="flex flex-col items-center gap-2">
              {/* Circle with icon */}
              <motion.div
                className={`relative z-10 w-10 h-10 rounded-full flex items-center justify-center border-2 transition-colors duration-500 ${
                  isComplete
                    ? 'bg-green-500/20 border-green-500 shadow-[0_0_12px_rgba(34,197,94,0.4)]'
                    : isCurrent
                      ? 'bg-violet-500/20 border-violet-400 shadow-[0_0_16px_rgba(139,92,246,0.5)]'
                      : 'bg-surface-2 border-line-3'
                }`}
                animate={
                  isComplete
                    ? { scale: [1, 1.15, 1] }
                    : {}
                }
                transition={{ duration: 0.4, ease: 'easeOut' }}
              >
                {/* Radar ping — rendered inside the circle so it's perfectly concentric */}
                <AnimatePresence>
                  {isCurrent && (
                    <motion.div
                      className="absolute inset-0 rounded-full border-2 border-violet-400/60"
                      initial={{ scale: 1, opacity: 0.7 }}
                      animate={{ scale: [1, 1.8], opacity: [0.7, 0] }}
                      transition={{ duration: 1.8, repeat: Infinity, ease: 'easeOut' }}
                    />
                  )}
                </AnimatePresence>
                {isComplete ? (
                  <motion.div
                    initial={{ scale: 0, rotate: -90 }}
                    animate={{ scale: 1, rotate: 0 }}
                    transition={{ type: 'spring', stiffness: 300, damping: 15 }}
                  >
                    <CheckCircle className="w-5 h-5 text-green-400" />
                  </motion.div>
                ) : (
                  <Icon className={`w-5 h-5 ${
                    isCurrent ? 'text-violet-300' : 'text-fg-30'
                  }`} />
                )}
              </motion.div>

              {/* Label */}
              <span className={`text-xs font-medium transition-colors duration-500 ${
                isComplete
                  ? 'text-green-400'
                  : isCurrent
                    ? 'text-violet-300'
                    : 'text-fg-30'
              }`}>
                {phase.label}
              </span>
            </div>

            {/* Connector line between steps */}
            {i < phases.length - 1 && (
              <div className="relative w-16 h-0.5 mx-1 -mt-6 overflow-hidden rounded-full">
                {/* Background track */}
                <div className="absolute inset-0 bg-surface-3 rounded-full" />

                {/* Filled portion */}
                {i < currentIdx && (
                  <motion.div
                    className="absolute inset-0 bg-gradient-to-r from-green-500 to-green-400 rounded-full"
                    initial={{ scaleX: 0 }}
                    animate={{ scaleX: 1 }}
                    transition={{ duration: 0.6, ease: 'easeOut' }}
                    style={{ transformOrigin: 'left' }}
                  />
                )}

                {/* Traveling particle on the connector leading to current step */}
                {i === currentIdx - 1 && (
                  <motion.div
                    className="absolute top-1/2 -translate-y-1/2 w-3 h-1.5 rounded-full bg-green-400 shadow-[0_0_8px_rgba(34,197,94,0.8)]"
                    initial={{ left: '-12px' }}
                    animate={{ left: 'calc(100% + 4px)' }}
                    transition={{ duration: 0.6, ease: 'easeOut' }}
                  />
                )}

                {/* Shimmer on connector leading to current step (active) */}
                {i === currentIdx && (
                  <motion.div
                    className="absolute top-0 bottom-0 w-6 rounded-full"
                    style={{
                      background: 'linear-gradient(90deg, transparent, rgba(139,92,246,0.5), transparent)',
                    }}
                    animate={{ left: ['-24px', '100%'] }}
                    transition={{ duration: 2, repeat: Infinity, ease: 'easeInOut' }}
                  />
                )}

                {/* Subtle waiting shimmer for future connectors */}
                {isPending && i > currentIdx && (
                  <motion.div
                    className="absolute top-0 bottom-0 w-4 rounded-full"
                    style={{
                      background: 'linear-gradient(90deg, transparent, rgba(255,255,255,0.08), transparent)',
                    }}
                    animate={{ left: ['-16px', '100%'] }}
                    transition={{ duration: 3, repeat: Infinity, ease: 'easeInOut', delay: i * 0.5 }}
                  />
                )}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
