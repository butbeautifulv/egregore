"use client"

import { FindingContent } from "@/components/engagement/finding-content"
import { MarkdownContent } from "@/components/engagement/markdown-content"
import { JsonPayloadView } from "@/components/json-payload-view"
import { PlannerPlanView } from "@/components/planner-plan-view"
import { findingEnvelope, findingToMarkdownProse, isConsultantProsePersona } from "@/lib/finding-display"
import {
  isFindingPayload,
  isIncompleteJsonBuffer,
  isPlainObject,
  isPlannerPlanPayload,
  parseJsonMaybe,
} from "@/lib/json-display"
import { Spinner } from "@/vendor/gui/ui/spinner"

function ComposingAnswer({ label = "Composing answer…" }: { label?: string }) {
  return (
    <div className="text-foreground flex items-center gap-2 text-sm">
      <Spinner className="size-4" />
      <span className="shimmer">{label}</span>
    </div>
  )
}

export function StructuredAnswerContent({
  text,
  finding,
  streaming,
  persona,
}: {
  text: string
  finding?: Record<string, unknown> | null
  streaming?: boolean
  persona?: string
}) {
  if (finding && isPlainObject(finding)) {
    const prose = findingToMarkdownProse(finding, persona)
    if (prose) {
      return <MarkdownContent>{prose}</MarkdownContent>
    }
    const { body, evidenceManifest } = findingEnvelope(finding)
    if (isPlannerPlanPayload(body)) {
      return <PlannerPlanView data={body} />
    }
    if (isFindingPayload(body)) {
      return <FindingContent data={body} evidenceManifest={evidenceManifest} />
    }
    return <JsonPayloadView data={body} />
  }

  const trimmed = text.trim()
  if (!trimmed) {
    if (streaming) {
      return <ComposingAnswer label={persona === "planner" ? "Planning…" : "Composing answer…"} />
    }
    return null
  }

  if (streaming && isIncompleteJsonBuffer(trimmed) && isConsultantProsePersona(persona)) {
    return <ComposingAnswer />
  }

  const parsed = parseJsonMaybe(trimmed)
  if (parsed && isPlainObject(parsed)) {
    const { body, evidenceManifest } = findingEnvelope(parsed)
    if (isPlannerPlanPayload(body)) {
      return <PlannerPlanView data={body} />
    }
    const prose = findingToMarkdownProse(parsed, persona)
    if (prose) {
      return <MarkdownContent>{prose}</MarkdownContent>
    }
    if (isFindingPayload(body)) {
      return <FindingContent data={body} evidenceManifest={evidenceManifest} />
    }
    return <JsonPayloadView data={parsed} />
  }

  return <MarkdownContent>{text}</MarkdownContent>
}
