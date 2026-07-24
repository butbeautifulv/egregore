# Microservices Split — Active Plan

> Full history, investigations, and reasoning behind every decision below live in
> [`docs/MSP_BACKLOG.md`](MSP_BACKLOG.md). Read [`docs/MSP_START_HERE.md`](MSP_START_HERE.md)
> first if this is a new session. This file is the current to-do list only — strict, to the point,
> no narrative. When an item below is done, move its summary to `MSP_BACKLOG.md` and delete it from
> here.

## Current state (as of 2026-07-23)

Six independent backend packages, no shared package between any of them (deliberate duplication,
`MSP_BACKLOG.md` §18):

| Package | Status |
|---|---|
| `backend/api/` | Deployed (k3s + local), CI-complete |
| `backend/worker/` | **Retired on k3s** (`replicas: 0`); kept for rollback |
| `backend/tool-gateway/` | Deployed, CI-complete |
| `backend/model-gateway/` | Image + opt-in Helm workload, wired into `agent-runtime` (selectable, not default; Model Gateway CI green) |
| `backend/agent-runtime/` | Deployed as k3s Batch Job executor (`MSP_BACKLOG.md` §68) |
| `backend/dispatcher/` | Deployed on k3s (`EXECUTION_BACKEND=k8s`, `MSP_BACKLOG.md` §68) |

`backend/worker/` monolith is scaled to 0 on offline k3s; dispatcher + agent-runtime Jobs are the
production path. Local dev still supports worker monolith and `dev-dispatcher-split.sh`.

---

## §1 — Remaining work to make the split real

**Goal**: `dispatcher` and `agent-runtime` run as genuinely separate, connected services, and the
agent core behind `agent-runtime` can be swapped for a different implementation without touching
`dispatcher` — "switch core to any agent on the market, inside a safe system."

1. **Deploy bootstrap for `docker`/`k8s` `ExecutionBackend` modes.** `subprocess`/same-host mode is
   proven (`MSP_BACKLOG.md` §56). **`k8s` mode is deployed on offline P30** (`MSP_BACKLOG.md` §68):
   dispatcher Deployment + agent-runtime Batch Jobs + Helm/RBAC/Kaniko split images. **Docker mode
   is live-proven locally** (`MSP_BACKLOG.md` §81): Compose profiles `docker-execution` +
   `image-build`; default/GHCR + corp dispatcher images no longer ship the Docker CLI (Trivy
   `container-scan (dispatcher)` green — runs `30077366483` / `30077527976`); opt-in
   `Dockerfile.dispatcher.docker-execution` keeps the pinned CLI for the Compose profile only
   (deliberately **not** in the Release Gate `container-scan` matrix — privilege-shaped local
   profile). Live job `soc-docker-proof-*` ran via `docker run` child of
   `cxado/egregore-agent-runtime:docker-execution`, reached `job_finished` with a parseable
   RunResult (LLM auth failure is an application outcome, not an IPC/parse break). Still opt-in /
   not the default stack (socket = host-root-equivalent). `MSP_BACKLOG.md` §52.4, §52.5, §74, §81.
2. **HITL pause/resume redesign for the cross-process case.** Design (`§35`, refuse-then-retry
   with an approval token) is built both sides for the LangGraph path and **proven live end to end**
   (`§61` approve; `§83` reject + dual-check): `tool-gateway` classifies risk and mints/verifies
   approval tokens (`§58`); `worker`/`agent-runtime`'s `SecurityMiddleware` notices a gateway
   `hitl_required` refusal after `handler(request)` returns, pauses with `interrupt()` there,
   persists the pause to Postgres, and retries with the token on approval (`§59`) — or fail-closes
   on reject without tool exec / token retry (`§83`). Live approve also fixed wire DTOs dropping
   fields (`§61.2`); live reject fixed `aresume` omitting `sandbox_tools` so resume bypassed the
   gateway (`§83` / `a5800c1`). Dual-check lived (`§83`): with both middleware checks active,
   **pre-handler** paused first for `python_sandbox` (gateway path not reached). MinimalReact
   routes tools through tool-gateway when `USE_TOOL_GATEWAY` / injected `sandbox_tools` / mcp
   fallback apply, and fail-closes on gateway HITL markers without resume (`§84`) — job-path
   injection already existed; residual was local `tool_registry` bypass + marker handling.
   `TOOL_HITL_MODE` product default is **enforce** (Settings + Helm chart + `.env.example`) via
   `MSP_BACKLOG.md` §86 — offline overlay was already enforce. UI/dispatcher-split HITL smoke
   closed via `MSP_BACKLOG.md` §85. MinimalReact HITL pause/resume via Redis checkpoint + job
   store closed via `MSP_BACKLOG.md` §87 (`AGENT_RUNNER_IMPL=react` process-local; default still
   `langgraph`). **Still open:** multi-persona/concurrent. `MSP_BACKLOG.md` §35, §58, §59, §61,
   §83, §84, §85, §86, §87.
