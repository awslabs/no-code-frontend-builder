// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Options for {@link readSseStream}.
 */
export type ReadSseStreamOptions<T> = {
  /**
   * When provided, event dispatch stops as soon as the signal aborts and the
   * body reader is cancelled so a pending read settles promptly. Call sites
   * that instead pass their signal to fetch() can omit this: an abort makes
   * the read reject with an AbortError, which propagates to the caller.
   */
  signal?: AbortSignal
  /**
   * Called for each `data: ` event left in the buffer when the stream ends
   * without a final newline. When omitted, that trailing partial line is
   * dropped — the behavior of most of the inline readers this replaces.
   */
  onTrailingEvent?: (event: T) => void
  /**
   * Rethrow exceptions raised by onEvent instead of skipping the event. The
   * inline readers this helper replaces wrapped their whole per-event handler
   * in the same try/catch as JSON.parse, so swallowing handler errors and
   * continuing with the next event is the default.
   */
  rethrowEventErrors?: boolean
}

/**
 * Reads a fetch Response body as a server-sent-events stream.
 *
 * Decodes UTF-8 incrementally (multi-byte characters may be split across
 * chunks), buffers partial lines across chunks, parses the payload of each
 * complete `data: ` line as JSON, and dispatches every parsed payload to
 * `onEvent`. Non-`data:` lines (comments, blank event separators) and lines
 * whose payload is not valid JSON are silently ignored, matching how every
 * stream consumer in the app already behaved. A response without a body is a
 * no-op. The reader's lock is released when the stream ends or fails.
 */
export async function readSseStream<T = unknown>(
  response: Response,
  onEvent: (event: T) => void | Promise<void>,
  options?: ReadSseStreamOptions<T>,
): Promise<void> {
  const signal = options?.signal
  if (signal?.aborted) return
  const reader = response.body?.getReader()
  if (!reader) return

  const decoder = new TextDecoder()
  let buffer = ''

  const parse = (line: string): { event: T } | null => {
    if (!line.startsWith('data: ')) return null
    try {
      return { event: JSON.parse(line.slice(6)) as T }
    } catch {
      return null // malformed JSON is skipped, as every call site did
    }
  }

  // Dispatch synchronously for synchronous handlers (a Promise is returned
  // only when the handler itself returns one), so all events in a chunk are
  // handled in one task exactly like the inline readers this replaces.
  const dispatch = (event: T): Promise<void> | undefined => {
    if (options?.rethrowEventErrors) {
      const result = onEvent(event)
      return result instanceof Promise ? result : undefined
    }
    try {
      const result = onEvent(event)
      // The handler threw for this event (sync or async); skip it and keep
      // streaming, the same as the inline readers whose try/catch spanned
      // the handler.
      return result instanceof Promise ? result.catch(() => {}) : undefined
    } catch {
      return undefined
    }
  }

  const cancel = () => {
    void reader.cancel().catch(() => { /* stream already closed */ })
  }
  signal?.addEventListener('abort', cancel, { once: true })

  try {
    while (!signal?.aborted) {
      const { done, value } = await reader.read()
      if (signal?.aborted) return
      buffer += decoder.decode(value, { stream: !done })
      const lines = buffer.split('\n')
      buffer = lines.pop() ?? ''
      for (const line of lines) {
        if (signal?.aborted) return
        const parsed = parse(line)
        if (parsed) {
          const pending = dispatch(parsed.event)
          if (pending) await pending
        }
      }
      if (done) {
        const onTrailingEvent = options?.onTrailingEvent
        if (onTrailingEvent && buffer) {
          if (signal?.aborted) return
          const parsed = parse(buffer)
          if (parsed) onTrailingEvent(parsed.event)
        }
        break
      }
    }
  } finally {
    signal?.removeEventListener('abort', cancel)
    reader.releaseLock()
  }
}
