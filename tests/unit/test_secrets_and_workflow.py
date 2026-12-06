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

"""Unit tests for SecretManagerProvider and deterministic Workflow node."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.observability.pii import redact_pii
from app.schemas import MilestoneItem, MilestonePlanDraft
from app.secrets import SecretManagerProvider
from app.workflows import persist_roadmap_draft


class _FakeSecretClient:
    def __init__(self, value: str) -> None:
        self.calls = 0
        self._value = value

    def access_secret_version(self, request: dict[str, str]) -> SimpleNamespace:
        self.calls += 1
        return SimpleNamespace(
            payload=SimpleNamespace(data=self._value.encode("utf-8"))
        )


def test_secret_provider_env_fallback_and_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CALENDAR_WEBHOOK_TOKEN", "env-token-123456")
    provider = SecretManagerProvider(project_id="YOUR_PROJECT_ID")
    val = provider.get_secret("CALENDAR_WEBHOOK_TOKEN")
    assert val == "env-token-123456"
    # Registered with redactor automatically
    assert redact_pii("Leak: env-token-123456") == "Leak: [REDACTED_SECRET]"

    monkeypatch.delenv("CALENDAR_WEBHOOK_TOKEN")
    fake_client = _FakeSecretClient("sm-secret-abcdef987")
    gcp_provider = SecretManagerProvider(
        project_id="example-sandbox-proj",
        secret_prefix="goal-pilot",
        client=fake_client,
    )
    first = gcp_provider.get_secret("CALENDAR_WEBHOOK_TOKEN")
    second = gcp_provider.get_secret("CALENDAR_WEBHOOK_TOKEN")
    assert first == "sm-secret-abcdef987"
    assert second == "sm-secret-abcdef987"
    assert fake_client.calls == 1
    assert redact_pii("Leak: sm-secret-abcdef987") == "Leak: [REDACTED_SECRET]"


def test_workflow_persist_roadmap_draft_node(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GOAL_PILOT_DATA_DB_PATH", str(tmp_path / "wf.db"))
    draft = MilestonePlanDraft(
        goal_title="Ship Open-Source CLI",
        category="career",
        target_date=(date.today() + timedelta(days=28)).isoformat(),
        weekly_hours_available=6.0,
        success_metric="Publish v0.1 package with documentation.",
        milestones=[
            MilestoneItem(
                week_number=1,
                title="Core CLI parser",
                measurable_kpi="3 commands passing pytest",
                estimated_hours=5.0,
            )
        ],
    )
    events = list(persist_roadmap_draft(ctx=SimpleNamespace(state={}), node_input=draft))
    assert len(events) == 2
    assert events[1].output["status"] == "success"
    assert events[1].output["goal_id"].startswith("gp-")