3. **Sandbox isolation beyond K8s/Docker** (gVisor `runtimeClassName`, Kata Containers) — documented
   only, zero code. Only after item 1 is stable. `MSP_BACKLOG.md` §22.5.

---

## §2 — Everything else, by theme (independent of §1)

### Core architecture / domain
- **§8.4's "core hardcodes SOC domain" cross-cutting refactor is DONE, all 6 points closed**
  (`§62` point 3, `§63` point 4, `§64` point 5, `§70` point 2, `§71` point 1, `§72` point 6 —
  full history in `MSP_BACKLOG.md` §8/§24.1/§62/§63/§64/§70/§71/§72). Point 6's acceptance test
  (a toy non-SOC pack proving `cys_core/domain` needs zero changes) is genuinely met:
  `gaia-benchmark`'s `gaia_solver` persona turned out to already be domain-clean (zero
  SIEM/Veil/Nessus/compliance tools, generic `output_schema`) — verified end to end with a
  standalone script: `load_profile_pack_for("gaia-benchmark")` + a fresh `ToolRegistry` under
  `PROFILE_PACK_ID=gaia-benchmark` carry zero SOC tools, `schema_registry.get("SocFinding")`
  correctly raises `KeyError`. Finding this exposed one more real gap in `§63`'s own scope: 13
  SOC-specific tools (`query_siem_readonly`, `parse_sast_report`, compliance/timeline tools, etc.)
  were defined inline in `cys_core/registry/tools.py` and baked unconditionally into every pack's
  `ToolRegistry` — `§63` only gated the three *external* builder calls
  (`build_veil_tools`/`build_siem_tools`/`build_nessus_tools`), never these. Fixed in `§72`: a new
  `"cybersec-core"` tool domain, gated the same `PROFILE_PACK_ID` way, added to
  `CYBERSEC_SOC_PRODUCT.tool_domains` so the real pack's behavior is unchanged.
  **Known, explicitly-deferred residuals** (not silently swept under "done"):
  `result_validator.py`'s `"ConsultantFinding"`-literal special-casing (`§70.4`); `tool_risk`
  (`ACTION_RISK_MAPPING`) has a similar "leaks into every profile" shape but gating it alone would
  be cosmetic without also changing `classify_tool_risk_pure`'s own fallback (`§62.5`);
  `CYBERSEC_SOC_PRODUCT.personas`' 2-vs-17-persona data-completeness gap still blocks
  `cybersec-soc` itself from using the pack-filtered catalog path (`§64.1`/`§64.4`); no
  catalog-driven validation wired for `EventType`/`WorkerAgentName` beyond `str` (none existed to
  piggyback on, `§71`).
- **Semantic/long-term agent memory tier doesn't exist** — `memory_type` schema has `lesson`/
  `preference` slots, nothing ever writes them. `MSP_BACKLOG.md` §9.

### Job resilience
- **No job-level requeue on failure** — a failed job is marked `FAILED` once, sent to a write-only
  DLQ nobody consumes. Needs a decision on retry-count semantics and DLQ consumption policy.
  `MSP_BACKLOG.md` §24.2, §24.4.
- **Model-refusal handling isn't distinct from generic quality-retry** — needs a product decision.
  `MSP_BACKLOG.md` §24.2.
- **`CircuitBreaker` never extended beyond the A2A bus** to litellm/tool-gateway/infra failure
  domains. `MSP_BACKLOG.md` §24.2.
- **Soft-timeout double-publish/finalize race** — confirmed, not fixed. `MSP_BACKLOG.md` §27.6, §45.4.

### Async / performance
- **No async Postgres driver anywhere** (`psycopg` sync) — the single biggest structural lever left;
  DB concurrency is thread-pool-capped everywhere. `MSP_BACKLOG.md` §25.4, §25.5.

### Security / hardening
- **`POST /runs/{run_id}/approve-plan`** unconditionally returns 501 — wire it up or remove it.
  `MSP_BACKLOG.md` §27.6.
- **`bus_signing_key` still a plain env var** — no secrets-manager integration. `MSP_BACKLOG.md` §10.9.
- **No schema/message-type pinning with rug-pull detection** for A2A bus messages or MCP tool
  schemas. `MSP_BACKLOG.md` §10.1, §10.2, §44.
- **No separate read-only Postgres role** — needs a real `CREATE ROLE`/`GRANT` against the live
  instance. `MSP_BACKLOG.md` §11.6, §44.
