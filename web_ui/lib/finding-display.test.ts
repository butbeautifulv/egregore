import { describe, expect, test } from "bun:test"

import { findingToMarkdownProse, isConsultantProsePersona } from "@/lib/finding-display"

describe("isConsultantProsePersona", () => {
  test("matches consultant personas", () => {
    expect(isConsultantProsePersona("consultant")).toBe(true)
    expect(isConsultantProsePersona("soc")).toBe(false)
  })
})

describe("findingToMarkdownProse", () => {
  test("formats consultant finding as markdown prose", () => {
    const prose = findingToMarkdownProse(
      {
        summary: "Primary risk is exposed admin port.",
        recommendations: ["Close port 22", "Enable MFA"],
      },
      "consultant",
    )
    expect(prose).toContain("Primary risk")
    expect(prose).toContain("- Close port 22")
  })

  test("returns empty for non-consultant persona", () => {
    expect(
      findingToMarkdownProse({ summary: "Alert" }, "soc"),
    ).toBe("")
  })
})
