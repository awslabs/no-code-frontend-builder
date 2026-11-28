// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from './api.ts'
import type { ComponentLib, ThemeMode, DesignSystemInput } from './settings'

export interface StarterSummary {
  id: string
  title: string
  tagline: string
  component_lib: ComponentLib
  theme_mode: ThemeMode
  has_design_system: boolean
  thumbnail_svg: string | null
}

export interface Starter extends Omit<StarterSummary, 'has_design_system'> {
  order: number
  prompt: string
  design_system: (DesignSystemInput & { name: string }) | null
}

// Both throw an Error naming the status on a non-2xx; see lib/api.ts.
export function fetchStarters(apiUrl: string): Promise<StarterSummary[]> {
  return api.starters.list(apiUrl)
}

export function fetchStarter(apiUrl: string, id: string): Promise<Starter> {
  return api.starters.get(apiUrl, id)
}

/** Inline SVG as an <img> source: an image element never runs scripts, unlike innerHTML. */
export function svgDataUrl(svg: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
}