- **Error format is ad-hoc, not RFC 7807** — `web_ui` has a load-bearing dependency on the current
  shape. `MSP_BACKLOG.md` §10.11, §41.3.
- **`PersistenceUnavailableError` maps to 500 instead of 503** — changing a live prod error code is
  an API-contract call. `MSP_BACKLOG.md` §21.9.
- **ReBAC doesn't scope by persona at the Tool Gateway** — needs an OpenFGA schema migration.
  `MSP_BACKLOG.md` §11.4.
- **`TOOL_SCOPE_MODE` stuck at `shadow`** — two tools missing from persona `agent.yaml` allowlists;
  needs product authority over the catalog. `MSP_BACKLOG.md` §23.5, §31.
- **`cosign` signing (`job-sign.yml`) is a non-functional stub** — needs a keyless-OIDC vs.
  `COSIGN_PRIVATE_KEY` decision. `MSP_BACKLOG.md` §41.4.
- **`.hex[:12]`/`.hex[:10]` id-generation sweep is DONE, no sites left open** — every site from
  §48.4's ~30-site list traced; only `follow_up_id` (§48) was ever actually reachable, everything
  else is safe by construction or dead code. One latent-but-not-currently-exposed landmine remains
  (`job_id` via `append_conversation_turn`) — deliberately not hardened preemptively, that's a
  systemic-fix decision for the user, not a bug fix. `MSP_BACKLOG.md` §79.

### model-gateway
- The implemented Helm workload, NetworkPolicy, and rate limiter await their own queued Release Gates.
  Operators must supply stable provider CIDRs before enabling NetworkPolicy; it cannot safely allow
  a hostname.
- No streaming support (`POST /v1/model/invoke` is request/response only) — `agent-runtime`'s
  `ModelGatewayChatModel._astream` works around this with a single-chunk fallback, not a fix.
  Emitting tokens before complete-output guardrail inspection would bypass leakage protection, so a
  real implementation needs a safe streaming protocol rather than a direct proxy.
- Per-call Redis sliding-window limiting is implemented with `off|shadow|enforce` modes
  (`08a1920`; default `shadow`). Budget tracking remains absent.
- `domain-coverage` (`--cov-fail-under=100` on `tests/domain/`) and `adversarial` jobs are now in
  Release Gate (`fe870ec`/`999d2bd`) — verified green (`30014193942`, `{"conclusion":"success"}`).
  The NetworkPolicy (`48b04b8`) and Docker execution bootstrap (`ecdb964`) Release Gate runs
  (`30014533490`, `30014310150`) both completed with only the pre-existing dispatcher Trivy scan
  red (§74) — not a regression in either feature.
- `MSP_BACKLOG.md` §29.4, §49, §54, §74.

### Product ideas (recorded, not scoped)
- **Agent-session self-looping** — event-gated self-continuation for egregore's own SOC personas,
  mirroring Claude Code's `/loop`. `MSP_BACKLOG.md` §28.

### Consultant two-phase LangGraph (landed, live-proven in dev, flag off)
- **Fixes `GRAPH_RECURSION_LIMIT` on consultant advisory jobs** — new `research`/`synthesize`
  two-node graph so tool use and structured-output emission never compete in one ReAct loop. ADR:
  `docs/adr/consultant-two-phase-graph.md`. Committed and Release-Gate-green
  (`a733954`/`27a053e`/`efd3306`/`cbc2de4`) in worker/dispatcher/agent-runtime as applicable; flag
  `CONSULTANT_TWO_PHASE_GRAPH` defaults `false` (Settings / `.env.example` / Helm / k3s untouched).
  Live-proven in dev via `scripts/dev-dispatcher-split.sh` (`EXECUTION_BACKEND=subprocess`) with
  local `backend/agent-runtime/.env` flag on — see `MSP_BACKLOG.md` §82 (evidence) and §77 (feature).

---

## Working conventions

- Commits go directly to `feature/microservice-refactoring` — no PRs, no new branches.
- New fail-closed security controls ship via an `off|shadow|enforce` mode setting defaulting to
  `shadow`, never `enforce` by default on a first pass.
- This is a "duplicate everything" codebase (§18) — before calling any fix "done," grep for other
  packages' copies of the same file.
- Never run test suites locally — dispatch CI (`gh workflow run "Release Gate"`) in the background
  and keep working on the next item; don't block the session waiting on a run. Only the *claim* of
  "verified"/"done" requires checking the actual run result first — dispatching doesn't.
  `ruff`/`ty check`/`lint-imports`/`docker build`/`hadolint`/`uv lock --check`/
  `pytest --collect-only` are fine locally (static/import-resolution checks, not test-body
  execution — see `MSP_START_HERE.md` §5 for why `--collect-only` earned its place here).
