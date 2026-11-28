// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

export const previewFrames = [
  { frame: 'phone', label: 'Phone frame', width: 375, height: 800 },
  { frame: 'tablet', label: 'Tablet frame', width: 768, height: 1024 },
  { frame: 'laptop', label: 'Laptop frame', width: 1280, height: 800 },
] as const

export type DeviceFrame = 'none' | (typeof previewFrames)[number]['frame']
