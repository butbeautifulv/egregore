"use client"

import { useEffect, useMemo, useState } from "react"

import { StructuredAnswerContent } from "@/components/engagement/structured-answer-content"
import { MessageActions } from "@/components/engagement/message-actions"
import { ReasoningBlock } from "@/components/engagement/reasoning-block"
import { ToolCallList } from "@/components/engagement/tool-call-list"
import { HitlApprovalBlock } from "@/components/engagement/hitl-approval-block"
import { Marker, MarkerContent, MarkerIcon } from "@/components/ui/marker"
import { Bubble, BubbleContent } from "@/components/ui/bubble"
import { resolveEntryCopyText, resolveEntryDisplayText } from "@/lib/chat-message-text"
import { CHAT_COLUMN_CLASS } from "@/lib/chat-layout"
import type { AgentChatEntry } from "@/lib/types"
import { Badge } from "@/vendor/gui/ui/badge"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/vendor/gui/ui/collapsible"
import { Spinner } from "@/vendor/gui/ui/spinner"

function statusLabel(entry: AgentChatEntry): string {
  if (entry.hitl?.status === "pending") return "awaiting approval"
  if (entry.streaming) return "streaming"
  if (entry.contentPending) return "planning"
  if (entry.jobError) return "failed"
  return "completed"
}

export function shouldShowStructuredFinding(
  entry: AgentChatEntry,
  finding?: Record<string, unknown>,
): boolean {
  const hasStreamedText = entry.turns.length > 0 || Boolean(entry.buffer)
  return (
    Boolean(finding) &&
    !entry.streaming &&
    !entry.contentPending &&
    !hasStreamedText &&
    !entry.jobError &&
    !entry.isControlError
  )
}

export function AgentMessageBlock({
  entry,
  finding,
  defaultOpen,
  autoApprovePersonas,
}: {
  entry: AgentChatEntry
  finding?: Record<string, unknown>
  defaultOpen?: boolean
  autoApprovePersonas?: Set<string>
}) {
  const [reasoningOpen, setReasoningOpen] = useState(
    defaultOpen ?? (entry.streaming || entry.agentExpanded),
  )
  const label = statusLabel(entry)
  const hasTools = entry.tools.length > 0
  const hasReasoning = Boolean(entry.reasoning)
  const displayText = resolveEntryDisplayText(entry)
  const showStructuredFinding = shouldShowStructuredFinding(entry, finding)
  const showPlanning =
    entry.persona === "planner" &&
    (entry.contentPending || entry.streaming) &&
    !displayText.trim()
  const copyText = useMemo(() => resolveEntryCopyText(entry, finding), [entry, finding])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- auto-expands on new streaming, one-way (doesn't force-close on stream end)
    if (entry.streaming) setReasoningOpen(true)
  }, [entry.streaming])

  return (
    <div className={`group/message ${CHAT_COLUMN_CLASS}`}>
      <div className="flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <Badge variant="secondary">{entry.persona}</Badge>
          <Badge variant={entry.streaming || entry.contentPending ? "default" : "outline"} className="text-[10px]">
            {label}
          </Badge>
        </div>

        {hasTools ? <ToolCallList tools={entry.tools} /> : null}

        <HitlApprovalBlock
          entry={entry}
          autoApprove={autoApprovePersonas?.has(entry.persona) ?? false}
        />

        {hasReasoning ? (
          <Collapsible open={reasoningOpen} onOpenChange={setReasoningOpen}>
            <CollapsibleTrigger className="text-muted-foreground text-xs underline-offset-2 hover:underline">
              {reasoningOpen ? "Hide reasoning" : "Show reasoning"}
            </CollapsibleTrigger>
            <CollapsibleContent className="flex flex-col gap-2">
              <ReasoningBlock reasoning={entry.reasoning} />
            </CollapsibleContent>
          </Collapsible>
        ) : null}

        <Bubble variant="muted" className="max-w-full">
          <BubbleContent className="text-sm leading-7">
            {showPlanning ? (
              <Marker role="status">
                <MarkerIcon>
                  <Spinner />
                </MarkerIcon>
                <MarkerContent className="shimmer">Planning…</MarkerContent>
              </Marker>
            ) : (
              <StructuredAnswerContent
                text={displayText}
                finding={showStructuredFinding ? finding : undefined}
                streaming={entry.streaming || entry.contentPending}
                persona={entry.persona}
              />
            )}
          </BubbleContent>
        </Bubble>

        {!entry.streaming && entry.isControlError ? (
          <p className="text-destructive text-xs">{entry.jobError || "Control error"}</p>
        ) : null}
        {!entry.streaming && entry.jobError && !displayText && !entry.isControlError ? (
          <p className="text-destructive text-xs">{entry.jobError}</p>
        ) : null}

        {(entry.jobError || entry.hitl?.status === "pending") ? (
          <p className="text-muted-foreground text-[10px]">Job: {entry.jobId}</p>
        ) : null}

        {!entry.streaming && !entry.contentPending && copyText ? (
          <MessageActions text={copyText} />
        ) : null}
      </div>
    </div>
  )
}
