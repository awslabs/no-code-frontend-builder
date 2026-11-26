// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/** Which project-list actions are available while a first build runs.
 * The backend refuses delete, rename and duplicate for a project that is
 * still building (its build keeps writing to the folder); the lists disable
 * those actions so the refusal is not the first thing the user sees. */

type ProjectStatus = { id: string; status?: string }

export const BUILDING_ACTION_HINT = 'Available when the build finishes'

export function isProjectBuilding(project: ProjectStatus): boolean {
  return project.status === 'building'
}

/** Ids that "Select all" may pick for bulk delete: never a building project. */
export function selectableProjectIds(projects: ProjectStatus[]): string[] {
  return projects.filter(p => !isProjectBuilding(p)).map(p => p.id)
}

/** True if any selected id belongs to a project that is still building. */
export function selectionIncludesBuilding(projects: ProjectStatus[], selected: Set<string>): boolean {
  return projects.some(p => selected.has(p.id) && isProjectBuilding(p))
}
