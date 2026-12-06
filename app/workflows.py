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

"""Deterministic ADK graph Workflow for headless intake-to-roadmap synthesis."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.agents.context import Context
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions
from google.adk.models import Gemini
from google.adk.workflow import START, FunctionNode, RetryConfig, Workflow
from google.genai import types

from app.config import GoalPilotConfig, load_config
from app.prompts import GOAL_PILOT_CONSTITUTION, WORKFLOW_PLANNER_INSTRUCTION
from app.schemas import MilestonePlanDraft
from app.tools import create_milestone_roadmap


def persist_roadmap_draft(
    ctx: Context, node_input: MilestonePlanDraft | dict[str, Any]
) -> Iterator[Event]:
    """Deterministic FunctionNode persisting a structured MilestonePlanDraft."""
    draft = (
        node_input
        if isinstance(node_input, MilestonePlanDraft)
        else MilestonePlanDraft.model_validate(node_input)
    )
    result = create_milestone_roadmap(
        goal_title=draft.goal_title,
        category=draft.category,
        target_date=draft.target_date,
        weekly_hours_available=draft.weekly_hours_available,
        success_metric=draft.success_metric,
        milestones=[m.model_dump() for m in draft.milestones],
    )
    summary_text = (
        result.get("summary")
        if result.get("status") == "success"
        else f"Roadmap error ({result.get('error_code')}): {result.get('message')}"
    )
    yield Event(
        content=types.Content(
            role="model", parts=[types.Part.from_text(text=str(summary_text))]
        )
    )
    yield Event(
        output=result,
        actions=EventActions(
            state_delta={
                "active_goal_id": result.get("goal_id", ""),
                "active_goal_summary": str(summary_text),
            }
        ),
    )


def create_roadmap_workflow(config: GoalPilotConfig | None = None) -> Workflow:
    """Build a deterministic ADK Workflow: leaf LLM planner -> FunctionNode persistence.

    Note: Kept free of FunctionTool(..., require_confirmation=True) nodes inside
    Workflow edges to comply with ADK 2.14 WorkflowConfigurationError rules.
    """
    cfg = config or load_config()
    synthesizer = LlmAgent(
        name="workflow_roadmap_synthesizer",
        model=Gemini(
            model=cfg.planner_model,
            retry_options=types.HttpRetryOptions(attempts=3),
        ),
        static_instruction=GOAL_PILOT_CONSTITUTION,
        instruction=WORKFLOW_PLANNER_INSTRUCTION,
        output_schema=MilestonePlanDraft,
        output_key="plan_draft",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
    )
    persist_node = FunctionNode(
        func=persist_roadmap_draft,
        name="persist_roadmap_draft",
        retry_config=RetryConfig(max_attempts=2),
    )
    return Workflow(
        name="goal_pilot_roadmap_workflow",
        description="Deterministic SMART roadmap synthesis and persistence workflow.",
        edges=[(START, synthesizer), (synthesizer, persist_node)],
    )
