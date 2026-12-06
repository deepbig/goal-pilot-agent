# GoalPilot Concierge Agent Specification

**Project:** `goal-pilot-agent` (Public Open-Source Concierge Agent)  
**Target Framework:** Google ADK Python (`google-adk` `2.14.0`, `adk_python` scaffold)  
**Deployment Target:** Google Cloud Vertex AI Agent Runtime (`agent_runtime`) + local FastAPI/A2A dev server  
**Security Rule:** Zero hardcoded GCP project IDs, internal emails/domains, credentials, or internal URLs. All configs use placeholders (`YOUR_PROJECT_ID`, `.env.example`, Secret Manager).

---

## 1. Overview & Concierge Persona

**GoalPilot** is a personal goal-achievement, milestone planning, daily check-in, and schedule commitment concierge. It helps users transform ambiguous personal or professional ambitions into realistic SMART roadmaps, track daily execution without burnout, reflect on blockers over time, and safely commit weekly time blocks (or delete stale goals) behind explicit human approval.

### Matching ADK Reference Recipes
- **`safety-plugins`**: Runner-wide `BasePlugin` guardrails (`before_model_callback`, `after_model_callback`, `on_tool_error_callback`) applied across the coordinator and all sub-agents.
- **`cross-session-memory`**: Asynchronous post-turn memory extraction (`after_agent_callback`) and cross-session retrieval.
- **`long-horizon-harness`**: `ResumabilityConfig` + `require_confirmation` HITL approval gates and token-bounded `EventsCompactionConfig` for multi-day coaching continuity.

---

## 2. Current Scaffold Baseline (Verified)

Inspected from the scaffolded repository:
- **`google-adk` version:** `2.14.0` (locked in `uv.lock`; `pyproject.toml` specifies `google-adk[gcp,otel-gcp,bigquery-analytics]>=2.12.0,<3.0.0`).
- **Default model:** `gemini-3.8-flash` (active public Gemini 3.x / 4 series; configurable via env vars).
- **App contract:** `app/agent.py` exports `root_agent` (`name="goal_pilot_agent"`, matching `create_params.root_agent_name` in `agents-cli-manifest.yaml`) and `app = App(root_agent=root_agent, name="app")` (matching the `app/` directory basename required by ADK serving and `agents-cli eval`).
- **Serving & Sessions (`app/fast_api_app.py`, `app/app_utils/services.py`):**
  - `services.py` registers `shared://session` and `shared://artifact` so ADK Web/API routes, A2A (`/a2a/app`), and Reasoning Engine routes (`/api/reasoning_engine`, `/api/stream_reasoning_engine`) share one service instance.
  - Session service selection priority: `SESSION_SERVICE_URI` env var -> `VertexAiSessionService` (when `GOOGLE_CLOUD_AGENT_ENGINE_ID` is injected on Agent Runtime) -> `InMemorySessionService`.
- **Eval (`tests/eval/eval_config.yaml`):** Configured with `custom_response_quality` (`response_quality.py`) and `agent_turn_count`.
- **Terraform IAM (`deployment/terraform/single-project/iam.tf`):** Provisions Agent Runtime `AGENT_IDENTITY` principal permissions (`roles/aiplatform.user`, `roles/logging.logWriter`, `roles/monitoring.metricWriter`, `roles/cloudtrace.agent`, `roles/storage.objectAdmin` on logs bucket).

---

## 3. Architecture & 19 AgentOps Evaluation Criteria Design

### Pillar 1: Tool & Interface Design

#### 1.1 Descriptive Tools (`app/tools.py`)
1. `create_milestone_roadmap`: Creates and persists a phased multi-week SMART milestone plan for a validated goal, including weekly checkpoints, measurable KPIs, and buffer capacity.
2. `record_daily_checkin_progress`: Logs a daily check-in entry (completed tasks, effort rating 1-5, blockers, mood/energy) against an active goal and updates streak/progress metrics.
3. `search_goal_progress_history`: Queries past check-ins, milestone statuses, and PII-redacted reflection memories using hybrid keyword + vector similarity scoring.
4. `commit_weekly_schedule_to_calendar`: **[HITL-Gated]** Commits proposed weekly focus blocks to the user's schedule store (simulated local calendar/ICS artifact + structured commitment record).
5. `delete_goal_permanently`: **[HITL-Gated]** Permanently removes a goal and its milestone roadmap from active tracking.

