// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

function isMonthlyQuotaDiagnostic(text: string) {
  return /(?:^|[^\w-])-32603\b/.test(text) && /\bthe monthly usage limit has been reached\b/i.test(text)
}

export function buildFailurePresentation(logs: readonly string[]) {
  const details = logs.filter(line => line.startsWith('Error:'))
  // The build stream logs CLI output verbatim, then repeats its last line
  // (capped at 300 characters) in the terminal nonzero-exit error.
  const terminal = details.at(-1)
  const tail = terminal?.match(/^Error: Kiro exited with code -?[1-9]\d*: (.+) \u2014 the build did not complete$/)?.[1]
  if (tail && isMonthlyQuotaDiagnostic(tail)) {
    return {
      title: 'Kiro monthly usage limit reached',
      message: 'Start this build again after your Kiro allowance resets. You can still open existing projects from Home.',
      backLabel: 'Back to project setup',
      details: details.filter(line => !isMonthlyQuotaDiagnostic(line)),
    }
  }
  return {
    title: 'Build Failed',
    message: 'Something went wrong while creating your project.',
    backLabel: 'Try Again',
    details,
  }
}
