// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

export type KiroAuthStatus = { installed: boolean; logged_in: boolean }

// The Kiro CLI gate dialog. "Not installed" and "not signed in" need
// different steps, so each check, including every "Check Again", picks the
// message from the status it just received rather than assuming sign-in.
export function kiroAuthPrompt(status: KiroAuthStatus, isWin: boolean, retry = false) {
  if (!status.installed) {
    const where = isWin ? ' inside WSL' : ''
    const install = `Install it${isWin ? ' in WSL' : ''}, then run "kiro-cli login" in a new ${isWin ? 'WSL ' : ''}terminal window`
    return {
      title: 'Kiro CLI Not Found',
      description: retry
        ? `Kiro CLI still was not found${where}. ${install} and click "Check Again".`
        : `Kiro CLI was not found${where}. ${install} and try again.`,
    }
  }
  const loginHint = isWin
    ? 'Open a WSL terminal and run:  kiro-cli login'
    : 'Open a terminal and run:  kiro-cli login'
  return {
    title: 'Kiro CLI Sign-in Required',
    description: retry
      ? `Still not signed in. ${loginHint} — then click "Check Again".`
      : `No-Code Frontend Builder uses Kiro CLI to build projects, but it isn't signed in. ${loginHint} — then try again.`,
  }
}