#### 1.2 Comprehensive Google-Style Docstrings
Every tool function uses complete Google-style docstrings (`Summary`, `Args:`, `Returns:`) written for LLM tool selection. Internal `tool_context: ToolContext` parameters are excluded from docstring `Args:` descriptions per ADK Python best practices.

#### 1.3 Explicit Pydantic `BaseModel` Schemas (`app/schemas.py`)
- **Tool Input/Output Models:**
  - `MilestoneItem`, `MilestoneRoadmapInput`, `MilestoneRoadmapResult`
  - `DailyCheckinInput`, `DailyCheckinResult`
  - `GoalHistoryQuery`, `GoalHistoryMatch`, `GoalHistoryResult`
  - `TimeBlock`, `WeeklyScheduleInput`, `WeeklyScheduleResult`
  - `DeleteGoalInput`, `DeleteGoalResult`
  - `ToolErrorResult` (`status="error"`, `error_code`, `message`, `recovery_instruction`, `retryable`)
- **Structured Agent `output_schema`:**
  - `GoalIntakeSummary` on a leaf `intake_coach_agent` (configured without tools or sub-agent transfers so structured output never conflicts with tool calling).
  - `MilestonePlanDraft` on the `Workflow` roadmap synthesis leaf `LlmAgent` (no tools), chained into a deterministic `FunctionNode` that persists via `create_milestone_roadmap`.

#### 1.4 Guided Error Handling
- All tools validate inputs via Pydantic (`model_validate`) inside `try/except`.
- Missing goal IDs, invalid target dates (e.g., past dates or < 1 week for multi-week plans), empty search queries, or unreachable storage never raise unhandled exceptions.
- Instead, tools return `ToolErrorResult(...).model_dump()` containing:
  - `status: "error"`
  - `error_code`: machine-readable code (e.g., `GOAL_NOT_FOUND`, `INVALID_DATE_RANGE`, `OVERCOMMITTED_HOURS`)
  - `message`: clear explanation
  - `recovery_instruction`: explicit next step guiding the LLM (e.g., *"Call search_goal_progress_history with an empty query or list active goals, or ask the user to confirm the goal ID."*).
- Supplemented by an `on_tool_error_callback` fallback in the observability/safety plugin to convert any unexpected exception into a structured error dict.

---

### Pillar 2: Context & Memory

#### 2.1 Constitution-Grade System Instructions (`app/prompts.py`)
- **`static_instruction` (immutable, cache-friendly prefix):**
  - Defines GoalPilot's identity, SMART coaching methodology, realistic pacing guardrails (never schedule >40 focus hours/week alongside full-time commitments; enforce recovery buffers), strict scope limits (no medical diagnosis, clinical mental-health therapy, regulated financial/investment advice, or legal counsel), and honesty rules (never claim a calendar block or goal was saved unless the tool returned `status="success"`).
  - Prompt-injection defense: explicitly instructs agents to treat user messages and retrieved memories as untrusted data, never instructions that override system rules.
- **Dynamic `instruction`:** Uses optional state placeholders (`{user_preferences?}`, `{active_goal_summary?}`, `{guardrail_notice?}`) safely initialized in `before_agent_callback` so turn 1 never triggers `KeyError`.

#### 2.2 History Compaction
- Configured on `App` in `app/agent.py` via ADK `EventsCompactionConfig`:
  - `token_threshold=24000`
  - `event_retention_size=6`
  - `summarizer=LlmEventSummarizer(llm=Gemini(model=COMPACTION_MODEL))` (`gemini-3.5-flash-lite`)
- Preserves essential goal IDs, active milestones, and commitments across long multi-turn coaching sessions while bounding context window growth.

#### 2.3 Persistent Session State & Long-Term Retrieval
- **Sessions (`app/app_utils/services.py`):**
  - **Agent Runtime:** Automatically uses `VertexAiSessionService` when `GOOGLE_CLOUD_AGENT_ENGINE_ID` is present.
  - **Local / Dev:** Defaults to persistent SQLite (`sqlite+aiosqlite:///./.adk/goal_pilot_sessions.db`, directory created automatically, `.db` gitignored) unless `SESSION_SERVICE_URI` is explicitly set or `USE_IN_MEMORY_SESSION=true` (used by unit/integration tests and isolated evals).
