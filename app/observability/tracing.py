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

"""OpenTelemetry distributed tracing helpers compatible with ADK and Cloud Trace."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

_TRACER_NAME = "goal_pilot"


def get_tracer() -> trace.Tracer:
    """Return an OpenTelemetry tracer backed by the active global TracerProvider."""
    return trace.get_tracer(_TRACER_NAME)


def get_current_trace_ids() -> tuple[str | None, str | None]:
    """Return active hex (trace_id, span_id) if inside a valid OTEL span."""
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if ctx is not None and ctx.is_valid:
        return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")
    return None, None


@contextlib.contextmanager
def traced_span(
    span_name: str, attributes: dict[str, Any] | None = None
) -> Iterator[Span]:
    """Open a nested OpenTelemetry span with safe attribute setting and error recording."""
    tracer = get_tracer()
    with tracer.start_as_current_span(span_name) as span:
        if attributes:
            for key, value in attributes.items():
                if value is not None:
                    span.set_attribute(key, str(value) if not isinstance(value, (bool, int, float, str)) else value)
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise
