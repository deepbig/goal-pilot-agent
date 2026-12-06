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

"""Factory functions for specialized GoalPilot sub-agents with strategic model routing."""

from __future__ import annotations

from google.adk.agents import Agent
from google.adk.models import Gemini
from google.genai import types

from app.config import GoalPilotConfig, load_config
from app.prompts import (
    CHECKIN_TRACKER_INSTRUCTION,
    COMMITMENT_AGENT_INSTRUCTION,
    GOAL_PILOT_CONSTITUTION,
    INTAKE_COACH_INSTRUCTION,
    MILESTONE_PLANNER_INSTRUCTION,
)
from app.schemas import GoalIntakeSummary
from app.tools import (
    commit_weekly_schedule_tool,
    create_milestone_roadmap,
    delete_goal_tool,
    record_daily_checkin_progress,
    search_goal_progress_history,
)


def _retry_options() -> types.HttpRetryOptions:
    return types.HttpRetryOptions(attempts=3)


def _content_config(timeout_ms: int = 60_000) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        http_options=types.HttpOptions(timeout=timeout_ms),
    )


def create_intake_coach_agent(config: GoalPilotConfig | None = None) -> Agent:
    """Create the leaf intake coach agent (fast Flash model, structured output_schema, no tools)."""
    cfg = config or load_config()
    return Agent(
        name="intake_coach_agent",
        model=Gemini(model=cfg.fast_model, retry_options=_retry_options()),
        description=(
            "Clarifies a user's vague ambition into a structured SMART goal profile "
            "with target date, weekly hour capacity, and clarifying questions."
        ),
        static_instruction=GOAL_PILOT_CONSTITUTION,
        instruction=INTAKE_COACH_INSTRUCTION,
        output_schema=GoalIntakeSummary,
        output_key="intake_summary",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
        generate_content_config=_content_config(45_000),
    )


def create_milestone_planner_agent(config: GoalPilotConfig | None = None) -> Agent:
    """Create the strategic milestone planner sub-agent routed to the Pro reasoning model."""
    cfg = config or load_config()
    return Agent(
        name="milestone_planner_agent",
        model=Gemini(model=cfg.planner_model, retry_options=_retry_options()),
        description=(
            "Designs phased multi-week SMART milestone roadmaps with KPIs, realistic "
            "hour budgets, and recovery buffer weeks, then persists them via create_milestone_roadmap."
        ),
        static_instruction=GOAL_PILOT_CONSTITUTION,
        instruction=MILESTONE_PLANNER_INSTRUCTION,
        tools=[create_milestone_roadmap, search_goal_progress_history],
        generate_content_config=_content_config(90_000),
    )


def create_checkin_tracker_agent(config: GoalPilotConfig | None = None) -> Agent:
    """Create the daily check-in and progress tracking sub-agent (fast Flash model)."""
    cfg = config or load_config()
    return Agent(
        name="checkin_tracker_agent",
        model=Gemini(model=cfg.fast_model, retry_options=_retry_options()),
        description=(
            "Records daily progress check-ins, updates streaks, and searches past "
            "check-ins, blockers, and reflections."
        ),
        static_instruction=GOAL_PILOT_CONSTITUTION,
        instruction=CHECKIN_TRACKER_INSTRUCTION,
        tools=[record_daily_checkin_progress, search_goal_progress_history],
        generate_content_config=_content_config(45_000),
    )


def create_commitment_agent(config: GoalPilotConfig | None = None) -> Agent:
    """Create the schedule commitment & goal lifecycle sub-agent with HITL-gated tools."""
    cfg = config or load_config()
    return Agent(
        name="commitment_agent",
        model=Gemini(model=cfg.fast_model, retry_options=_retry_options()),
        description=(
            "Commits weekly time-blocked focus schedules to the calendar and handles "
            "permanent goal deletion, both behind explicit human-in-the-loop confirmation."
        ),
        static_instruction=GOAL_PILOT_CONSTITUTION,
        instruction=COMMITMENT_AGENT_INSTRUCTION,
        tools=[
            search_goal_progress_history,
            commit_weekly_schedule_tool,
            delete_goal_tool,
        ],
        generate_content_config=_content_config(45_000),
    )