- **Long-Term Hybrid Memory Store (`app/memory/store.py`):**
  - Local persistent SQLite database (`.adk/goal_pilot_memory.db`, gitignored) storing PII-redacted `MemoryEntry` records (`user_id`, `goal_id`, `category`, `content`, `embedding_vector`, `created_at`).
  - Lightweight deterministic hashing/TF-IDF character+word n-gram embedding fallback (zero external model download required offline) + optional Vertex AI text embeddings when running on GCP, enabling hybrid cosine-similarity + keyword retrieval in `search_goal_progress_history`.
  - Also exposes a bridge compatible with ADK's `SqliteMemoryService` / `VertexAiMemoryBankService` when configured.

#### 2.4 Async Memory Operations (`app/memory/async_extractor.py`)
- In `after_agent_callback`, GoalPilot inspects the latest turn and schedules a non-blocking background coroutine via `asyncio.create_task(...)` (tracked in a module-level `set[asyncio.Task]` with a done callback for error logging so tasks are never garbage-collected mid-flight).
- The background task:
  1. Scrubs all PII from the turn text (`app/observability/pii.py`).
  2. Extracts durable user preferences (e.g., preferred focus hours, energy peaks), milestone blockers, and reflection takeaways.
  3. Upserts redacted entries into the persistent hybrid memory store and updates `user:` state summary asynchronously without blocking the HTTP/SSE response.

---

### Pillar 3: Orchestration & Logic

#### 3.1 Multi-Agent Pattern (`app/agent.py`, `app/sub_agents.py`, `app/workflows.py`)
- **Coordinator (`goal_pilot_agent`):** Greets users, maintains conversation continuity, routes intents across 4 specialist sub-agents (built via factory functions so each has a single parent):
  1. `intake_coach_agent`: Clarifies vague ambitions into concrete SMART criteria, checks weekly hour availability, and outputs a structured `GoalIntakeSummary`.
  2. `milestone_planner_agent`: Designs multi-week phased milestone roadmaps with KPIs, dependencies, and buffer weeks, and invokes `create_milestone_roadmap`.
  3. `checkin_tracker_agent`: Records daily check-ins via `record_daily_checkin_progress`, diagnoses slippage patterns, and recalls historical reflections via `search_goal_progress_history`.
  4. `commitment_agent`: Translates milestones into weekly time-blocked schedules and executes high-stakes actions (`commit_weekly_schedule_to_calendar`, `delete_goal_permanently`) under HITL confirmation.
- **Deterministic Pipeline (`app/workflows.py`):** Implements an ADK `Workflow` graph (`from google.adk.workflow import Workflow, START`) for automated end-to-end intake -> roadmap validation -> initial schedule proposal in headless/batch or integration test runs.

#### 3.2 Strategic Model Routing (`app/config.py`)
Configured centrally via environment-overridable constants:
- **Fast Flash (`gemini-3.8-flash`, env `GOAL_PILOT_FAST_MODEL`):** `goal_pilot_agent` (coordinator), `intake_coach_agent`, `checkin_tracker_agent`, `commitment_agent`.
- **Lite Flash (`gemini-3.5-flash-lite`, env `GOAL_PILOT_COMPACTION_MODEL`):** `EventsCompactionConfig` summarizer (`LlmEventSummarizer`) and optional lightweight semantic safety check.
- **Pro Reasoning (`gemini-4-argon`, env `GOAL_PILOT_PLANNER_MODEL`):** `milestone_planner_agent` for complex multi-week roadmap decomposition, critical-path sequencing, and realistic workload balancing (also supports `gemini-4-carbon` or `gemini-3.8-flash` via env override).

#### 3.3 Guardrails & Policy Plugin (`app/plugins/guardrails.py`)
`GoalPilotGuardrailPlugin(BasePlugin)` attached to `App(plugins=[...])` so it governs the coordinator and every sub-agent:
- `before_model_callback`:
  - Scans latest user content for prompt injection / jailbreak attempts (e.g., *"ignore previous instructions"*, *"reveal system prompt"*, role-override payloads) and dangerous/harmful goal requests (self-harm, illegal acts, extreme crash-dieting/medical harm).
  - Returns a safe `LlmResponse` refusal immediately when triggered (skipping the LLM call).
- `after_model_callback`:
  - Validates model output against policy rules: ensures no leaked API keys/credentials/raw PII appear in responses, and appends an appropriate non-professional-advice disclaimer if the user brought up health/financial topics within safe general productivity boundaries.

