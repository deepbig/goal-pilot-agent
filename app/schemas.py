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

"""Explicit Pydantic input/output schemas and structured agent output models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ToolErrorResult(BaseModel):
    """Structured guided error returned by tools on validation or runtime failures."""

    status: Literal["error"] = "error"
    error_code: str = Field(description="Machine-readable error identifier.")
    message: str = Field(description="Human-readable explanation of what failed.")
    recovery_instruction: str = Field(
        description="Actionable instruction telling the agent how to recover."
    )
    retryable: bool = Field(
        default=True,
        description="Whether retrying with corrected parameters is expected to succeed.",
    )


class MilestoneItem(BaseModel):
    """Single phased milestone in a multi-week goal roadmap."""

    week_number: int = Field(ge=1, le=104, description="Target week index (1-based).")
    title: str = Field(min_length=3, max_length=140, description="Milestone title.")
    measurable_kpi: str = Field(
        min_length=3,
        max_length=240,
        description="Concrete measurable completion metric.",
    )
    estimated_hours: float = Field(
        gt=0.0, le=40.0, description="Estimated focus hours for this milestone."
    )
    is_buffer_week: bool = Field(
        default=False,
        description="True if this milestone serves as a recovery/catch-up buffer.",
    )


class MilestoneRoadmapInput(BaseModel):
    """Validated input schema for creating a multi-week SMART milestone roadmap."""

    goal_title: str = Field(
        min_length=3, max_length=160, description="Clear SMART goal title."
    )
    category: Literal[
        "career", "learning", "fitness", "creative", "productivity", "personal"
    ] = Field(default="personal", description="Goal domain category.")
    target_date: str = Field(
        description="Target completion date in ISO YYYY-MM-DD format."
    )
    weekly_hours_available: float = Field(
        gt=0.0,
        le=40.0,
        description="Realistic hours per week available (capped at 40.0).",
    )
    success_metric: str = Field(
        min_length=3,
        max_length=240,
        description="Overall measurable definition of success.",
    )
    milestones: list[MilestoneItem] = Field(
        min_length=1,
        max_length=26,
        description="Ordered sequence of weekly milestones.",
    )

    @field_validator("goal_title", "success_metric")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank or whitespace only.")
        return cleaned


class MilestoneRoadmapResult(BaseModel):
    """Structured response returned when a milestone roadmap is persisted."""

    status: Literal["success"] = "success"
    goal_id: str
    goal_title: str
    category: str
    target_date: str
    weekly_hours_available: float
    total_milestones: int
    total_estimated_hours: float
    milestones: list[MilestoneItem]
    summary: str


class DailyCheckinInput(BaseModel):
    """Validated input schema for logging daily progress toward a goal."""

    goal_id: str = Field(min_length=3, description="Active goal ID (e.g., gp-...).")
    completed_tasks: list[str] = Field(
        min_length=1,
        max_length=20,
        description="List of concrete tasks completed today.",
    )
    hours_spent: float = Field(
        ge=0.0, le=16.0, description="Hours invested today (0 to 16)."
    )
    effort_rating: int = Field(
        ge=1, le=5, description="Self-reported effort/energy score from 1 to 5."
    )
    blockers: str = Field(
        default="",
        max_length=500,
        description="Optional obstacles or blockers encountered.",
    )
    reflection_note: str = Field(
        default="",
        max_length=800,
        description="Optional brief reflection on what worked or felt difficult.",
    )


class DailyCheckinResult(BaseModel):
    """Structured response returned after recording a daily check-in."""

    status: Literal["success"] = "success"
    checkin_id: str
    goal_id: str
    goal_title: str
    checkin_date: str
    current_streak_days: int
    total_checkins: int
    total_hours_logged: float
    encouragement_note: str


class GoalHistoryQuery(BaseModel):
    """Validated query schema for searching check-ins, milestones, and reflections."""

    query: str = Field(
        default="",
        max_length=300,
        description="Search keywords or question; empty string lists recent items.",
    )
    goal_id: str | None = Field(
        default=None, description="Optional goal ID filter."
    )
    limit: int = Field(
        default=5, ge=1, le=20, description="Maximum number of results to return."
    )


class GoalHistoryMatch(BaseModel):
    """Single matched goal, check-in, or memory reflection record."""

    source: Literal["goal", "checkin", "memory"]
    goal_id: str | None = None
    timestamp: str
    score: float
    snippet: str


class GoalHistoryResult(BaseModel):
    """Structured result for goal history & reflection retrieval."""

    status: Literal["success"] = "success"
    query: str
    total_active_goals: int
    matches: list[GoalHistoryMatch]


class TimeBlock(BaseModel):
    """Single weekly calendar focus block."""

    day_of_week: Literal[
        "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
    ]
    start_time: str = Field(
        pattern=r"^\d{2}:\d{2}$", description="24h start time HH:MM."
    )
    duration_minutes: int = Field(
        ge=15, le=240, description="Block length in minutes (15 to 240)."
    )
    focus_task: str = Field(
        min_length=3, max_length=160, description="Milestone task for this block."
    )


class WeeklyScheduleInput(BaseModel):
    """Validated input schema for committing a weekly schedule (HITL-gated)."""

    goal_id: str = Field(min_length=3, description="Target goal ID.")
    week_start_date: str = Field(
        description="ISO YYYY-MM-DD date for the Monday of the target week."
    )
    blocks: list[TimeBlock] = Field(
        min_length=1, max_length=21, description="Weekly time blocks to commit."
    )


class WeeklyScheduleResult(BaseModel):
    """Structured response returned after a weekly schedule is committed."""

    status: Literal["success"] = "success"
    commitment_id: str
    goal_id: str
    week_start_date: str
    committed_blocks: int
    total_committed_hours: float
    schedule_artifact_path: str
    summary: str


class DeleteGoalInput(BaseModel):
    """Validated input schema for permanently deleting a goal (HITL-gated)."""

    goal_id: str = Field(min_length=3, description="ID of the goal to delete.")
    reason: str = Field(
        default="User requested permanent removal.",
        max_length=300,
        description="Brief reason for deleting this goal.",
    )


class DeleteGoalResult(BaseModel):
    """Structured response returned after a goal is permanently deleted."""

    status: Literal["success"] = "success"
    deleted_goal_id: str
    deleted_goal_title: str
    removed_checkins: int
    message: str


# --- Structured agent output schemas (used ONLY on leaf agents with no tools) ---


class GoalIntakeSummary(BaseModel):
    """Structured SMART intake profile produced by the leaf intake coach agent."""

    goal_title: str = Field(description="Refined SMART goal title.")
    category: Literal[
        "career", "learning", "fitness", "creative", "productivity", "personal"
    ] = Field(description="Goal category.")
    target_date_suggestion: str = Field(
        description="Suggested realistic ISO YYYY-MM-DD completion date."
    )
    weekly_hours_available: float = Field(
        gt=0.0, le=40.0, description="Confirmed realistic weekly hours."
    )
    success_metric: str = Field(description="Measurable definition of done.")
    constraints_and_preferences: list[str] = Field(
        default_factory=list,
        description="Key schedule constraints, energy preferences, or blockers.",
    )
    needs_more_clarification: bool = Field(
        description="True if critical SMART details are still missing from the user."
    )
    clarifying_questions: list[str] = Field(
        default_factory=list,
        description="Specific follow-up questions if needs_more_clarification is True.",
    )


class MilestonePlanDraft(BaseModel):
    """Structured multi-week plan draft produced by the workflow planner node."""

    goal_title: str
    category: Literal[
        "career", "learning", "fitness", "creative", "productivity", "personal"
    ]
    target_date: str
    weekly_hours_available: float = Field(gt=0.0, le=40.0)
    success_metric: str
    milestones: list[MilestoneItem] = Field(min_length=1, max_length=26)
