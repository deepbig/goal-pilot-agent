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

"""Centralized configuration and model routing settings for GoalPilot."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class GoalPilotConfig:
    """Immutable runtime configuration loaded from environment variables."""

    app_name: str
    root_agent_name: str
    fast_model: str
    planner_model: str
    compaction_model: str
    data_db_path: Path
    memory_db_path: Path
    session_db_path: Path
    adk_memory_db_path: Path
    artifacts_dir: Path
    enable_cloud_dlp: bool
    secret_prefix: str
    compaction_token_threshold: int
    compaction_event_retention_size: int
    max_weekly_focus_hours: float


def load_config() -> GoalPilotConfig:
    """Load GoalPilot settings from environment variables with safe defaults."""
    load_dotenv(_PROJECT_ROOT / ".env", override=False)
    adk_dir = _PROJECT_ROOT / ".adk"
    return GoalPilotConfig(
        app_name=os.environ.get("GOAL_PILOT_APP_NAME", "app"),
        root_agent_name="goal_pilot_agent",
        fast_model=os.environ.get("GOAL_PILOT_FAST_MODEL", "gemini-3.8-flash"),
        planner_model=os.environ.get("GOAL_PILOT_PLANNER_MODEL", "gemini-4-argon"),
        compaction_model=os.environ.get(
            "GOAL_PILOT_COMPACTION_MODEL", "gemini-3.5-flash-lite"
        ),
        data_db_path=Path(
            os.environ.get("GOAL_PILOT_DATA_DB_PATH", str(adk_dir / "goal_pilot_data.db"))
        ),
        memory_db_path=Path(
            os.environ.get(
                "GOAL_PILOT_MEMORY_DB_PATH", str(adk_dir / "goal_pilot_memory.db")
            )
        ),
        session_db_path=Path(
            os.environ.get(
                "GOAL_PILOT_SESSION_DB_PATH", str(adk_dir / "goal_pilot_sessions.db")
            )
        ),
        adk_memory_db_path=Path(
            os.environ.get(
                "GOAL_PILOT_ADK_MEMORY_DB_PATH", str(adk_dir / "goal_pilot_adk_memory.db")
            )
        ),
        artifacts_dir=Path(
            os.environ.get("GOAL_PILOT_ARTIFACTS_DIR", str(adk_dir / "schedules"))
        ),
        enable_cloud_dlp=os.environ.get("ENABLE_CLOUD_DLP", "").lower()
        in ("1", "true", "yes"),
        secret_prefix=os.environ.get("GOAL_PILOT_SECRET_PREFIX", "goal-pilot"),
        compaction_token_threshold=int(
            os.environ.get("GOAL_PILOT_COMPACTION_TOKENS", "24000")
        ),
        compaction_event_retention_size=int(
            os.environ.get("GOAL_PILOT_COMPACTION_RETENTION", "6")
        ),
        max_weekly_focus_hours=float(
            os.environ.get("GOAL_PILOT_MAX_WEEKLY_HOURS", "40.0")
        ),
    )