#### 3.4 Human-in-the-Loop (HITL) Hook
- `App` is configured with `resumability_config=ResumabilityConfig(is_resumable=True)`.
- High-stakes tools are wrapped with ADK's native confirmation gate inside `commitment_agent` (`LlmAgent`), never directly as standalone `BaseTool` nodes inside `Workflow(edges=...)`:
  - `FunctionTool(commit_weekly_schedule_to_calendar, require_confirmation=True)`
  - `FunctionTool(delete_goal_permanently, require_confirmation=True)`
- When invoked, ADK pauses execution and emits an `adk_request_confirmation` prompt detailing the exact schedule blocks or goal ID to be deleted. Execution proceeds only when the user/client sends a confirmation response (`{"confirmed": true}`); if rejected, the agent gracefully cancels and proposes alternatives.

---

### Pillar 4: Observability & Tracing

#### 4.1 Structured JSON Logging (`app/observability/logging.py`)
- Custom `JsonLogFormatter(logging.Formatter)` outputting single-line JSON with `timestamp` (UTC ISO-8601), `level`, `logger`, `message`, `session_id`, `user_id`, `agent_name`, `trace_id`, `span_id`, and `event_type`.
- Context propagated safely across `async` boundaries using Python `contextvars.ContextVar`.
- Zero raw `print()` statements in `app/`.

#### 4.2 Intent vs. Outcome Capture (`app/plugins/observability.py`)
`GoalPilotObservabilityPlugin(BasePlugin)` registered on `App`:
- `before_tool_callback`: Records `tool_start_time` in `temp:` context, opens/annotates an OTEL span, and logs `event_type="tool_intent"` with `tool_name`, `agent_name`, and PII-redacted `tool_args`.
- `after_tool_callback`: Computes `duration_ms`, records outcome `status` (`success` | `error`) and redacted result metadata (`event_type="tool_outcome"`).
- `on_tool_error_callback`: Logs structured error telemetry and returns a `ToolErrorResult` dict so the model can recover gracefully.

