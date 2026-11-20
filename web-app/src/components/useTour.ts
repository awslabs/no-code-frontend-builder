// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useEffect } from 'react'

export const TOUR_STORAGE_KEY = 'no-code-frontend-builder-tour-completed'

export function useTour() {
  const [showTour, setShowTour] = useState(false)

  useEffect(() => {
    // Check if tour has been completed
    const completed = localStorage.getItem(TOUR_STORAGE_KEY)
    if (!completed) {
      // Small delay to let the UI render first
      const timer = setTimeout(() => setShowTour(true), 500)
      return () => clearTimeout(timer)
    }
  }, [])

  const startTour = () => setShowTour(true)
  const endTour = () => setShowTour(false)
  const resetTour = () => {
    localStorage.removeItem(TOUR_STORAGE_KEY)
    setShowTour(true)
  }

  return { showTour, startTour, endTour, resetTour }
}
