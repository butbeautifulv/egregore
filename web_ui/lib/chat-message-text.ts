import { formatFindingText } from "@/lib/engagement-chat-state"
import { findingBody, findingToMarkdownProse } from "@/lib/finding-display"
import type { AgentChatEntry } from "@/lib/types"

function proseFromFinding(finding?: Record<string, unknown>, persona?: string): string {
  if (!finding) return ""
  const markdown = findingToMarkdownProse(finding, persona)
  if (markdown) return markdown
  const data = findingBody(finding.finding ?? finding)
  const summary = String(data.summary ?? data.topic ?? data.finding ?? "").trim()
  if (summary) return summary
  return formatFindingText(finding.finding ?? finding)
}

export function resolveEntryDisplayText(entry: AgentChatEntry): string {
  const parts = [...entry.turns]
  if (entry.buffer?.trim()) parts.push(entry.buffer.trim())
  return parts.join("\n\n").trim()
}

export function resolveEntryCopyText(
  entry: AgentChatEntry,
  finding?: Record<string, unknown>,
): string {
  const display = resolveEntryDisplayText(entry)
  if (display) return display
  return proseFromFinding(finding, entry.persona)
}
