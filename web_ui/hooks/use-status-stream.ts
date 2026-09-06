"use client"

import { useEffect, useRef, useState } from "react"

import { createApiConnectTimeout, mergeAbortSignals, statusStreamUrl, streamRequestHeaders } from "@/lib/api-client"
import { INITIAL_SSE_BACKOFF_MS, MAX_SSE_BACKOFF_MS, readSseBody } from "@/lib/sse"
import type { StatusStreamEvent } from "@/lib/types"

export type StreamStatus = "connecting" | "open" | "closed" | "error"

export function useStatusStream(onEvent?: (event: StatusStreamEvent) => void) {
  const [events, setEvents] = useState<StatusStreamEvent[]>([])
  const [status, setStatus] = useState<StreamStatus>("connecting")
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
      if (cancelled) {
        return
      }
      abortController?.abort()
      abortController = new AbortController()
      const connectTimeout = createApiConnectTimeout()
      setStatus("connecting")

      try {
        const response = await fetch(statusStreamUrl(), {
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
        setStatus("open")

        await readSseBody(response.body, {
          onFrame: ({ data }) => {
            try {
              const parsed = JSON.parse(data) as StatusStreamEvent
              if (parsed.kind === "heartbeat") return
              setEvents((current) => [...current.slice(-199), parsed])
              onEventRef.current?.(parsed)
            } catch {
              // ignore malformed payloads
            }
          },
        })

        if (!cancelled) {
          setStatus("error")
          reconnectTimer = setTimeout(() => {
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
          backoff = Math.min(backoff * 2, MAX_SSE_BACKOFF_MS)
          void connect()
        }, backoff)
      }
    }

    void connect()

    return () => {
      cancelled = true
      setStatus("closed")
      if (reconnectTimer) {
        clearTimeout(reconnectTimer)
      }
      abortController?.abort()
    }
  }, [])

  return { events, status, connected: status === "open" }
}
