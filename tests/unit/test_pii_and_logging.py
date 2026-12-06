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

"""Unit tests for PII redaction and structured JSON log formatting."""

from __future__ import annotations

import json
import logging

from app.observability.logging import (
    JsonLogFormatter,
    clear_log_context,
    set_log_context,
)
from app.observability.pii import redact_pii, register_secret_value


def test_redact_pii_scrubs_strings_containers_and_secrets() -> None:
    register_secret_value("super-secret-webhook-9988")
    fake_google_key = "AIza" + "SyDummyKeyValueForTesting1234567890"
    payload = {
        "user_note": "Reach me at alice@example.com or 555-234-5678, SSN 123-45-6789.",
        "api_key": fake_google_key,
        "raw_key_in_text": f"Key={fake_google_key}",
        "nested": [
            "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc.def",
            "Webhook token super-secret-webhook-9988",
        ],
    }
    scrubbed = redact_pii(payload)
    assert "alice@example.com" not in scrubbed["user_note"]
    assert "555-234-5678" not in scrubbed["user_note"]
    assert "123-45-6789" not in scrubbed["user_note"]
    assert "[REDACTED_EMAIL]" in scrubbed["user_note"]
    assert "[REDACTED_PHONE]" in scrubbed["user_note"]
    assert "[REDACTED_SSN]" in scrubbed["user_note"]
    assert scrubbed["api_key"] == "[REDACTED_FIELD]"
    assert "[REDACTED_SECRET]" in scrubbed["raw_key_in_text"]
    assert "[REDACTED_TOKEN]" in scrubbed["nested"][0]
    assert "[REDACTED_SECRET]" in scrubbed["nested"][1]


def test_json_log_formatter_includes_context_and_redacts_message() -> None:
    formatter = JsonLogFormatter()
    set_log_context(
        session_id="sess-123",
        user_id="user-456",
        agent_name="checkin_tracker_agent",
    )
    try:
        record = logging.LogRecord(
            name="goal_pilot.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=42,
            msg="User email is bob@example.org",
            args=(),
            exc_info=None,
        )
        record.event_type = "tool_intent"
        record.structured_data = {"email": "bob@example.org", "goal_id": "gp-1111"}

        rendered = formatter.format(record)
        parsed = json.loads(rendered)
        assert parsed["level"] == "INFO"
        assert parsed["session_id"] == "sess-123"
        assert parsed["user_id"] == "user-456"
        assert parsed["agent_name"] == "checkin_tracker_agent"
        assert parsed["event_type"] == "tool_intent"
        assert "bob@example.org" not in rendered
        assert "[REDACTED_EMAIL]" in parsed["message"]
        assert parsed["data"]["email"] == "[REDACTED_FIELD]"
        assert parsed["data"]["goal_id"] == "gp-1111"
    finally:
        clear_log_context()
