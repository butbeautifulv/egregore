import { describe, expect, test } from "bun:test"

import { isIncompleteJsonBuffer } from "@/lib/json-display"

describe("isIncompleteJsonBuffer", () => {
  test("detects partial JSON object", () => {
    expect(isIncompleteJsonBuffer('{"summary": "hel')).toBe(true)
  })

  test("returns false for complete JSON", () => {
    expect(isIncompleteJsonBuffer('{"summary":"done"}')).toBe(false)
  })

  test("returns false for plain prose", () => {
    expect(isIncompleteJsonBuffer("Hello world")).toBe(false)
  })
})
