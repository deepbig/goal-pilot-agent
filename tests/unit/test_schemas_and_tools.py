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

"""Unit tests for GoalPilot tools, Pydantic schemas, HITL flags, and ADK 2.14 rules."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from google.adk.tools import BaseTool

from app.agent import app as adk_app
from app.agent import root_agent
from app.config import load_config
from app.schemas import GoalIntakeSummary
from app.sub_agents import create_intake_coach_agent
from app.tools import (
    commit_weekly_schedule_to_calendar,
    commit_weekly_schedule_tool,
    create_milestone_roadmap,
    delete_goal_permanently,
    delete_goal_tool,
    record_daily_checkin_progress,
    search_goal_progress_history,
)
from app.workflows import create_roadmap_workflow


def _future_date(days: int = 30) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def test_create_milestone_roadmap_success_and_guided_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOAL_PILOT_DATA_DB_PATH", str(tmp_path / "test_data.db"))

    # Success case
    res = create_milestone_roadmap(
        goal_title="Complete Python Async Mastery",
        target_date=_future_date(42),
        weekly_hours_available=8.0,
        success_metric="Build and test 2 async services with 90%+ test coverage.",
        category="learning",
        milestones=[
            {
                "week_number": 1,
                "title": "Event loop & tasks fundamentals",
                "measurable_kpi": "Finish 5 async exercises",
                "estimated_hours": 6.0,
                "is_buffer_week": False,
            },
            {
                "week_number": 2,
                "title": "Buffer & async SQLite service",
                "measurable_kpi": "Ship prototype with unit tests",
                "estimated_hours": 7.0,
                "is_buffer_week": True,
            },
        ],
    )
    assert res["status"] == "success"
    assert res["goal_id"].startswith("gp-")
    assert res["total_milestones"] == 2
    assert res["total_estimated_hours"] == 13.0

    # Guided error: past target date
    past_res = create_milestone_roadmap(
        goal_title="Past Goal",
        target_date="2020-01-01",
        weekly_hours_available=5.0,
        success_metric="Finish something",
        milestones=[
            {
                "week_number": 1,
                "title": "Week one",
                "measurable_kpi": "Do task",
                "estimated_hours": 3.0,
            }
        ],
    )
    assert past_res["status"] == "error"
    assert past_res["error_code"] == "PAST_TARGET_DATE"
    assert "future" in past_res["recovery_instruction"].lower()

    # Guided error: invalid date format
    bad_date = create_milestone_roadmap(
        goal_title="Bad Date Goal",
        target_date="next-friday",
        weekly_hours_available=5.0,
        success_metric="Finish something",
        milestones=[
            {
                "week_number": 1,
                "title": "Week one",
                "measurable_kpi": "Do task",
                "estimated_hours": 3.0,
            }
        ],
    )
    assert bad_date["status"] == "error"
    assert bad_date["error_code"] == "INVALID_TARGET_DATE"
    assert "YYYY-MM-DD" in bad_date["recovery_instruction"]

    # Guided error: overcommitted milestone hours
    over_res = create_milestone_roadmap(
        goal_title="Overloaded Goal",
        target_date=_future_date(30),
        weekly_hours_available=4.0,
        success_metric="Ship project",
        milestones=[
            {
                "week_number": 1,
                "title": "Impossible week",
                "measurable_kpi": "Work 20 hours",
                "estimated_hours": 20.0,
            }
        ],
    )
    assert over_res["status"] == "error"
    assert over_res["error_code"] == "OVERCOMMITTED_MILESTONE"
    assert "recovery_instruction" in over_res


def test_checkin_search_schedule_and_delete_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOAL_PILOT_DATA_DB_PATH", str(tmp_path / "lifecycle.db"))
    monkeypatch.setenv("GOAL_PILOT_ARTIFACTS_DIR", str(tmp_path / "schedules"))

    created = create_milestone_roadmap(
        goal_title="Run 5K Comfortably",
        target_date=_future_date(56),
        weekly_hours_available=4.0,
        success_metric="Complete a 5K jog without stopping.",
        category="fitness",
        milestones=[
            {
                "week_number": 1,
                "title": "3x20min walk-jog intervals",
                "measurable_kpi": "Complete 3 sessions",
                "estimated_hours": 2.0,
            }
        ],
    )
    goal_id = created["goal_id"]

    # Record check-in
    chk = record_daily_checkin_progress(
        goal_id=goal_id,
        completed_tasks=["Completed 20-minute interval jog"],
        hours_spent=0.5,
        effort_rating=4,
        blockers="Slight rain in the morning",
        reflection_note="Warmup helped knees feel great.",
    )
    assert chk["status"] == "success"
    assert chk["current_streak_days"] >= 1

    # Missing goal check-in returns guided error
    missing_chk = record_daily_checkin_progress(
        goal_id="gp-doesnotexist",
        completed_tasks=["Task"],
        hours_spent=1.0,
        effort_rating=3,
    )
    assert missing_chk["status"] == "error"
    assert missing_chk["error_code"] == "GOAL_NOT_FOUND"
    assert "search_goal_progress_history" in missing_chk["recovery_instruction"]

    # Search progress history
    found = search_goal_progress_history(query="interval jog")
    assert found["status"] == "success"
    assert found["total_active_goals"] == 1
    assert len(found["matches"]) >= 1

    # Commit weekly schedule (over budget -> guided error)
    over_sched = commit_weekly_schedule_to_calendar(
        goal_id=goal_id,
        week_start_date=_future_date(7),
        blocks=[
            {
                "day_of_week": "Monday",
                "start_time": "07:00",
                "duration_minutes": 240,
                "focus_task": "Long session 1",
            },
            {
                "day_of_week": "Wednesday",
                "start_time": "07:00",
                "duration_minutes": 240,
                "focus_task": "Long session 2",
            },
        ],
    )
    assert over_sched["status"] == "error"
    assert over_sched["error_code"] == "SCHEDULE_EXCEEDS_WEEKLY_BUDGET"

    # Commit weekly schedule (valid)
    sched = commit_weekly_schedule_to_calendar(
        goal_id=goal_id,
        week_start_date=_future_date(7),
        blocks=[
            {
                "day_of_week": "Monday",
                "start_time": "07:00",
                "duration_minutes": 30,
                "focus_task": "Interval jog 1",
            },
            {
                "day_of_week": "Thursday",
                "start_time": "07:00",
                "duration_minutes": 30,
                "focus_task": "Interval jog 2",
            },
        ],
    )
    assert sched["status"] == "success"
    assert sched["committed_blocks"] == 2
    assert Path(sched["schedule_artifact_path"]).exists()

    # Delete goal permanently
    deleted = delete_goal_permanently(goal_id=goal_id, reason="Completed early")
    assert deleted["status"] == "success"
    assert deleted["deleted_goal_id"] == goal_id
    assert deleted["removed_checkins"] == 1

    # Deleting again returns guided error
    deleted_again = delete_goal_permanently(goal_id=goal_id)
    assert deleted_again["status"] == "error"
    assert deleted_again["error_code"] == "GOAL_NOT_FOUND"


def test_adk_compatibility_and_model_routing() -> None:
    cfg = load_config()
    assert cfg.fast_model == "gemini-3.8-flash"
    assert cfg.planner_model == "gemini-4-argon"
    assert cfg.compaction_model == "gemini-3.5-flash-lite"

    # App & root agent names stay aligned for A2A & evals
    assert adk_app.name == "app"
    assert root_agent is not None
    assert root_agent.name == "goal_pilot_agent"
    assert adk_app.resumability_config is not None
    assert adk_app.resumability_config.is_resumable is True
    assert adk_app.events_compaction_config is not None

    # HITL confirmation gates configured on high-stakes tools
    assert bool(getattr(commit_weekly_schedule_tool, "_require_confirmation", False)) is True
    assert bool(getattr(delete_goal_tool, "_require_confirmation", False)) is True

    # Leaf output_schema agent has zero tools and disallows transfers
    intake = create_intake_coach_agent(cfg)
    assert intake.output_schema is GoalIntakeSummary
    assert intake.tools == []
    assert intake.disallow_transfer_to_parent is True

    # Planner sub-agent uses Pro reasoning model
    sub_by_name = {a.name: a for a in root_agent.sub_agents}
    assert sub_by_name["milestone_planner_agent"].model.model == "gemini-4-argon"
    assert sub_by_name["checkin_tracker_agent"].model.model == "gemini-3.8-flash"
    assert sub_by_name["commitment_agent"].model.model == "gemini-3.8-flash"

    # Workflow edges must NOT contain BaseTool nodes with require_confirmation=True
    wf = create_roadmap_workflow(cfg)
    for edge in wf.edges:
        endpoints = edge if isinstance(edge, tuple) else (edge.source, edge.target)
        for endpoint in endpoints:
            if isinstance(endpoint, BaseTool):
                assert not getattr(endpoint, "_require_confirmation", False)
