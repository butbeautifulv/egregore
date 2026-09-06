import { isPlainObject } from "@/lib/json-display"

export const PROFILE_MARKERS = new Set([
  "summary",
  "finding",
  "topic",
  "evidence",
  "risk_level",
  "severity",
  "priority",
  "analysis",
  "message",
  "data_gaps",
  "recommendations",
  "recommended_actions",
  "recommended_remediation",
  "mitre_tactics",
  "mitre_techniques",
  "telemetry_level",
  "confidence",
  "affected_assets",
  "affected_systems",
  "timeline",
  "references",
  "finding_type",
  "attack_phase",
  "ttl",
  "hypothesis",
  "hunt_status",
  "technique_ids",
  "detection_gaps",
  "actor_profile",
  "ttps",
  "iocs",
  "recon_indicators",
  "identity_asset",
  "attack_path",
  "credential_indicators",
  "lateral_movement_stage",
  "artifacts",
  "containment_status",
  "eradication_steps",
  "forensic_confidence",
  "cloud_provider",
  "resource_id",
  "misconfig_type",
  "blast_radius",
  "remediation",
  "framework",
  "control_id",
  "compliance_status",
  "gaps",
  "reproduction_steps",
  "incident_id",
  "related_findings",
  "kill_chain_phases_completed",
  "attack_coverage_map",
  "recommended_atomic_tests",
  "d3fend_controls",
])

/** @deprecated Use PROFILE_MARKERS — kept for existing imports */
export const FINDING_MARKERS = PROFILE_MARKERS

export function formatFindingField(key: string): string {
  return key
    .replace(/_/g, " ")
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

const META_KEYS = new Set(["persona", "job_id", "agent", "event_id", "correlation_id", "tenant_id", "sandbox_id"])

export function findingBody(item: unknown): Record<string, unknown> {
  if (!isPlainObject(item)) return {}
  const nested = item.finding
  if (isPlainObject(nested)) return nested
  return item
}

export function findingEnvelope(item: Record<string, unknown>): {
  body: Record<string, unknown>
  evidenceManifest?: Record<string, unknown>
} {
  const body = findingBody(item)
  const manifest = item.evidence_manifest
  return {
    body,
    evidenceManifest: isPlainObject(manifest) ? manifest : undefined,
  }
}

export function hasFindingValue(value: unknown): boolean {
  if (value === undefined || value === null || value === "") return false
  if (Array.isArray(value)) return value.length > 0
  if (isPlainObject(value)) return Object.keys(value).length > 0
  return true
}

export function isDisplayableFindingKey(key: string): boolean {
  return !META_KEYS.has(key) && key !== "raw_response" && key !== "evidence_manifest"
}

export function mergeFindingContext(
  body: Record<string, unknown>,
  evidenceManifest?: Record<string, unknown>,
): Record<string, unknown> {
  if (!evidenceManifest) return body
  const merged = { ...body }
  if (!hasFindingValue(merged.telemetry_level) && evidenceManifest.telemetry_level) {
    merged.telemetry_level = evidenceManifest.telemetry_level
  }
  if (!hasFindingValue(merged.data_gaps) && evidenceManifest.data_gaps) {
    merged.data_gaps = evidenceManifest.data_gaps
  }
  if (!hasFindingValue(merged.mitre_techniques) && evidenceManifest.suggested_mitre_techniques) {
    merged.mitre_techniques = evidenceManifest.suggested_mitre_techniques
  }
  if (!hasFindingValue(merged.evidence) && evidenceManifest.observations) {
    merged.evidence = evidenceManifest.observations
  }
  return merged
}

const CONSULTANT_PROSE_PERSONAS = new Set(["consultant", "initial_qa", "follow_up_qa"])

export function isConsultantProsePersona(persona?: string): boolean {
  if (!persona) return false
  return CONSULTANT_PROSE_PERSONAS.has(persona)
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0)
}

/** Markdown prose for consultant QA findings (summary, recommendations, raw_response). */
export function findingToMarkdownProse(
  finding: Record<string, unknown>,
  persona?: string,
): string {
  if (!isConsultantProsePersona(persona)) return ""
  const data = findingBody(finding.finding ?? finding)
  const parts: string[] = []

  const summary = String(data.summary ?? data.finding ?? data.topic ?? "").trim()
  if (summary) parts.push(summary)

  const recommendations = asStringList(data.recommendations ?? data.recommended_actions)
  if (recommendations.length) {
    parts.push(recommendations.map((item) => `- ${item}`).join("\n"))
  }

  const raw = String(data.raw_response ?? "").trim()
  if (raw && raw !== summary) {
    parts.push(raw)
  }

  return parts.join("\n\n").trim()
}

/** Keep the latest finding per persona (bus retries append newer entries). */
export function dedupeFindingsByPersona(findings: Record<string, unknown>[]): Record<string, unknown>[] {
  const seen = new Set<string>()
  const result: Record<string, unknown>[] = []
  for (let index = findings.length - 1; index >= 0; index -= 1) {
    const item = findings[index]
    const persona = typeof item.persona === "string" ? item.persona.trim() : ""
    const key = persona || `__anonymous_${index}`
    if (seen.has(key)) continue
    seen.add(key)
    result.unshift(item)
  }
  return result
}
