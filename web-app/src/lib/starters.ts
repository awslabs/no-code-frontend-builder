// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from './api.ts'
import type { ComponentLib, ThemeMode, DesignSystem, DesignSystemInput } from './settings'

export interface StarterSummary {
  id: string
  title: string
  tagline: string
  component_lib: ComponentLib
  /** The color mode of the starter's design system, for the card's tag; null without one. */
  theme_mode: ThemeMode | null
  has_design_system: boolean
  thumbnail_svg: string | null
}

/**
 * A starter is a preset: a brief, a component library and an optional design
 * system. It has no color mode of its own; the design system carries it.
 */
export interface Starter extends Omit<StarterSummary, 'has_design_system' | 'theme_mode'> {
  order: number
  prompt: string
  design_system: (DesignSystemInput & { name: string; theme_mode: ThemeMode }) | null
}

export const STARTER_LOADED_NOTICE = 'Starter loaded — edit anything, then Build'

/**
 * The color mode a loaded starter leaves in the composer, and the notice that
 * says what happened. The color mode is the one of the design system that ends
 * up selected: the starter's own, or a saved system with the same name, which
 * may use another mode. With none selected the app default applies. The
 * notice names a saved system whose color mode differs from the starter's, and
 * a design system that could not be selected, so neither change is silent.
 */
export function starterColorMode(
  bundled: Starter['design_system'],
  selected: Pick<DesignSystem, 'name' | 'theme_mode'> | null,
  appDefault: ThemeMode,
): { theme_mode: ThemeMode; notice: string } {
  if (selected) {
    const differs = bundled !== null && selected.theme_mode !== bundled.theme_mode
    return {
      theme_mode: selected.theme_mode,
      notice: differs ? `Starter loaded. Using your saved ${selected.name} design system (${selected.theme_mode}).` : STARTER_LOADED_NOTICE,
    }
  }
  return {
    theme_mode: appDefault,
    notice: bundled ? `Starter loaded without its ${bundled.name} design system. Using your default color mode (${appDefault}).` : STARTER_LOADED_NOTICE,
  }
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
