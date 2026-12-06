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

"""Unit tests for GoalPilotObservabilityPlugin intent/outcome capture and OTEL spans."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.plugins.observability import GoalPilotObservabilityPlugin


@pytest.mark.asyncio
async def test_observability_plugin_intent_outcome_and_error_recovery() -> None:
    exporter = InMemorySpanExporter()
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    plugin = GoalPilotObservabilityPlugin()
    tool = SimpleNamespace(name="record_daily_checkin_progress")
    tool_ctx = SimpleNamespace(
        agent_name="checkin_tracker_agent",
        state={},
        session=SimpleNamespace(id="sess-obs-1", user_id="user-obs-1"),
    )

    assert (
        await plugin.before_tool_callback(
            tool=tool,
            tool_args={"goal_id": "gp-1234", "reflection_note": "bob@example.com"},
            tool_context=tool_ctx,
        )
        is None
    )
    assert (
        await plugin.after_tool_callback(
            tool=tool,
            tool_args={"goal_id": "gp-1234"},
            tool_context=tool_ctx,
            result={"status": "success", "current_streak_days": 3},
        )
        is None
    )

    spans = exporter.get_finished_spans()
    assert any(s.name == "goal_pilot.tool.record_daily_checkin_progress" for s in spans)

    # Error callback returns guided recovery dict instead of crashing
    err_result = await plugin.on_tool_error_callback(
        tool=tool,
        tool_args={"goal_id": "gp-1234"},
        tool_context=tool_ctx,
        error=RuntimeError("boom"),
    )
    assert err_result is not None
    assert err_result["status"] == "error"
    assert err_result["error_code"] == "UNEXPECTED_TOOL_ERROR"
    assert "recovery_instruction" in err_result
