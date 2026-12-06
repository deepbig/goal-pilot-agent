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

"""GoalPilot domain tools with Pydantic validation, guided errors, and HITL gates."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from google.adk.tools import FunctionTool, ToolContext
from pydantic import ValidationError

from app.config import load_config
from app.memory.store import get_default_store
from app.observability.pii import redact_pii
from app.schemas import (
    DailyCheckinInput,
    DailyCheckinResult,
    DeleteGoalInput,
    DeleteGoalResult,
    GoalHistoryMatch,
    GoalHistoryQuery,
    GoalHistoryResult,
    MilestoneRoadmapInput,
    MilestoneRoadmapResult,
    ToolErrorResult,
    WeeklyScheduleInput,
    WeeklyScheduleResult,
)


def _resolve_user_id(tool_context: ToolContext | None) -> str:
    if tool_context is not None:
        session = getattr(tool_context, "session", None)
        if session is not None and getattr(session, "user_id", None):
            return str(session.user_id)
        invocation_ctx = getattr(tool_context, "_invocation_context", None)
        if invocation_ctx is not None and getattr(invocation_ctx, "user_id", None):
            return str(invocation_ctx.user_id)
    return "default_user"


def _error_response(
    *,
    error_code: str,
    message: str,
    recovery_instruction: str,
    retryable: bool = True,
) -> dict[str, Any]:
    return ToolErrorResult(
        error_code=error_code,
        message=message,
        recovery_instruction=recovery_instruction,
        retryable=retryable,
    ).model_dump()


def _format_validation_error(exc: ValidationError, tool_name: str) -> dict[str, Any]:
    details = "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
        for err in exc.errors()
    )
    return _error_response(
        error_code="VALIDATION_ERROR",
        message=f"Invalid parameters passed to {tool_name}: {details}",
        recovery_instruction=(
            "Review the failing fields in the message, adjust the values to satisfy "
            "the schema constraints (or ask the user to clarify missing info), and retry."
        ),
        retryable=True,
    )


def create_milestone_roadmap(
    goal_title: str,
    target_date: str,
    weekly_hours_available: float,
    success_metric: str,
    milestones: list[dict[str, Any]],
    category: str = "personal",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Create and persist a phased multi-week SMART milestone roadmap for a goal.

    Validates the goal parameters, ensures the target date is in the future and
    weekly hours are realistic (<= 40h/week), persists the roadmap, and returns
    the assigned goal_id and milestone summary.

    Args:
        goal_title: Clear, specific title for the goal (3-160 characters).
        target_date: Target completion date in ISO YYYY-MM-DD format (today or later).
        weekly_hours_available: Realistic weekly hours available (> 0 and <= 40.0).
        success_metric: Concrete measurable definition of completion.
        milestones: List of milestone dicts, each containing week_number (int >= 1),
            title (str), measurable_kpi (str), estimated_hours (float > 0), and
            optional is_buffer_week (bool).
        category: Goal category ('career', 'learning', 'fitness', 'creative',
            'productivity', or 'personal').

    Returns:
        Dictionary matching MilestoneRoadmapResult on success, or ToolErrorResult
        with status='error' and recovery_instruction on validation failure.
    """
    try:
        validated = MilestoneRoadmapInput.model_validate(
            {
                "goal_title": goal_title,
                "category": category,
                "target_date": target_date,
                "weekly_hours_available": weekly_hours_available,
                "success_metric": success_metric,
                "milestones": milestones,
            }
        )
    except ValidationError as exc:
        return _format_validation_error(exc, "create_milestone_roadmap")

    try:
        parsed_target = date.fromisoformat(validated.target_date)
    except ValueError:
        return _error_response(
            error_code="INVALID_TARGET_DATE",
            message=f"target_date '{validated.target_date}' is not a valid ISO YYYY-MM-DD date.",
            recovery_instruction=(
                "Convert target_date to strict YYYY-MM-DD format (for example '2027-03-01') "
                "and call create_milestone_roadmap again."
            ),
        )

    if parsed_target < date.today():
        return _error_response(
            error_code="PAST_TARGET_DATE",
            message=f"target_date '{validated.target_date}' is in the past.",
            recovery_instruction=(
                "Ask the user for a future target date or propose a realistic future "
                "YYYY-MM-DD date from today onward, then retry."
            ),
        )

    for item in validated.milestones:
        if item.estimated_hours > validated.weekly_hours_available * 1.25:
            return _error_response(
                error_code="OVERCOMMITTED_MILESTONE",
                message=(
                    f"Milestone week {item.week_number} ('{item.title}') requires "
                    f"{item.estimated_hours}h, exceeding the user's {validated.weekly_hours_available}h/wk budget."
                ),
                recovery_instruction=(
                    "Split the overloaded week into smaller milestones or reduce "
                    "estimated_hours to fit within weekly_hours_available, then retry."
                ),
            )

    active_store = get_default_store()
    user_id = _resolve_user_id(tool_context)
    try:
        record = active_store.create_goal(
            user_id=user_id,
            goal_title=validated.goal_title,
            category=validated.category,
            target_date=validated.target_date,
            weekly_hours_available=validated.weekly_hours_available,
            success_metric=validated.success_metric,
            milestones=[m.model_dump() for m in validated.milestones],
        )
    except Exception as exc:
        return _error_response(
            error_code="STORAGE_WRITE_ERROR",
            message=f"Failed to persist goal roadmap: {type(exc).__name__}",
            recovery_instruction="Inform the user that local storage is temporarily unavailable and retry shortly.",
            retryable=True,
        )

    total_hours = round(sum(m.estimated_hours for m in validated.milestones), 2)
    if tool_context is not None:
        tool_context.state["active_goal_id"] = record["goal_id"]
        tool_context.state["active_goal_summary"] = str(
            redact_pii(
                f"{record['goal_title']} (ID: {record['goal_id']}, target: {record['target_date']})"
            )
        )

    result = MilestoneRoadmapResult(
        goal_id=record["goal_id"],
        goal_title=record["goal_title"],
        category=record["category"],
        target_date=record["target_date"],
        weekly_hours_available=record["weekly_hours_available"],
        total_milestones=len(validated.milestones),
        total_estimated_hours=total_hours,
        milestones=validated.milestones,
        summary=(
            f"Saved roadmap '{record['goal_title']}' ({record['goal_id']}) with "
            f"{len(validated.milestones)} milestones totaling {total_hours}h."
        ),
    )
    return result.model_dump()


