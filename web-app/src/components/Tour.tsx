// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useEffect } from 'react'
import { TOUR_STORAGE_KEY } from './useTour'
import { X, ChevronRight, ChevronLeft } from 'lucide-react'

type TourStep = {
  target: string  // CSS selector
  title: string
  content: string
  placement?: 'top' | 'bottom' | 'left' | 'right'
}

const TOUR_STEPS: TourStep[] = [
  {
    target: '[data-tour="describe-input"]',
    title: 'Describe Your App',
    content: 'Type what you want to build. Be as detailed as you like - Kiro will understand.',
    placement: 'bottom'
  },
  {
    target: '[data-tour="starters"]',
    title: 'Start from an Example',
    content: 'Pick a curated brief to fill in the description, library and design system. Edit anything you like — nothing builds until you click Build.',
    placement: 'bottom'
  },
  {
    target: '[data-tour="build-modes"]',
    title: 'Choose Your Mode',
    content: 'Describe freely, upload a spec document, or use Discovery mode to explore ideas with AI.',
    placement: 'bottom'
  },
  {
    target: '[data-tour="component-lib"]',
    title: 'Pick a Component Library',
    content: 'Choose from Cloudscape, ShadCN, Material UI, and more. Click the eye icon to preview components.',
    placement: 'top'
  },
  {
    target: '[data-tour="projects"]',
    title: 'Your Projects',
    content: 'All your created apps live here. Click to open, or import existing projects.',
    placement: 'right'
  }
]


export function Tour({ onComplete }: { onComplete: () => void }) {
  const [currentStep, setCurrentStep] = useState(0)
  const [position, setPosition] = useState({ top: 0, left: 0 })
  const [arrowPosition, setArrowPosition] = useState({ top: 0, left: 0 })

  const step = TOUR_STEPS[currentStep]

  useEffect(() => {
    const updatePosition = () => {
      const element = document.querySelector(step.target)
      if (!element) return

      const rect = element.getBoundingClientRect()
      const tooltipWidth = 320
      const tooltipHeight = 150
      const padding = 12
      const arrowSize = 8

      let top = 0
      let left = 0
      let arrowTop = 0
      let arrowLeft = 0

      switch (step.placement) {
        case 'bottom':
          top = rect.bottom + padding
          left = rect.left + rect.width / 2 - tooltipWidth / 2
          arrowTop = -arrowSize
          arrowLeft = tooltipWidth / 2 - arrowSize
          break
        case 'top':
          top = rect.top - tooltipHeight - padding
          left = rect.left + rect.width / 2 - tooltipWidth / 2
          arrowTop = tooltipHeight - 1
          arrowLeft = tooltipWidth / 2 - arrowSize
          break
        case 'right':
          top = rect.top + rect.height / 2 - tooltipHeight / 2
          left = rect.right + padding
          arrowTop = tooltipHeight / 2 - arrowSize
          arrowLeft = -arrowSize
          break
        case 'left':
          top = rect.top + rect.height / 2 - tooltipHeight / 2
          left = rect.left - tooltipWidth - padding
          arrowTop = tooltipHeight / 2 - arrowSize
          arrowLeft = tooltipWidth - 1
          break
        default:
          top = rect.bottom + padding
          left = rect.left + rect.width / 2 - tooltipWidth / 2
          arrowTop = -arrowSize
          arrowLeft = tooltipWidth / 2 - arrowSize
      }

      // Keep tooltip on screen
      left = Math.max(16, Math.min(left, window.innerWidth - tooltipWidth - 16))
      top = Math.max(16, Math.min(top, window.innerHeight - tooltipHeight - 16))

      setPosition({ top, left })
      setArrowPosition({ top: arrowTop, left: arrowLeft })

      // Highlight the target element
      element.classList.add('tour-highlight')
    }

    updatePosition()
    window.addEventListener('resize', updatePosition)

    return () => {
      window.removeEventListener('resize', updatePosition)
      // Remove highlight from all elements
      document.querySelectorAll('.tour-highlight').forEach(el => {
        el.classList.remove('tour-highlight')
      })
    }
  }, [currentStep, step])

  const handleNext = () => {
    if (currentStep < TOUR_STEPS.length - 1) {
      setCurrentStep(currentStep + 1)
    } else {
      handleComplete()
    }
  }

  const handlePrev = () => {
    if (currentStep > 0) {
      setCurrentStep(currentStep - 1)
    }
  }

  const handleComplete = () => {
    localStorage.setItem(TOUR_STORAGE_KEY, 'true')
    onComplete()
  }

  const handleSkip = () => {
    localStorage.setItem(TOUR_STORAGE_KEY, 'true')
    onComplete()
  }

  return (
    <>
      {/* Backdrop */}
      <div className="fixed inset-0 bg-scrim z-[100]" onClick={handleSkip} />

      {/* Tooltip */}
      <div
        className="fixed z-[101] w-80 bg-elevated border border-violet-500/50 rounded-xl shadow-2xl shadow-violet-500/20"
        style={{ top: position.top, left: position.left }}
      >
        {/* Arrow */}
        <div
          className="absolute w-4 h-4 bg-elevated border-violet-500/50 rotate-45"
          style={{
            top: arrowPosition.top,
            left: arrowPosition.left,
            borderWidth: step.placement === 'bottom' ? '1px 0 0 1px' :
                        step.placement === 'top' ? '0 1px 1px 0' :
                        step.placement === 'right' ? '1px 0 0 1px' : '0 1px 1px 0'
          }}
        />

        {/* Content */}
        <div className="p-4">
          <div className="flex items-start justify-between mb-2">
            <h3 className="font-semibold text-fg">{step.title}</h3>
            <button
              onClick={handleSkip}
              className="p-1 text-fg-40 hover:text-fg-70 transition-colors"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
          <p className="text-sm text-fg-70 mb-4">{step.content}</p>

          {/* Navigation */}
          <div className="flex items-center justify-between">
            <div className="flex gap-1">
              {TOUR_STEPS.map((_, i) => (
                <div
                  key={i}
                  className={`w-2 h-2 rounded-full transition-colors ${
                    i === currentStep ? 'bg-violet-500' : 'bg-surface-5'
                  }`}
                />
              ))}
            </div>
            <div className="flex gap-2">
              {currentStep > 0 && (
                <button
                  onClick={handlePrev}
                  className="px-3 py-1.5 text-sm text-fg-70 hover:text-fg transition-colors flex items-center gap-1"
                >
                  <ChevronLeft className="w-4 h-4" />
                  Back
                </button>
              )}
              <button
                onClick={handleNext}
                className="px-4 py-1.5 bg-violet-600 hover:bg-violet-500 text-white text-sm font-medium rounded-lg transition-colors flex items-center gap-1"
              >
                {currentStep === TOUR_STEPS.length - 1 ? 'Done' : 'Next'}
                {currentStep < TOUR_STEPS.length - 1 && <ChevronRight className="w-4 h-4" />}
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* CSS for highlight effect */}
      <style>{`
        .tour-highlight {
          position: relative;
          z-index: 101;
          box-shadow: 0 0 0 4px rgba(139, 92, 246, 0.4), 0 0 20px rgba(139, 92, 246, 0.3);
          border-radius: 8px;
        }
      `}</style>
    </>
  )
}
