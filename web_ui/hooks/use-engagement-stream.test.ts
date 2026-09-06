import { describe, expect, test } from "bun:test"

import {
  isEngagementStreamAlive,
  resolveEngagementStreamMode,
  parseSseChunk,
  STREAM_STALE_MS,
} from "./use-engagement-stream"
import { consumeSseFrames } from "@/lib/sse"

describe("parseSseChunk", () => {
  test("extracts data lines from SSE chunk", () => {
    const payloads: string[] = []
    parseSseChunk('data: {"type":"status"}\n', (data) => payloads.push(data))
    expect(payloads).toEqual(['{"type":"status"}'])
  })

  test("preserves multiline data and accepts CRLF framing", () => {
    const { frames, remainder } = consumeSseFrames("event: update\r\ndata: first\r\ndata: second\r\n\r\n")
    expect(frames).toEqual([{ event: "update", data: "first\nsecond", id: undefined }])
    expect(remainder).toBe("")
  })

  test("retains an incomplete frame for the next stream chunk", () => {
    const { frames, remainder } = consumeSseFrames('data: {"type":"status"}')
    expect(frames).toEqual([])
    expect(remainder).toBe('data: {"type":"status"}')
  })
})

describe("isEngagementStreamAlive", () => {
  const now = 1_000_000

  test("alive when open and recent chunk", () => {
    expect(isEngagementStreamAlive("open", now - 1_000, STREAM_STALE_MS, now)).toBe(true)
  })

  test("stale when open but no bytes yet", () => {
    expect(isEngagementStreamAlive("open", 0, STREAM_STALE_MS, now)).toBe(false)
  })

  test("stale when open but chunk too old", () => {
    expect(isEngagementStreamAlive("open", now - STREAM_STALE_MS - 1, STREAM_STALE_MS, now)).toBe(
      false,
    )
  })

  test("not alive when connecting", () => {
    expect(isEngagementStreamAlive("connecting", now - 1, STREAM_STALE_MS, now)).toBe(false)
  })
})

describe("resolveEngagementStreamMode", () => {
  const now = 1_000_000

  test("labels a healthy stream as live", () => {
    expect(
      resolveEngagementStreamMode({ enabled: true, status: "open", reconnecting: false, lastChunkAt: now - 1, now }),
    ).toBe("live")
  })

  test("labels an open but silent stream as stale", () => {
    expect(
      resolveEngagementStreamMode({ enabled: true, status: "open", reconnecting: false, lastChunkAt: 0, now }),
    ).toBe("stale")
  })

  test("distinguishes an initial connection from a reconnect", () => {
    expect(
      resolveEngagementStreamMode({ enabled: true, status: "connecting", reconnecting: false, lastChunkAt: 0, now }),
    ).toBe("connecting")
    expect(
      resolveEngagementStreamMode({ enabled: true, status: "error", reconnecting: true, lastChunkAt: 0, now }),
    ).toBe("reconnecting")
  })
})