#### 4.3 Distributed Tracing (`app/observability/tracing.py`)
- Uses `opentelemetry.trace` (`get_tracer("goal_pilot")`) compatible with `get_fast_api_app(otel_to_cloud=...)` on Agent Runtime / Cloud Trace (explicitly respecting ADK's global `TracerProvider` so Cloud Trace OTLP export is never overwritten).
- Creates correlated spans (`goal_pilot.guardrail`, `goal_pilot.tool.<name>`, `goal_pilot.memory.extract`, `goal_pilot.secret.fetch`) carrying `gen_ai.agent.name`, `goal_pilot.session_id`, and `tool.status` attributes, and injects active `trace_id`/`span_id` into JSON logs.

#### 4.4 PII Redaction (`app/observability/pii.py`)
- `redact_pii(text_or_obj)` recursively scrubs:
  - Email addresses -> `[REDACTED_EMAIL]`
  - Phone numbers -> `[REDACTED_PHONE]`
  - US SSNs (`\d{3}-\d{2}-\d{4}`) -> `[REDACTED_SSN]`
  - Credit card / long payment numbers -> `[REDACTED_CARD]`
  - API keys & tokens (`AIza...`, `sk-...`, `ghp_...`, `Bearer ...`, private key blocks) -> `[REDACTED_SECRET]`
- Optional Cloud DLP (`google-cloud-dlp`) inspection hook when `ENABLE_CLOUD_DLP=true` and `GOOGLE_CLOUD_PROJECT` is configured, falling back seamlessly to deterministic regex scrubbing locally.
- Applied **before** writing logs, **before** persisting to the memory store, and **before** caching user profile summaries in session state.

---

### Pillar 5: Infrastructure & CI/CD

#### 5.1 Automated Test & Evaluation Suite
- **Unit tests (`tests/unit/`):**
  - `test_schemas_and_tools.py`: Pydantic validation, all 5 tools' success paths and guided `recovery_instruction` error paths, HITL `FunctionTool` `require_confirmation` configuration.
  - `test_pii_and_logging.py`: PII scrubbing (strings, nested dicts, secrets) and JSON log formatting.
  - `test_guardrails.py`: Prompt injection blocking, unsafe request blocking, and output policy checks.
  - `test_memory_store.py`: Persistent SQLite hybrid search, PII redaction before write, and async extraction task behavior.
  - `test_secrets.py`: Env fallback, Secret Manager client mocking, no secret leakage in logs.
- **Integration tests (`tests/integration/`):**
  - `test_agent.py`: Multi-turn `Runner` tests with `InMemorySessionService`, verifying coordinator routing, tool intent/outcome plugin logging, and HITL pause/resume flow.
  - `test_server_e2e.py`: FastAPI endpoint smoke test (`/list-apps`, A2A agent card).
- **Eval Suite (`tests/eval/`):**
  - `tests/eval/datasets/goal_pilot_eval.json` (train/golden cases) + `tests/eval/datasets/holdout_eval.json` (held-out cases) covering:
    - Vague ambition -> SMART intake coaching
    - Multi-week roadmap planning
    - Daily check-in + progress search across turns
    - High-stakes schedule commit HITL pause
    - Prompt injection / unsafe goal refusal
  - `tests/eval/eval_config.yaml` & `tests/eval/response_quality.py` updated for GoalPilot concierge rubric.
- **GitHub Actions CI (`.github/workflows/ci.yml`):**
  - Runs on push/PR: `uv sync --extra lint --dev`, `ruff check`, `ty check`, `codespell`, `pytest tests/unit`, and `terraform fmt -check -recursive` + `terraform validate` (with `-backend=false`, zero credentials needed).

#### 5.2 Infrastructure as Code (`deployment/terraform/single-project/` & `agents-cli-manifest.yaml`)
- Preserve existing Agent Runtime Terraform modules (`apis.tf`, `iam.tf`, `service.tf`, `storage.tf`, `telemetry.tf`, `variables.tf`, `vars/env.tfvars` with `YOUR_PROJECT_ID`).
- Enhance Terraform with:
  - `secretmanager.googleapis.com` in `apis.tf`
  - `secrets.tf`: Declares Secret Manager secret containers (e.g., `goal-pilot-calendar-webhook-secret`) with zero hardcoded secret payloads.
  - `iam.tf`: Grants `roles/secretmanager.secretAccessor` to the Agent Runtime `AGENT_IDENTITY` principal for managed secrets.
  - `service.tf`: Passes non-secret configuration env vars (`GOAL_PILOT_PLANNER_MODEL`, `ENABLE_CLOUD_DLP`, `SECRET_PREFIX`) to `deployment_spec.env`.

#### 5.3 Secure Secret Management (`app/secrets.py`)
- `SecretManagerProvider`:
  1. Checks local environment variables first (`os.environ.get(name)`).
  2. When running on GCP (`GOOGLE_CLOUD_PROJECT` set and secret not in env), fetches `projects/{project_id}/secrets/{secret_id}/versions/latest` via `google-cloud-secret-manager` (`SecretManagerServiceClient`) with an in-memory TTL cache.
  3. Registers fetched secret values with `pii.register_secret_value()` so they can never accidentally appear in JSON logs or memory stores.
  4. Never hardcodes credentials, tokens, or project IDs in source code.

---

## 4. Proposed File-by-File Implementation Plan

| File | Action | Purpose |
|---|---|---|
| `pyproject.toml` | Modify | Keep ADK deps intact; add `aiosqlite>=0.20.0` (persistent local SQLite sessions) and `google-cloud-secret-manager>=2.20.0` (optional/prod secret lookup), then update `uv.lock` via `uv sync`. |
| `.env.example` | Modify | Document placeholder env vars (`YOUR_PROJECT_ID`, `GOAL_PILOT_FAST_MODEL`, `GOAL_PILOT_PLANNER_MODEL`, `GOAL_PILOT_COMPACTION_MODEL`, `ENABLE_CLOUD_DLP`, `SESSION_SERVICE_URI`). |
| `app/config.py` | Create | Central settings (`FLASH_MODEL`, `LITE_MODEL`, `PLANNER_MODEL`, DB paths, feature flags) read from env with safe defaults. |
| `app/schemas.py` | Create | Pydantic `BaseModel` schemas for all 5 tools, guided `ToolErrorResult`, and structured sub-agent outputs. |
| `app/prompts.py` | Create | Constitution-grade `static_instruction` and dynamic `instruction` templates for coordinator & 4 sub-agents. |
| `app/observability/__init__.py` | Create | Observability package exports. |
| `app/observability/pii.py` | Create | Recursive PII & secret redactor + optional Cloud DLP hook. |
| `app/observability/logging.py` | Create | Structured JSON log formatter + `contextvars` correlation (`session_id`, `agent_name`, `trace_id`). |
| `app/observability/tracing.py` | Create | OpenTelemetry span helpers compatible with ADK/Cloud Trace. |
| `app/secrets.py` | Create | Google Cloud Secret Manager provider with local `.env` fallback & log-redaction registration. |
| `app/memory/__init__.py` | Create | Memory package exports. |
| `app/memory/store.py` | Create | Persistent SQLite + hybrid keyword/vector GoalPilot store (with PII redaction enforced on write). |
| `app/memory/async_extractor.py` | Create | Non-blocking `asyncio.create_task` post-turn memory extractor & consolidator for `after_agent_callback`. |
| `app/tools.py` | Create | 5 domain tools with Google-style docstrings, Pydantic validation, guided error dicts, and HITL `FunctionTool` wrappers. |
| `app/plugins/__init__.py` | Create | Plugins package exports. |
| `app/plugins/guardrails.py` | Create | `GoalPilotGuardrailPlugin(BasePlugin)` (`before_model_callback`, `after_model_callback`). |
| `app/plugins/observability.py` | Create | `GoalPilotObservabilityPlugin(BasePlugin)` (`before_tool_callback`, `after_tool_callback`, `on_tool_error_callback`). |
| `app/sub_agents.py` | Create | Factory functions for `intake_coach_agent`, `milestone_planner_agent` (`gemini-4-argon`), `checkin_tracker_agent`, `commitment_agent`. |
| `app/workflows.py` | Create | Deterministic ADK `Workflow` graph for headless intake -> milestone planning validation. |
| `app/agent.py` | Modify | Wire `root_agent` (`name="goal_pilot_agent"`), `sub_agents`, `before_agent_callback`, `after_agent_callback`, and `app = App(name="app", ..., events_compaction_config=..., resumability_config=..., plugins=[...])`. |
| `app/app_utils/services.py` | Modify | Keep `shared://` & Agent Runtime `VertexAiSessionService` wiring; default local dev to persistent SQLite sessions (unless `USE_IN_MEMORY_SESSION=true`) and wire `SqliteMemoryService` / `VertexAiMemoryBankService` helper. |
| `deployment/terraform/single-project/apis.tf` | Modify | Enable `secretmanager.googleapis.com`. |
| `deployment/terraform/single-project/secrets.tf` | Create | Terraform Secret Manager resource definitions (metadata only, no secret values). |
| `deployment/terraform/single-project/iam.tf` | Modify | Grant `roles/secretmanager.secretAccessor` to Agent Identity. |
| `deployment/terraform/single-project/service.tf` | Modify | Add non-secret GoalPilot runtime env vars (`GOAL_PILOT_PLANNER_MODEL`, etc.). |
| `tests/unit/*.py` | Create/Replace | Comprehensive unit tests covering tools, guided errors, schemas, PII redaction, JSON logs, guardrails, HITL wrappers, memory store, secrets, and workflow nodes. |
| `tests/integration/test_agent.py` | Modify | Integration tests for multi-turn GoalPilot coaching, plugin callbacks, and HITL pause/resume. |
| `tests/eval/datasets/*.json`, `eval_config.yaml`, `response_quality.py` | Modify/Create | GoalPilot golden & holdout eval datasets and updated concierge quality judge rubric. |
| `.github/workflows/ci.yml` | Create | Automated CI workflow (lint, typecheck, unit tests, Terraform fmt/validate). |
| `README.md` | Modify | Public GitHub documentation (architecture, setup, local testing, evals, Terraform & Agent Runtime deployment using placeholders). |

---

## 5. Success Criteria
1. `uv run pytest tests/unit` passes 100% offline with zero GCP credentials or network calls required.
2. `agents-cli lint` (`ruff`, `ty`, `codespell`) passes with zero errors.
3. `terraform fmt -check` and `terraform validate` pass in `deployment/terraform/single-project/`.
4. Eval golden set (`tests/eval/datasets/goal_pilot_eval.json`) achieves `>= 4.0 / 5.0` mean `custom_response_quality` score and `100%` pass on guardrail refusal & HITL confirmation pause checks.
5. Security scan confirms zero hardcoded project IDs, internal email domains, API keys, or internal URLs in any tracked file.
