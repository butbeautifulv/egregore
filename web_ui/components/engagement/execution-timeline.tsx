"use client"

import type { AgentChatEntry, JobSummary } from "@/lib/types"
import { Badge } from "@/vendor/gui/ui/badge"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/vendor/gui/ui/collapsible"

type TimelineStatus = "pending" | "running" | "approval" | "completed" | "failed"

export type ExecutionTimelineItem = {
  id: string
  persona: string
  status: TimelineStatus
}

function timelineStatus(job: JobSummary | undefined, entry: AgentChatEntry | undefined): TimelineStatus {
  if (entry?.hitl?.status === "pending" || job?.status === "awaiting_approval") return "approval"
  if (entry?.jobError || job?.status === "failed") return "failed"
  if (entry?.streaming || job?.status === "running") return "running"
  if (job?.status === "completed") return "completed"
  return "pending"
}

export function buildExecutionTimeline(
  jobs: JobSummary[],
  entries: AgentChatEntry[],
): ExecutionTimelineItem[] {
  const entriesById = new Map(entries.map((entry) => [entry.jobId, entry]))
  const known = new Set<string>()
  const timeline = jobs.map((job) => {
    known.add(job.job_id)
    return {
      id: job.job_id,
      persona: job.persona || "agent",
      status: timelineStatus(job, entriesById.get(job.job_id)),
    }
  })

  for (const entry of entries) {
    if (known.has(entry.jobId)) continue
    timeline.push({
      id: entry.jobId,
      persona: entry.persona,
      status: timelineStatus(undefined, entry),
    })
  }
  return timeline
}

const STATUS_COPY: Record<TimelineStatus, string> = {
  pending: "queued",
  running: "running",
  approval: "awaiting approval",
  completed: "completed",
  failed: "failed",
}

export function ExecutionTimeline({ jobs, entries }: { jobs: JobSummary[]; entries: AgentChatEntry[] }) {
  const timeline = buildExecutionTimeline(jobs, entries)
  if (!timeline.length) return null

  return (
    <Collapsible className="border-t px-4 py-2">
      <CollapsibleTrigger className="text-muted-foreground text-xs underline-offset-2 hover:underline">
        Execution timeline ({timeline.length})
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-2 flex flex-wrap gap-2">
        {timeline.map((item) => (
          <Badge
            key={item.id}
            variant={item.status === "failed" ? "destructive" : item.status === "running" ? "default" : "outline"}
            title={item.id}
          >
            {item.persona} · {STATUS_COPY[item.status]}
          </Badge>
        ))}
      </CollapsibleContent>
    </Collapsible>
  )
}
