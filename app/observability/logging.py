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

"""Structured JSON logging with async context propagation and PII redaction."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.observability.pii import redact_pii
from app.observability.tracing import get_current_trace_ids

_SESSION_ID_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "goal_pilot_session_id", default=None
)
_USER_ID_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "goal_pilot_user_id", default=None
)
_AGENT_NAME_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "goal_pilot_agent_name", default=None
)


def set_log_context(
    *,
    session_id: str | None = None,
    user_id: str | None = None,
    agent_name: str | None = None,
) -> None:
    """Bind correlation identifiers to the current async execution context."""
    if session_id is not None:
        _SESSION_ID_CTX.set(session_id)
    if user_id is not None:
        _USER_ID_CTX.set(user_id)
    if agent_name is not None:
        _AGENT_NAME_CTX.set(agent_name)


def clear_log_context() -> None:
    """Reset correlation identifiers in the current async context."""
    _SESSION_ID_CTX.set(None)
    _USER_ID_CTX.set(None)
    _AGENT_NAME_CTX.set(None)


class JsonLogFormatter(logging.Formatter):
    """Formats Python LogRecords as single-line PII-redacted JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        trace_id, span_id = get_current_trace_ids()
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_pii(record.getMessage()),
            "session_id": getattr(record, "session_id", None) or _SESSION_ID_CTX.get(),
            "user_id": getattr(record, "user_id", None) or _USER_ID_CTX.get(),
            "agent_name": getattr(record, "agent_name", None) or _AGENT_NAME_CTX.get(),
            "trace_id": getattr(record, "trace_id", None) or trace_id,
            "span_id": getattr(record, "span_id", None) or span_id,
            "event_type": getattr(record, "event_type", "log"),
        }

        extra_fields = getattr(record, "structured_data", None)
        if isinstance(extra_fields, dict):
            payload["data"] = redact_pii(extra_fields)

        if record.exc_info:
            payload["exception"] = redact_pii(self.formatException(record.exc_info))

        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_structured_logging(
    logger_name: str = "goal_pilot", level: int = logging.INFO
) -> logging.Logger:
    """Attach the JsonLogFormatter to the GoalPilot namespace logger once."""
    logger = logging.getLogger(logger_name)
    logger.setLevel(level)
    if not any(isinstance(h.formatter, JsonLogFormatter) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
    logger.propagate = False
    return logger


def get_logger(name: str = "goal_pilot") -> logging.Logger:
    """Return a configured GoalPilot child logger emitting structured JSON."""
    configure_structured_logging("goal_pilot")
    if name == "goal_pilot" or name.startswith("goal_pilot."):
        return logging.getLogger(name)
    return logging.getLogger(f"goal_pilot.{name}")
