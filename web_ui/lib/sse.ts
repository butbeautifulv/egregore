export const INITIAL_SSE_BACKOFF_MS = 1_000
export const MAX_SSE_BACKOFF_MS = 30_000

export type SseFrame = {
  data: string
  event?: string
  id?: string
}

/**
 * Splits complete SSE frames from a decoded text buffer. The remainder stays
 * untouched so callers can append the next ReadableStream chunk safely.
 */
export function consumeSseFrames(buffer: string): {
  frames: SseFrame[]
  remainder: string
} {
  const parts = buffer.split(/\r?\n\r?\n/)
  const remainder = parts.pop() ?? ""
  const frames: SseFrame[] = []

  for (const part of parts) {
    const data: string[] = []
    let event: string | undefined
    let id: string | undefined

    for (const line of part.split(/\r?\n/)) {
      if (!line || line.startsWith(":")) continue
      const separator = line.indexOf(":")
      const field = separator === -1 ? line : line.slice(0, separator)
      const value = separator === -1 ? "" : line.slice(separator + 1).replace(/^ /, "")
      if (field === "data") data.push(value)
      if (field === "event") event = value
      if (field === "id") id = value
    }

    if (data.length > 0) frames.push({ data: data.join("\n"), event, id })
  }

  return { frames, remainder }
}

export async function readSseBody(
  body: ReadableStream<Uint8Array>,
  options: {
    onChunk?: () => void
    onFrame: (frame: SseFrame) => void
  },
): Promise<void> {
  const reader = body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      if (!value?.byteLength) continue
      options.onChunk?.()
      buffer += decoder.decode(value, { stream: true })
      const consumed = consumeSseFrames(buffer)
      buffer = consumed.remainder
      consumed.frames.forEach(options.onFrame)
    }

    buffer += decoder.decode()
    consumeSseFrames(`${buffer}\n\n`).frames.forEach(options.onFrame)
  } finally {
    reader.releaseLock()
  }
}
