import { describe, expect, test } from "bun:test"

import { buildExecutionTimeline } from "./execution-timeline"

describe("buildExecutionTimeline", () => {
  test("merges durable job state with live chat state", () => {
    const timeline = buildExecutionTimeline(
      [
        { job_id: "planner:eng-1", persona: "planner", status: "completed", session_id: "", correlation_id: "", event_id: "" },
        { job_id: "soc-1", persona: "soc", status: "running", session_id: "", correlation_id: "", event_id: "" },
      ],
      [
        {
          jobId: "soc-1", persona: "soc", buffer: "", turns: [], reasoning: null, tools: [], streaming: false,
          agentExpanded: false, jobError: "tool_error", isControlError: false,
        },
        {
          jobId: "critic:eng-1", persona: "critic", buffer: "", turns: [], reasoning: null, tools: [], streaming: true,
          agentExpanded: false, jobError: "", isControlError: false,
        },
      ],
    )

    expect(timeline).toEqual([
      { id: "planner:eng-1", persona: "planner", status: "completed" },
      { id: "soc-1", persona: "soc", status: "failed" },
      { id: "critic:eng-1", persona: "critic", status: "running" },
    ])
  })
})
