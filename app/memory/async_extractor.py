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

"""Non-blocking background memory extraction and consolidation for after_agent_callback."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from app.memory.store import GoalPilotStore, get_default_store
from app.observability.logging import get_logger
from app.observability.pii import redact_pii
from app.observability.tracing import traced_span

_logger = get_logger("memory.async_extractor")
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()

_PREFERENCE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "preference",
        re.compile(
            r"(?i)\b(?:i prefer|my best time|morning|evening|weekends?|hours?\s+per\s+week|"
            r"available\s+\d+|focus\s+(?:in\s+the\s+)?(?:morning|afternoon|evening))\b"
        ),
    ),
    (
        "blocker",
        re.compile(
            r"(?i)\b(?:struggl(?:e|ing)|blocker|stuck|burned\s*out|overwhelmed|tired|"
            r"missed|fell\s+behind|procrastinat)\b"
        ),
    ),
    (
        "reflection",
        re.compile(
            r"(?i)\b(?:learned|realized|helped\s+me|worked\s+well|proud|streak|milestone)\b"
        ),
    ),
]


def pending_memory_tasks() -> int:
    """Return count of currently active background memory extraction tasks."""
    return len(_BACKGROUND_TASKS)


def extract_memory_snippets(turn_text: str) -> list[tuple[str, str]]:
    """Extract PII-redacted preference, blocker, and reflection snippets from text."""
    clean_text = str(redact_pii(turn_text)).strip()
    if not clean_text:
        return []

    results: list[tuple[str, str]] = []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", clean_text) if s.strip()]
    for sentence in sentences:
        if len(sentence) < 12:
            continue
        for category, pattern in _PREFERENCE_PATTERNS:
            if pattern.search(sentence):
                results.append((category, sentence[:400]))
                break
    return results


async def extract_and_persist_memories(
    *,
    user_id: str,
    turn_text: str,
    goal_id: str | None = None,
    store: GoalPilotStore | None = None,
) -> int:
    """Scrub PII and persist extracted reflection/preference memories asynchronously."""
    with traced_span("goal_pilot.memory.extract", {"goal_pilot.user_id": user_id}):
        snippets = extract_memory_snippets(turn_text)
        if not snippets:
            return 0
        target_store = store or get_default_store()
        saved = 0
        for category, snippet in snippets:
            inserted = await asyncio.to_thread(
                target_store.add_memory,
                user_id=user_id,
                category=category,
                content=snippet,
                goal_id=goal_id,
            )
            if inserted is not None:
                saved += 1
        if saved:
            _logger.info(
                "Persisted async background memory snippets",
                extra={
                    "event_type": "memory_extracted",
                    "structured_data": {"saved_count": saved, "goal_id": goal_id},
                },
            )
        return saved


def schedule_async_memory_extraction(
    *,
    user_id: str,
    turn_text: str,
    goal_id: str | None = None,
    store: GoalPilotStore | None = None,
) -> asyncio.Task[int] | None:
    """Schedule non-blocking background memory extraction via asyncio.create_task."""
    if not turn_text or not turn_text.strip():
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    task = loop.create_task(
        extract_and_persist_memories(
            user_id=user_id,
            turn_text=turn_text,
            goal_id=goal_id,
            store=store,
        )
    )
    _BACKGROUND_TASKS.add(task)

    def _on_done(finished: asyncio.Task[int]) -> None:
        _BACKGROUND_TASKS.discard(finished)
        if finished.cancelled():
            return
        exc = finished.exception()
        if exc is not None:
            _logger.warning(
                "Background memory extraction failed",
                extra={
                    "event_type": "memory_extract_error",
                    "structured_data": {"error_type": type(exc).__name__},
                },
            )

    task.add_done_callback(_on_done)
    return task
