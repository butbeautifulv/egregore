"use client"

import { useEffect, useRef, useState } from "react"

import {
  createApiConnectTimeout,
  engagementStreamUrl,
  mergeAbortSignals,
  streamRequestHeaders,
  type EngagementStreamEvent,
} from "@/lib/api-client"
import { consumeSseFrames, INITIAL_SSE_BACKOFF_MS, MAX_SSE_BACKOFF_MS, readSseBody } from "@/lib/sse"

export const STREAM_STALE_MS = 15_000

export type StreamStatus = "connecting" | "open" | "closed" | "error"
export type EngagementStreamMode = "disabled" | "connecting" | "live" | "stale" | "reconnecting"

export function parseSseChunk(chunk: string, onData: (data: string) => void) {
  const parsed = chunk.endsWith("\n\n") ? chunk : `${chunk}\n\n`
  consumeSseFrames(parsed).frames.forEach((item) => onData(item.data))
}

export function isEngagementStreamAlive(
  status: StreamStatus,
  lastChunkAt: number,
  staleMs = STREAM_STALE_MS,
  now = Date.now(),
): boolean {
  return status === "open" && lastChunkAt > 0 && now - lastChunkAt < staleMs
}

export function resolveEngagementStreamMode({
  enabled,
  status,
  reconnecting,
  lastChunkAt,
  now = Date.now(),
}: {
  enabled: boolean
  status: StreamStatus
  reconnecting: boolean
  lastChunkAt: number
  now?: number
}): EngagementStreamMode {
  if (!enabled || status === "closed") return "disabled"
  if (status === "connecting" || status === "error") {
    return reconnecting || status === "error" ? "reconnecting" : "connecting"
  }
  return isEngagementStreamAlive(status, lastChunkAt, STREAM_STALE_MS, now) ? "live" : "stale"
}

export function useEngagementStream(
  engagementId: string,
  onEvent?: (event: EngagementStreamEvent) => void,
  enabled = true,
  tenantId = "default",
) {
  const [status, setStatus] = useState<StreamStatus>("connecting")
  const [lastChunkAt, setLastChunkAt] = useState(0)
  const [lastEventAt, setLastEventAt] = useState(0)
  const [reconnecting, setReconnecting] = useState(false)
  const onEventRef = useRef(onEvent)

  useEffect(() => {
    onEventRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    let cancelled = false
    let backoff = INITIAL_SSE_BACKOFF_MS
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null
    let abortController: AbortController | null = null

    async function connect() {
      if (cancelled) return
      abortController?.abort()
      abortController = new AbortController()
      const connectTimeout = createApiConnectTimeout()
      setStatus("connecting")
      setLastChunkAt(0)
      setLastEventAt(0)

      try {
        const response = await fetch(engagementStreamUrl(engagementId, tenantId), {
          headers: {
            Accept: "text/event-stream",
            ...streamRequestHeaders(),
          },
          credentials: "include",
          cache: "no-store",
          signal: mergeAbortSignals([abortController.signal, connectTimeout.signal]),
        })
        connectTimeout.clear()

        if (!response.ok || !response.body) {
          throw new Error(`SSE HTTP ${response.status}`)
        }

        backoff = INITIAL_SSE_BACKOFF_MS
        setReconnecting(false)
        setStatus("open")

        await readSseBody(response.body, {
          onChunk: () => setLastChunkAt(Date.now()),
          onFrame: ({ data }) => {
            try {
              const parsed = JSON.parse(data) as EngagementStreamEvent
              setLastEventAt(Date.now())
              onEventRef.current?.(parsed)
            } catch {
              // ignore malformed payloads
            }
          },
        })

        if (!cancelled) {
          setStatus("error")
          reconnectTimer = setTimeout(() => {
            setReconnecting(true)
            backoff = Math.min(backoff * 2, MAX_SSE_BACKOFF_MS)
            void connect()
          }, backoff)
        }
      } catch (exc) {
        connectTimeout.clear()
        if (cancelled || (exc instanceof DOMException && exc.name === "AbortError")) {
          return
        }
        setStatus("error")
        reconnectTimer = setTimeout(() => {
          setReconnecting(true)
          backoff = Math.min(backoff * 2, MAX_SSE_BACKOFF_MS)
          void connect()
        }, backoff)
      }
    }

    void (async () => {
      if (!enabled || !engagementId) {
        setStatus("closed")
        setLastChunkAt(0)
        setLastEventAt(0)
        setReconnecting(false)
        return
      }
      await connect()
    })()

    return () => {
      cancelled = true
      setStatus("closed")
      setLastChunkAt(0)
      setLastEventAt(0)
      if (reconnectTimer) clearTimeout(reconnectTimer)
      abortController?.abort()
    }
  }, [engagementId, enabled, tenantId])

  return {
    status,
    connected: status === "open",
    lastChunkAt,
    lastEventAt,
    streamAlive: isEngagementStreamAlive(status, lastChunkAt),
    streamMode: resolveEngagementStreamMode({ enabled, status, reconnecting, lastChunkAt }),
  }
}
