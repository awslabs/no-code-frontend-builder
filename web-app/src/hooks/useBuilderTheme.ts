// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useState } from 'react'
import { currentBuilderTheme, observeBuilderTheme, type ResolvedBuilderTheme } from '@/lib/builderTheme'

/** The builder document's resolved scheme, live. For surfaces CSS cannot theme. */
export function useBuilderTheme(): ResolvedBuilderTheme {
  const [theme, setTheme] = useState<ResolvedBuilderTheme>(() => typeof document === 'undefined' ? 'dark' : currentBuilderTheme())
  useEffect(() => observeBuilderTheme(setTheme), [])
  return theme
}
