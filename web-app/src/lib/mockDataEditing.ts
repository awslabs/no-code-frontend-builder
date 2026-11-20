// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

export type Primitive = string | number | boolean | null
export type Json = Primitive | Json[] | { [key: string]: Json }
export type ColType = 'string' | 'number' | 'boolean' | 'mixed'
export type ValueEdit = { key: string; path: (string | number)[]; value: string; type: ColType }

export function coerce(raw: string, type: ColType): Primitive {
  if (raw === '') return null
  if (type === 'number') { const n = Number(raw); return Number.isFinite(n) ? n : raw }
  if (type === 'boolean') {
    const l = raw.toLowerCase()
    if (l === 'true') return true
    if (l === 'false') return false
  }
  return raw
}

/** Copy just the edited branch; an empty path edits a root primitive. */
export function updateAtPath(data: Json, path: (string | number)[], value: Primitive): Json {
  if (path.length === 0) return value
  const [key, ...rest] = path
  if (Array.isArray(data) && typeof key === 'number') {
    return data.map((item, i) => i === key ? updateAtPath(item, rest, value) : item)
  }
  if (data !== null && typeof data === 'object' && !Array.isArray(data)) {
    if (rest.length === 0) return { ...data, [key]: value }
    if (!Object.hasOwn(data, key)) return data
    return { ...data, [key]: updateAtPath(data[key], rest, value) }
  }
  return data
}

export function commitValueEdit(data: Json, edit: ValueEdit | null): Json {
  return edit ? updateAtPath(data, edit.path, coerce(edit.value, edit.type)) : data
}
