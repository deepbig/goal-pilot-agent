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

"""Unit tests for persistent GoalPilotStore hybrid search and async memory extraction."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.memory.async_extractor import (
    extract_and_persist_memories,
    schedule_async_memory_extraction,
)
from app.memory.store import GoalPilotStore


def test_store_persists_across_instances_and_redacts_pii(tmp_path: Path) -> None:
    db_file = tmp_path / "memory.db"
    store_a = GoalPilotStore(db_file)
    inserted = store_a.add_memory(
        user_id="u1",
        category="preference",
        content="I prefer deep work sessions in the morning; email me at test@example.com.",
    )
    assert inserted is not None
    assert "test@example.com" not in inserted["content"]
    assert "[REDACTED_EMAIL]" in inserted["content"]

    # Re-open from disk to prove persistence
    store_b = GoalPilotStore(db_file)
    results = store_b.search_history(user_id="u1", query="morning deep work")
    assert len(results["matches"]) == 1
    assert results["matches"][0]["source"] == "memory"
    assert "[REDACTED_EMAIL]" in results["matches"][0]["snippet"]


@pytest.mark.asyncio
async def test_async_memory_extraction_non_blocking_task(tmp_path: Path) -> None:
    store = GoalPilotStore(tmp_path / "async_mem.db")
    turn_text = (
        "I prefer studying on weekends for 4 hours. "
        "I got stuck on async generators today. "
        "I learned that writing small unit tests first helped me finish faster."
    )
    task = schedule_async_memory_extraction(
        user_id="u_async",
        turn_text=turn_text,
        store=store,
    )
    assert task is not None
    saved = await asyncio.wait_for(task, timeout=5.0)
    assert saved == 3

    # Direct coroutine deduplicates identical snippets
    saved_dup = await extract_and_persist_memories(
        user_id="u_async", turn_text=turn_text, store=store
    )
    assert saved_dup == 0
