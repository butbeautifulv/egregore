import { afterEach, describe, expect, mock, test } from "bun:test"

import {
  createSsePassthroughBody,
  isEventStreamRequest,
  proxyToEgregoreApi,
  SSE_RESPONSE_HEADERS,
} from "./egregore-proxy"

mock.module("@/lib/auth/server-session", () => ({
  getServerSession: async () => null,
}))

const originalFetch = globalThis.fetch

afterEach(() => {
  globalThis.fetch = originalFetch
})

describe("isEventStreamRequest", () => {
  test("detects text/event-stream accept header", () => {
    const request = new Request("http://localhost/api", {
      headers: { Accept: "text/event-stream" },
    })
    expect(isEventStreamRequest(request)).toBe(true)
  })
})

describe("createSsePassthroughBody", () => {
  test("forwards chunks incrementally before upstream closes", async () => {
    const encoder = new TextEncoder()
    const upstream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode("data: one\n\n"))
        setTimeout(() => {
          controller.enqueue(encoder.encode("data: two\n\n"))
          controller.close()
        }, 30)
      },
    })

    const reader = createSsePassthroughBody(upstream).getReader()
    const first = await reader.read()
    expect(new TextDecoder().decode(first.value)).toContain("data: one")

    const second = await reader.read()
    expect(new TextDecoder().decode(second.value)).toContain("data: two")
  })
})

describe("proxyToEgregoreApi SSE", () => {
  test("sets anti-buffer headers and streams body incrementally", async () => {
    const encoder = new TextEncoder()
    globalThis.fetch = mock(async () => {
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode("data: first\n\n"))
          setTimeout(() => {
            controller.enqueue(encoder.encode("data: second\n\n"))
            controller.close()
          }, 30)
        },
      })
      return new Response(body, {
        status: 200,
        headers: { "content-type": "text/event-stream" },
      })
    }) as unknown as typeof fetch

    const request = new Request("http://localhost:3000/api/egregore/v1/engagements/eng-1/stream", {
      headers: { Accept: "text/event-stream" },
    })
    const response = await proxyToEgregoreApi(request, ["v1", "engagements", "eng-1", "stream"])

    expect(response.status).toBe(200)
    expect(response.headers.get("Cache-Control")).toBe(SSE_RESPONSE_HEADERS["Cache-Control"])
    expect(response.headers.get("X-Accel-Buffering")).toBe("no")

    const reader = response.body!.getReader()
    const first = await reader.read()
    expect(new TextDecoder().decode(first.value)).toContain("data: first")

    const second = await reader.read()
    expect(new TextDecoder().decode(second.value)).toContain("data: second")
  })
})
