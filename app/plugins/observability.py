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

"""Runner-wide Observability Plugin capturing tool intent, outcome, latency, and OTEL spans."""

from __future__ import annotations

import time
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools import BaseTool, ToolContext
from google.genai import types

from app.observability.logging import get_logger, set_log_context
from app.observability.pii import redact_pii
from app.observability.tracing import get_tracer
from app.schemas import ToolErrorResult

_logger = get_logger("plugins.observability")


def _extract_ids_from_context(ctx: Any) -> tuple[str | None, str | None, str | None]:
    agent_name = getattr(ctx, "agent_name", None)
    session_id: str | None = None
    user_id: str | None = None
    session = getattr(ctx, "session", None)
    if session is not None:
        session_id = getattr(session, "id", None)
        user_id = getattr(session, "user_id", None)
    else:
        inv = getattr(ctx, "_invocation_context", None)
        if inv is not None:
            user_id = getattr(inv, "user_id", None)
            inv_session = getattr(inv, "session", None)
            if inv_session is not None:
                session_id = getattr(inv_session, "id", None)
    return session_id, user_id, agent_name


class GoalPilotObservabilityPlugin(BasePlugin):
    """Captures structured intent vs. outcome logs and OpenTelemetry spans."""

    def __init__(self, name: str = "goal_pilot_observability") -> None:
        super().__init__(name=name)
        self._tool_spans: dict[str, Any] = {}

    async def before_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        session_id, user_id, _ = _extract_ids_from_context(callback_context)
        set_log_context(
            session_id=session_id,
            user_id=user_id,
            agent_name=agent.name,
        )
        _logger.info(
            "Agent execution started",
            extra={
                "event_type": "agent_start",
                "agent_name": agent.name,
            },
        )
        return None

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> types.Content | None:
        _logger.info(
            "Agent execution finished",
            extra={
                "event_type": "agent_finish",
                "agent_name": agent.name,
            },
        )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Log intended tool call and redacted arguments, and start tool OTEL span."""
        session_id, user_id, agent_name = _extract_ids_from_context(tool_context)
        set_log_context(session_id=session_id, user_id=user_id, agent_name=agent_name)

        call_key = f"{id(tool_context)}:{tool.name}"
        tool_context.state[f"temp:tool_start:{tool.name}"] = time.perf_counter()

        tracer = get_tracer()
        span = tracer.start_span(f"goal_pilot.tool.{tool.name}")
        span.set_attribute("tool.name", tool.name)
        if agent_name:
            span.set_attribute("gen_ai.agent.name", agent_name)
        if session_id:
            span.set_attribute("goal_pilot.session_id", session_id)
        self._tool_spans[call_key] = span

        _logger.info(
            "Tool intent captured",
            extra={
                "event_type": "tool_intent",
                "agent_name": agent_name,
                "structured_data": {
                    "tool_name": tool.name,
                    "intended_args": redact_pii(tool_args),
                },
            },
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Log actual tool outcome, status, and duration_ms, and end OTEL span."""
        _, _, agent_name = _extract_ids_from_context(tool_context)
        start = tool_context.state.get(f"temp:tool_start:{tool.name}")
        duration_ms = (
            round((time.perf_counter() - float(start)) * 1000.0, 2)
            if start is not None
            else None
        )

        status = result.get("status", "unknown") if isinstance(result, dict) else "unknown"
        error_code = result.get("error_code") if isinstance(result, dict) else None

        call_key = f"{id(tool_context)}:{tool.name}"
        span = self._tool_spans.pop(call_key, None)
        if span is not None:
            span.set_attribute("tool.status", str(status))
            if duration_ms is not None:
                span.set_attribute("tool.duration_ms", duration_ms)
            if error_code:
                span.set_attribute("tool.error_code", str(error_code))
            span.end()

        _logger.info(
            "Tool outcome captured",
            extra={
                "event_type": "tool_outcome",
                "agent_name": agent_name,
                "structured_data": {
                    "tool_name": tool.name,
                    "status": status,
                    "error_code": error_code,
                    "duration_ms": duration_ms,
                    "outcome_summary": redact_pii(result),
                },
            },
        )
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict[str, Any] | None:
        """Convert unexpected tool exceptions into structured guided error responses."""
        _, _, agent_name = _extract_ids_from_context(tool_context)
        call_key = f"{id(tool_context)}:{tool.name}"
        span = self._tool_spans.pop(call_key, None)
        if span is not None:
            span.record_exception(error)
            span.end()

        _logger.error(
            "Unhandled tool execution error",
            extra={
                "event_type": "tool_exception",
                "agent_name": agent_name,
                "structured_data": {
                    "tool_name": tool.name,
                    "error_type": type(error).__name__,
                    "intended_args": redact_pii(tool_args),
                },
            },
        )
        return ToolErrorResult(
            error_code="UNEXPECTED_TOOL_ERROR",
            message=f"Tool '{tool.name}' encountered an internal error ({type(error).__name__}).",
            recovery_instruction=(
                "Explain the temporary issue concisely and verify input values with the user before retrying."
            ),
            retryable=True,
        ).model_dump()
