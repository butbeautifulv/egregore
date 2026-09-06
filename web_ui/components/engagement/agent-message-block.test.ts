import { describe, expect, test } from "bun:test"

import { shouldShowStructuredFinding } from "@/components/engagement/agent-message-block"
import { createChatEntry } from "@/lib/engagement-chat-state"

describe("shouldShowStructuredFinding", () => {
  test("hides structured finding while buffer has streamed text", () => {
    const entry = createChatEntry("job-1", "consultant")
    entry.buffer = "partial answer"
    entry.streaming = false

    expect(shouldShowStructuredFinding(entry, { summary: "full answer" })).toBe(false)
  })

  test("shows structured finding when no streamed text exists", () => {
    const entry = createChatEntry("job-1", "consultant")

    expect(shouldShowStructuredFinding(entry, { summary: "full answer" })).toBe(true)
  })

  test("hides structured finding while streaming", () => {
    const entry = createChatEntry("job-1", "consultant")
    entry.streaming = true

    expect(shouldShowStructuredFinding(entry, { summary: "full answer" })).toBe(false)
  })

  test("hides structured finding while planner contentPending", () => {
    const entry = createChatEntry("planner:eng-1", "planner")
    entry.contentPending = true

    expect(shouldShowStructuredFinding(entry, { personas: ["consultant"] })).toBe(false)
  })
})
