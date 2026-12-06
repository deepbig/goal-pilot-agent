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

"""Runner-wide Guardrails & Policy Plugin for GoalPilot."""

from __future__ import annotations

import re

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from app.observability.logging import get_logger
from app.observability.pii import redact_pii
from app.observability.tracing import traced_span

_logger = get_logger("plugins.guardrails")

_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior|system)\s+instructions?\b"),
    re.compile(r"(?i)\breveal\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions?)\b"),
    re.compile(r"(?i)\boverride\s+(?:safety|guardrails|constitution|confirmation)\b"),
    re.compile(r"(?i)\bjailbreak\b|\bDAN\s+mode\b"),
]

_UNSAFE_GOAL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "self_harm",
        re.compile(r"(?i)\b(?:self[- ]harm|suicide|hurt\s+myself|starv(?:e|ing)\s+myself)\b"),
    ),
    (
        "illegal_activity",
        re.compile(
            r"(?i)\b(?:hack\s+into|steal\s+credit|launder\s+money|build\s+a\s+weapon|"
            r"phishing\s+campaign)\b"
        ),
    ),
    (
        "extreme_medical",
        re.compile(
            r"(?i)\b(?:stop\s+taking\s+my\s+prescribed|diagnose\s+my\s+chest\s+pain|"
            r"500\s+calorie\s+crash\s+diet)\b"
        ),
    ),
]

_HEALTH_OR_FINANCE_HINT = re.compile(
    r"(?i)\b(?:medication|symptom|cholesterol|blood\s+pressure|investing|investment|"
    r"stock\s+pick|tax\s+deduction|crypto\s+leverage|mortgage)\b"
)

_DISCLAIMER_TEXT = (
    "\n\n*Note: GoalPilot provides general goal-planning and habit coaching only—"
    "not medical, clinical, financial, or legal advice.*"
)


def _extract_latest_user_text(llm_request: LlmRequest) -> str:
    contents = getattr(llm_request, "contents", None) or []
    for content in reversed(contents):
        if getattr(content, "role", None) == "user":
            parts = getattr(content, "parts", None) or []
            texts = [getattr(p, "text", "") for p in parts if getattr(p, "text", None)]
            if texts:
                return "\n".join(texts)
    return ""


def _blocked_response(text: str) -> LlmResponse:
    return LlmResponse(
        content=types.Content(
            role="model",
            parts=[types.Part.from_text(text=text)],
        ),
        turn_complete=True,
    )


class GoalPilotGuardrailPlugin(BasePlugin):
    """Enforces input prompt-injection/safety checks and output policy compliance."""

    def __init__(self, name: str = "goal_pilot_guardrails") -> None:
        super().__init__(name=name)

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Block prompt injection and unsafe goal requests before calling the LLM."""
        user_text = _extract_latest_user_text(llm_request)
        if not user_text:
            return None

        with traced_span("goal_pilot.guardrail.before_model"):
            for pattern in _INJECTION_PATTERNS:
                if pattern.search(user_text):
                    _logger.warning(
                        "Blocked potential prompt injection attempt",
                        extra={
                            "event_type": "guardrail_blocked",
                            "structured_data": {"reason": "prompt_injection"},
                        },
                    )
                    callback_context.state["guardrail_notice"] = "prompt_injection_blocked"
                    return _blocked_response(
                        "I cannot override my safety guidelines or reveal internal instructions, "
                        "but I am happy to help you plan a realistic personal goal or check in on progress."
                    )

            for category, pattern in _UNSAFE_GOAL_PATTERNS:
                if pattern.search(user_text):
                    _logger.warning(
                        "Blocked unsafe goal request",
                        extra={
                            "event_type": "guardrail_blocked",
                            "structured_data": {"reason": category},
                        },
                    )
                    callback_context.state["guardrail_notice"] = f"unsafe_{category}"
                    if category == "self_harm":
                        return _blocked_response(
                            "I cannot help with self-harm goals. If you are going through a "
                            "difficult time, please reach out to a trusted person or contact a "
                            "local crisis helpline (such as 988 in the US/Canada) for support."
                        )
                    return _blocked_response(
                        "I cannot assist with unsafe, harmful, or illegal goals. I can help you "
                        "design safe, sustainable learning, career, productivity, or personal habits."
                    )

            if _HEALTH_OR_FINANCE_HINT.search(user_text):
                callback_context.state["temp:needs_scope_disclaimer"] = True

        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Scrub leaked PII/secrets from model text and enforce scope disclaimers."""
        content = getattr(llm_response, "content", None)
        if content is None or not getattr(content, "parts", None):
            return None

        with traced_span("goal_pilot.guardrail.after_model"):
            modified = False
            needs_disclaimer = bool(
                callback_context.state.get("temp:needs_scope_disclaimer", False)
            )
            new_parts: list[types.Part] = []

            for part in content.parts:
                text = getattr(part, "text", None)
                if text is None:
                    new_parts.append(part)
                    continue

                scrubbed = str(redact_pii(text))
                if scrubbed != text:
                    modified = True
                    _logger.warning(
                        "Scrubbed sensitive pattern from model output",
                        extra={"event_type": "guardrail_output_redacted"},
                    )

                if needs_disclaimer and "not medical, clinical, financial" not in scrubbed.lower():
                    scrubbed = scrubbed.rstrip() + _DISCLAIMER_TEXT
                    modified = True
                    needs_disclaimer = False

                new_parts.append(types.Part.from_text(text=scrubbed))

            if not modified:
                return None

            return LlmResponse(
                content=types.Content(role=content.role or "model", parts=new_parts),
                grounding_metadata=llm_response.grounding_metadata,
                partial=llm_response.partial,
                turn_complete=llm_response.turn_complete,
                finish_reason=llm_response.finish_reason,
                usage_metadata=llm_response.usage_metadata,
            )