def record_daily_checkin_progress(
    goal_id: str,
    completed_tasks: list[str],
    hours_spent: float,
    effort_rating: int,
    blockers: str = "",
    reflection_note: str = "",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Record a daily progress check-in against an active goal and update streaks.

    Validates check-in values, scrubs PII from blockers and reflections, persists
    the check-in entry, and returns updated streak and total hour metrics.

    Args:
        goal_id: Active goal identifier (e.g., 'gp-a1b2c3d4').
        completed_tasks: Non-empty list of tasks completed during this check-in.
        hours_spent: Hours spent on the goal today (0.0 to 16.0).
        effort_rating: Subjective effort/energy score from 1 (low) to 5 (high).
        blockers: Optional description of obstacles encountered.
        reflection_note: Optional reflection on lessons learned or adjustments needed.

    Returns:
        Dictionary matching DailyCheckinResult on success, or ToolErrorResult with
        status='error' and recovery_instruction if the goal_id is invalid or missing.
    """
    try:
        validated = DailyCheckinInput.model_validate(
            {
                "goal_id": goal_id,
                "completed_tasks": completed_tasks,
                "hours_spent": hours_spent,
                "effort_rating": effort_rating,
                "blockers": blockers,
                "reflection_note": reflection_note,
            }
        )
    except ValidationError as exc:
        return _format_validation_error(exc, "record_daily_checkin_progress")

    active_store = get_default_store()
    user_id = _resolve_user_id(tool_context)
    try:
        recorded = active_store.record_checkin(
            user_id=user_id,
            goal_id=validated.goal_id,
            completed_tasks=validated.completed_tasks,
            hours_spent=validated.hours_spent,
            effort_rating=validated.effort_rating,
            blockers=validated.blockers,
            reflection_note=validated.reflection_note,
        )
    except Exception as exc:
        return _error_response(
            error_code="STORAGE_WRITE_ERROR",
            message=f"Could not save check-in: {type(exc).__name__}",
            recovery_instruction="Ask the user to retry recording the check-in in a moment.",
        )

    if recorded is None:
        return _error_response(
            error_code="GOAL_NOT_FOUND",
            message=f"No active goal found with goal_id '{validated.goal_id}'.",
            recovery_instruction=(
                "Call search_goal_progress_history with query='' to list the user's "
                "active goals and confirm the right goal_id before retrying."
            ),
        )

    streak = recorded["current_streak_days"]
    encouragement = (
        f"Great momentum — {streak}-day streak on '{recorded['goal_title']}'!"
        if streak > 1
        else f"Solid check-in logged for '{recorded['goal_title']}'!"
    )
    return DailyCheckinResult(
        checkin_id=recorded["checkin_id"],
        goal_id=recorded["goal_id"],
        goal_title=recorded["goal_title"],
        checkin_date=recorded["checkin_date"],
        current_streak_days=streak,
        total_checkins=recorded["total_checkins"],
        total_hours_logged=recorded["total_hours_logged"],
        encouragement_note=encouragement,
    ).model_dump()


def search_goal_progress_history(
    query: str = "",
    goal_id: str | None = None,
    limit: int = 5,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Search active goals, past daily check-ins, and PII-redacted reflection memories.

    Combines keyword overlap and vector similarity to surface relevant history,
    blockers, preferences, and goal IDs. Pass an empty query string to list recent
    active goals and check-ins.

    Args:
        query: Keywords or natural-language topic to search (empty lists recent records).
        goal_id: Optional goal identifier to scope the search to one goal.
        limit: Maximum number of matches to return (1 to 20).

    Returns:
        Dictionary matching GoalHistoryResult with ranked matches, or ToolErrorResult
        if input validation or storage lookup fails.
    """
    try:
        validated = GoalHistoryQuery.model_validate(
            {"query": query, "goal_id": goal_id, "limit": limit}
        )
    except ValidationError as exc:
        return _format_validation_error(exc, "search_goal_progress_history")

    active_store = get_default_store()
    user_id = _resolve_user_id(tool_context)
    try:
        raw = active_store.search_history(
            user_id=user_id,
            query=validated.query,
            goal_id=validated.goal_id,
            limit=validated.limit,
        )
    except Exception as exc:
        return _error_response(
            error_code="STORAGE_READ_ERROR",
            message=f"History search failed: {type(exc).__name__}",
            recovery_instruction="Inform the user that history lookup failed and offer to continue without historical context.",
        )

    matches = [GoalHistoryMatch(**m) for m in raw["matches"]]
    return GoalHistoryResult(
        query=validated.query,
        total_active_goals=raw["total_active_goals"],
        matches=matches,
    ).model_dump()


def commit_weekly_schedule_to_calendar(
    goal_id: str,
    week_start_date: str,
    blocks: list[dict[str, Any]],
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Commit weekly focus time blocks for an active goal to the user's schedule.

    High-stakes action protected by human-in-the-loop confirmation. Validates
    schedule capacity, writes a portable JSON schedule artifact locally, and
    persists the commitment record.

    Args:
        goal_id: Active goal identifier to associate with the schedule.
        week_start_date: Monday start date of the week in ISO YYYY-MM-DD format.
        blocks: List of time block dicts, each with day_of_week ('Monday'..'Sunday'),
            start_time ('HH:MM' 24h), duration_minutes (15-240), and focus_task (str).

    Returns:
        Dictionary matching WeeklyScheduleResult on success, or ToolErrorResult
        with status='error' and recovery_instruction on validation/capacity error.
    """
    try:
        validated = WeeklyScheduleInput.model_validate(
            {
                "goal_id": goal_id,
                "week_start_date": week_start_date,
                "blocks": blocks,
            }
        )
    except ValidationError as exc:
        return _format_validation_error(exc, "commit_weekly_schedule_to_calendar")

    try:
        date.fromisoformat(validated.week_start_date)
    except ValueError:
        return _error_response(
            error_code="INVALID_WEEK_START",
            message=f"week_start_date '{validated.week_start_date}' is not valid YYYY-MM-DD.",
            recovery_instruction="Provide week_start_date in ISO YYYY-MM-DD format and retry.",
        )

    active_store = get_default_store()
    user_id = _resolve_user_id(tool_context)
    goal = active_store.get_goal(user_id=user_id, goal_id=validated.goal_id)
    if goal is None:
        return _error_response(
            error_code="GOAL_NOT_FOUND",
            message=f"Cannot commit schedule: active goal '{validated.goal_id}' was not found.",
            recovery_instruction=(
                "Call search_goal_progress_history with query='' to find an existing "
                "goal_id or create a milestone roadmap first."
            ),
        )

    total_hours = round(sum(b.duration_minutes for b in validated.blocks) / 60.0, 2)
    budget = float(goal["weekly_hours_available"])
    if total_hours > budget * 1.25:
        return _error_response(
            error_code="SCHEDULE_EXCEEDS_WEEKLY_BUDGET",
            message=(
                f"Proposed blocks total {total_hours}h, exceeding the goal's "
                f"{budget}h/wk budget."
            ),
            recovery_instruction=(
                "Trim or shorten the proposed blocks to stay within the user's weekly "
                "hour budget, then request confirmation again."
            ),
        )

    cfg = load_config()
    target_dir = cfg.artifacts_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    artifact_file = target_dir / f"schedule_{validated.goal_id}_{validated.week_start_date}.json"
    safe_blocks = redact_pii([b.model_dump() for b in validated.blocks])
    artifact_file.write_text(
        json.dumps(
            {
                "goal_id": validated.goal_id,
                "goal_title": goal["goal_title"],
                "week_start_date": validated.week_start_date,
                "total_hours": total_hours,
                "blocks": safe_blocks,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    commitment = active_store.save_commitment(
        user_id=user_id,
        goal_id=validated.goal_id,
        week_start_date=validated.week_start_date,
        blocks=safe_blocks,
        total_hours=total_hours,
        artifact_path=str(artifact_file),
    )

    return WeeklyScheduleResult(
        commitment_id=commitment["commitment_id"],
        goal_id=validated.goal_id,
        week_start_date=validated.week_start_date,
        committed_blocks=len(validated.blocks),
        total_committed_hours=total_hours,
        schedule_artifact_path=str(artifact_file),
        summary=(
            f"Committed {len(validated.blocks)} focus blocks ({total_hours}h) for "
            f"week of {validated.week_start_date}."
        ),
    ).model_dump()


def delete_goal_permanently(
    goal_id: str,
    reason: str = "User requested permanent removal.",
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Permanently delete a goal and all of its check-ins, schedules, and memories.

    Destructive action protected by human-in-the-loop confirmation.

    Args:
        goal_id: Identifier of the active goal to permanently remove.
        reason: Brief explanation of why the goal is being deleted.

    Returns:
        Dictionary matching DeleteGoalResult on success, or ToolErrorResult if
        the goal_id does not exist or validation fails.
    """
    try:
        validated = DeleteGoalInput.model_validate({"goal_id": goal_id, "reason": reason})
    except ValidationError as exc:
        return _format_validation_error(exc, "delete_goal_permanently")

    active_store = get_default_store()
    user_id = _resolve_user_id(tool_context)
    deleted = active_store.delete_goal(user_id=user_id, goal_id=validated.goal_id)
    if deleted is None:
        return _error_response(
            error_code="GOAL_NOT_FOUND",
            message=f"No active goal found with goal_id '{validated.goal_id}'.",
            recovery_instruction=(
                "Call search_goal_progress_history with query='' to verify existing "
                "goal IDs before attempting deletion."
            ),
        )

    if tool_context is not None and tool_context.state.get("active_goal_id") == validated.goal_id:
        tool_context.state["active_goal_id"] = ""
        tool_context.state["active_goal_summary"] = ""

    return DeleteGoalResult(
        deleted_goal_id=deleted["deleted_goal_id"],
        deleted_goal_title=deleted["deleted_goal_title"],
        removed_checkins=deleted["removed_checkins"],
        message=(
            f"Permanently deleted goal '{deleted['deleted_goal_title']}' "
            f"({deleted['deleted_goal_id']}) and {deleted['removed_checkins']} check-in(s)."
        ),
    ).model_dump()


# ADK FunctionTool wrappers with HITL confirmation gates (used inside LlmAgent, NOT Workflow edges)
commit_weekly_schedule_tool = FunctionTool(
    commit_weekly_schedule_to_calendar, require_confirmation=True
)
delete_goal_tool = FunctionTool(delete_goal_permanently, require_confirmation=True)
