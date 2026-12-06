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

"""Process-wide ADK session/artifact/memory services shared by every serving surface.

Registered under ``shared://`` so the ADK web routes, the A2A path, and the
reasoning_engine adapter share one instance: a session created on any surface
is visible to the others.
"""

from __future__ import annotations

import functools
import os
from pathlib import Path

from google.adk.artifacts import GcsArtifactService, InMemoryArtifactService
from google.adk.cli.service_registry import get_service_registry
from google.adk.cli.utils.service_factory import (
    create_memory_service_from_options,
    create_session_service_from_options,
)

SESSION_SERVICE_URI = "shared://session"
ARTIFACT_SERVICE_URI = "shared://artifact"
MEMORY_SERVICE_URI = "shared://memory"

_AGENT_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)


def _use_in_memory() -> bool:
    return os.environ.get("USE_IN_MEMORY_SESSION", "").lower() in (
        "1",
        "true",
        "yes",
    )


@functools.cache
def get_session_service():
    """Process-wide session service shared across every serving surface."""
    if uri := os.environ.get("SESSION_SERVICE_URI"):
        return create_session_service_from_options(
            base_dir=_AGENT_DIR, session_service_uri=uri
        )
    if agent_engine_id := os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_ID"):
        from google.adk.sessions.vertex_ai_session_service import VertexAiSessionService

        return VertexAiSessionService(
            project=os.environ.get("GOOGLE_CLOUD_PROJECT"),
            # Runtime-injected agent-engine region, not GOOGLE_CLOUD_LOCATION
            # (which agent.py pins to "global").
            location=os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_LOCATION")
            or os.environ.get("GOOGLE_CLOUD_LOCATION"),
            agent_engine_id=agent_engine_id,
        )
    if _use_in_memory():
        from google.adk.sessions.in_memory_session_service import InMemorySessionService

        return InMemorySessionService()

    from google.adk.sessions.sqlite_session_service import SqliteSessionService

    db_path = Path(
        os.environ.get(
            "GOAL_PILOT_SESSION_DB_PATH",
            str(Path(_AGENT_DIR) / ".adk" / "goal_pilot_sessions.db"),
        )
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSessionService(db_path=str(db_path))


@functools.cache
def get_memory_service():
    """Process-wide ADK memory service (Memory Bank on Agent Runtime, SQLite locally)."""
    if uri := os.environ.get("MEMORY_SERVICE_URI"):
        return create_memory_service_from_options(
            base_dir=_AGENT_DIR, memory_service_uri=uri
        )
    if agent_engine_id := os.environ.get("GOOGLE_CLOUD_AGENT_ENGINE_ID"):
        return create_memory_service_from_options(
            base_dir=_AGENT_DIR,
            memory_service_uri=(
                f"agentengine://projects/{os.environ.get('GOOGLE_CLOUD_PROJECT', '')}"
                f"/locations/{os.environ.get('GOOGLE_CLOUD_AGENT_ENGINE_LOCATION') or os.environ.get('GOOGLE_CLOUD_LOCATION', 'us-east1')}"
                f"/reasoningEngines/{agent_engine_id}"
            ),
        )
    if _use_in_memory():
        from google.adk.memory import InMemoryMemoryService

        return InMemoryMemoryService()

    from google.adk.memory import SqliteMemoryService

    db_path = Path(
        os.environ.get(
            "GOAL_PILOT_ADK_MEMORY_DB_PATH",
            str(Path(_AGENT_DIR) / ".adk" / "goal_pilot_adk_memory.db"),
        )
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteMemoryService(db_path=db_path)


@functools.cache
def get_artifact_service():
    """Process-wide artifact service: GCS when a bucket is set, else in-memory."""
    if bucket := os.environ.get("LOGS_BUCKET_NAME"):
        return GcsArtifactService(bucket_name=bucket)
    return InMemoryArtifactService()


_registry = get_service_registry()
_registry.register_session_service("shared", lambda uri, **kw: get_session_service())
_registry.register_artifact_service("shared", lambda uri, **kw: get_artifact_service())
_registry.register_memory_service("shared", lambda uri, **kw: get_memory_service())
