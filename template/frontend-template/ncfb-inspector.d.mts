// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Plugin } from 'vite'

/** No-Code Frontend Builder dev-server plugin (serve mode only). */
export default function ncfbInspector(): Plugin

/** The `frame-ancestors` CSP directive installed on every dev-server response. */
export declare const FRAME_ANCESTORS: string
/**
 * Remove any X-Frame-Options and install FRAME_ANCESTORS, merging with an
 * existing Content-Security-Policy. Mutates and returns `headers`.
 */
export declare function applyFrameHeaders<T extends Record<string, unknown>>(headers: T): T
