# GoalPilot — Personal Goal-Achievement Concierge Agent

**GoalPilot** is an open-source reference Concierge Agent built with **Google ADK Python (`google-adk` `2.14.0`)**, **A2A**, **OpenTelemetry**, **Terraform**, and **Vertex AI Agent Runtime**. It demonstrates all **19 AgentOps engineering criteria** across tool design, context & memory, multi-agent orchestration, observability, and CI/CD.

---

## Architecture Overview

```text
User / ADK Web / A2A / Reasoning Engine
   │
   ▼
FastAPI + ADK Runner (app/fast_api_app.py, app/agent.py)
   ├── Runner Plugins:
   │     ├── GoalPilotGuardrailPlugin  (before_model / after_model safety & PII output guard)
   │     └── GoalPilotObservabilityPlugin (intent vs. outcome logs + OTEL spans)
   ├── Context & Memory:
   │     ├── EventsCompactionConfig (gemini-3.5-flash-lite summarizer)
   │     ├── SqliteSessionService (local) / VertexAiSessionService (Agent Runtime)
   │     └── Hybrid SQLite Vector/Keyword Store + async post-turn extractor (PII-redacted)
   └── Coordinator: goal_pilot_agent (gemini-3.8-flash)
         ├── AgentTool: intake_coach_agent (gemini-3.8-flash, GoalIntakeSummary output_schema)
         ├── Sub-agent: milestone_planner_agent (gemini-4-argon)
         ├── Sub-agent: checkin_tracker_agent (gemini-3.8-flash)
         └── Sub-agent: commitment_agent (gemini-3.8-flash, HITL require_confirmation=True)
```

---

## AgentOps 19-Criteria Traceability Matrix

| Pillar | # | Criterion | Implementation |
|---|---|---|---|
| **1. Tool & Interface Design** | 1 | Specific descriptive tool names | [`app/tools.py`](app/tools.py) (`create_milestone_roadmap`, `record_daily_checkin_progress`, `search_goal_progress_history`, `commit_weekly_schedule_to_calendar`, `delete_goal_permanently`) |
| | 2 | Comprehensive Google-style docstrings | [`app/tools.py`](app/tools.py) |
| | 3 | Explicit Pydantic schemas & agent `output_schema` | [`app/schemas.py`](app/schemas.py), `GoalIntakeSummary` in [`app/sub_agents.py`](app/sub_agents.py), `MilestonePlanDraft` in [`app/workflows.py`](app/workflows.py) |
| | 4 | Guided error handling (`status="error"`, `recovery_instruction`) | `ToolErrorResult` in [`app/schemas.py`](app/schemas.py), validation/runtime error handlers in [`app/tools.py`](app/tools.py), fallback in [`app/plugins/observability.py`](app/plugins/observability.py) |
| **2. Context & Memory** | 5 | Constitution-grade system instructions | `GOAL_PILOT_CONSTITUTION` (`static_instruction`) & dynamic `instruction` in [`app/prompts.py`](app/prompts.py) |
| | 6 | History compaction | `EventsCompactionConfig` (`LlmEventSummarizer` on `gemini-3.5-flash-lite`) in [`app/agent.py`](app/agent.py) |
| | 7 | Persistent session state & long-term retrieval | `SqliteSessionService` / `VertexAiSessionService` in [`app/app_utils/services.py`](app/app_utils/services.py); hybrid SQLite vector + keyword store in [`app/memory/store.py`](app/memory/store.py) |
| | 8 | Async non-blocking memory operations | `schedule_async_memory_extraction` (`asyncio.create_task`) in [`app/memory/async_extractor.py`](app/memory/async_extractor.py) wired to `after_agent_callback` |
| **3. Orchestration & Logic** | 9 | Multi-agent pattern | Coordinator + 4 specialists in [`app/sub_agents.py`](app/sub_agents.py) & deterministic `Workflow` graph in [`app/workflows.py`](app/workflows.py) |
| | | 10 | Strategic model routing | [`app/config.py`](app/config.py) (`gemini-3.8-flash` fast, `gemini-4-argon` planner, `gemini-3.5-flash-lite` compaction) |
| | 11 | Guardrails & Policy Plugin | `GoalPilotGuardrailPlugin` (`BasePlugin`) in [`app/plugins/guardrails.py`](app/plugins/guardrails.py) |
| | 12 | Human-in-the-Loop (HITL) hook | `ResumabilityConfig(is_resumable=True)` in [`app/agent.py`](app/agent.py) + `FunctionTool(..., require_confirmation=True)` in [`app/tools.py`](app/tools.py) |
| **4. Observability & Tracing** | 13 | Structured JSON logging (zero `print()`) | `JsonLogFormatter` with `contextvars` in [`app/observability/logging.py`](app/observability/logging.py) |
| | 14 | Intent vs. Outcome capture | `before_tool_callback` (`tool_intent`) & `after_tool_callback` (`tool_outcome` + `duration_ms`) in [`app/plugins/observability.py`](app/plugins/observability.py) |
| | 15 | Distributed tracing (OpenTelemetry) | Nested OTEL spans compatible with Cloud Trace in [`app/observability/tracing.py`](app/observability/tracing.py) |
| | 16 | PII redaction before logs & memory | Deterministic scrubber + optional Cloud DLP hook in [`app/observability/pii.py`](app/observability/pii.py) |
| **5. Infrastructure & CI/CD** | 17 | Automated test & evaluation suite | [`tests/unit/`](tests/unit/), [`tests/integration/`](tests/integration/), [`tests/eval/`](tests/eval/), [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| | 18 | Infrastructure as Code | [`deployment/terraform/single-project/`](deployment/terraform/single-project/) & [`agents-cli-manifest.yaml`](agents-cli-manifest.yaml) |
| | 19 | Secure secret management | `SecretManagerProvider` with env fallback in [`app/secrets.py`](app/secrets.py) + [`deployment/terraform/single-project/secrets.tf`](deployment/terraform/single-project/secrets.tf) |

---

## Quick Start

### Prerequisites
- Python `3.11–3.13`
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
- [`agents-cli`](https://pypi.org/project/google-agents-cli/): `uv tool install google-agents-cli`

### 1. Configure Environment
```bash
cp .env.example .env
# Edit .env and set GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID (or GEMINI_API_KEY for AI Studio)
# Keep GOOGLE_CLOUD_LOCATION=global (or us/eu), as gemini-3.8-flash requires a multi-region endpoint.
# Optionally override GOAL_PILOT_PLANNER_MODEL (default: gemini-4-argon; e.g. gemini-4-carbon or gemini-3.8-flash).
```

### 2. Install Dependencies
```bash
uv sync --extra lint --extra eval --dev
```

### 3. Run Offline Unit & Integration Tests
```bash
uv run pytest tests/unit -v
uv run pytest tests/integration/test_agent.py -v
```

### 4. Interactive Playground & Evals
```bash
agents-cli playground
agents-cli eval run --dataset tests/eval/datasets/goal_pilot_eval.json
```

### 5. Lint & Type Check
```bash
uv run ruff check .
uv run ty check
uv run codespell
```

---

## Deployment (Vertex AI Agent Runtime + Terraform)

Update [`deployment/terraform/single-project/vars/env.tfvars`](deployment/terraform/single-project/vars/env.tfvars) with your target project ID (never commit real project IDs to public forks), then provision and deploy:

```bash
cd deployment/terraform/single-project
terraform init
terraform apply -var-file=vars/env.tfvars

cd ../../..
gcloud config set project YOUR_PROJECT_ID
agents-cli deploy
```
