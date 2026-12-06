# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""GoalPilot Coordinator Agent and ADK App entrypoint."""

from __future__ import annotations

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.apps import App, ResumabilityConfig
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models import Gemini
from google.adk.tools import AgentTool
from google.genai import types

from app.config import GoalPilotConfig, load_config
from app.memory.async_extractor import schedule_async_memory_extraction
from app.memory.store import get_default_store
from app.observability.logging import configure_structured_logging, set_log_context
from app.observability.pii import redact_pii
from app.plugins import GoalPilotGuardrailPlugin, GoalPilotObservabilityPlugin
from app.prompts import COORDINATOR_INSTRUCTION, GOAL_PILOT_CONSTITUTION
from app.sub_agents import (
    create_checkin_tracker_agent,
    create_commitment_agent,
    create_intake_coach_agent,
    create_milestone_planner_agent,
)
from app.tools import search_goal_progress_history

configure_structured_logging()

_CONFIG = load_config()
MODEL = _CONFIG.fast_model


def _extract_recent_turn_text(callback_context: CallbackContext) -> str:
    """Gather recent user/model turn text from session events safely."""
    session = getattr(callback_context, "session", None)
    events = getattr(session, "events", None) or []
    snippets: list[str] = []
    for event in events[-4:]:
        content = getattr(event, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            text = getattr(part, "text", None)
            if text:
                snippets.append(text)
    return "\n".join(snippets)


async def initialize_session_context(
    callback_context: CallbackContext,
) -> types.Content | None:
    """Initialize required template state keys before turn 1 and preload goal summary."""
    session = getattr(callback_context, "session", None)
    session_id = getattr(session, "id", None)
    user_id = getattr(session, "user_id", None) or "default_user"
    set_log_context(
        session_id=session_id,
        user_id=user_id,
        agent_name=callback_context.agent_name,
    )

    state = callback_context.state
    state.setdefault("session_initialized", True)
    state.setdefault("guardrail_notice", "none")

    if "user_preferences" not in state or "active_goal_summary" not in state:
        store = get_default_store()
        history = store.search_history(user_id=user_id, query="", limit=3)
        goals = [m["snippet"] for m in history["matches"] if m["source"] == "goal"]
        memories = [m["snippet"] for m in history["matches"] if m["source"] == "memory"]
        state.setdefault(
            "active_goal_summary",
            str(redact_pii("; ".join(goals))) if goals else "No active goals yet.",
        )
        state.setdefault(
            "user_preferences",
            str(redact_pii("; ".join(memories)))
            if memories
            else "No stored preferences yet.",
        )

    return None


async def schedule_memory_consolidation(
    callback_context: CallbackContext,
) -> types.Content | None:
    """Schedule non-blocking async background memory extraction after each turn."""
    session = getattr(callback_context, "session", None)
    user_id = getattr(session, "user_id", None) or "default_user"
    goal_id = callback_context.state.get("active_goal_id") or None
    turn_text = _extract_recent_turn_text(callback_context)
    if turn_text:
        schedule_async_memory_extraction(
            user_id=str(user_id),
            turn_text=turn_text,
            goal_id=str(goal_id) if goal_id else None,
        )
    return None


def build_root_agent(config: GoalPilotConfig | None = None) -> Agent:
    """Construct the GoalPilot coordinator agent with sub-agents and callbacks."""
    cfg = config or load_config()
    intake_tool = AgentTool(agent=create_intake_coach_agent(cfg))
    return Agent(
        # Keep in sync with create_params.root_agent_name in agents-cli-manifest.yaml.
        name=cfg.root_agent_name,
        model=Gemini(
            model=cfg.fast_model,
            retry_options=types.HttpRetryOptions(attempts=3),
        ),
        description=(
            "GoalPilot personal goal-achievement concierge coordinating SMART intake, "
            "milestone planning, daily check-ins, and HITL schedule commitments."
        ),
        static_instruction=GOAL_PILOT_CONSTITUTION,
        instruction=COORDINATOR_INSTRUCTION,
        tools=[search_goal_progress_history, intake_tool],
        sub_agents=[
            create_milestone_planner_agent(cfg),
            create_checkin_tracker_agent(cfg),
            create_commitment_agent(cfg),
        ],
        before_agent_callback=initialize_session_context,
        after_agent_callback=schedule_memory_consolidation,
        generate_content_config=types.GenerateContentConfig(
            http_options=types.HttpOptions(timeout=60_000),
        ),
    )


def build_app(config: GoalPilotConfig | None = None) -> App:
    """Construct the ADK App with compaction, HITL resumability, and runner plugins."""
    cfg = config or load_config()
    agent = build_root_agent(cfg)
    return App(
        name=cfg.app_name,
        root_agent=agent,
        plugins=[
            GoalPilotGuardrailPlugin(),
            GoalPilotObservabilityPlugin(),
        ],
        events_compaction_config=EventsCompactionConfig(
            token_threshold=cfg.compaction_token_threshold,
            event_retention_size=cfg.compaction_event_retention_size,
            summarizer=LlmEventSummarizer(
                llm=Gemini(
                    model=cfg.compaction_model,
                    retry_options=types.HttpRetryOptions(attempts=3),
                )
            ),
        ),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )


app = build_app(_CONFIG)
root_agent = app.root_agent
