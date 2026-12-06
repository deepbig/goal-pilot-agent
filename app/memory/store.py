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

"""Persistent SQLite storage & hybrid keyword/vector retrieval for GoalPilot."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from app.config import load_config
from app.observability.logging import get_logger
from app.observability.pii import redact_pii

_logger = get_logger("memory.store")
_EMBEDDING_DIMS = 128
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def compute_text_embedding(text: str, dims: int = _EMBEDDING_DIMS) -> list[float]:
    """Compute a deterministic L2-normalized hashed n-gram vector embedding."""
    vec = [0.0] * dims
    tokens = _TOKEN_RE.findall(text.lower())
    if not tokens:
        return vec

    features: list[str] = list(tokens)
    for tok in tokens:
        if len(tok) >= 3:
            for i in range(len(tok) - 2):
                features.append(tok[i : i + 3])

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return max(0.0, min(1.0, dot))


def keyword_overlap_score(query: str, text: str) -> float:
    """Compute token overlap ratio between query terms and target text."""
    q_tokens = set(_TOKEN_RE.findall(query.lower()))
    if not q_tokens:
        return 0.0
    t_tokens = set(_TOKEN_RE.findall(text.lower()))
    if not t_tokens:
        return 0.0
    return len(q_tokens & t_tokens) / len(q_tokens)


class GoalPilotStore:
    """Thread-safe persistent SQLite store for goals, check-ins, schedules, and memories."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS goals (
                    goal_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    goal_title TEXT NOT NULL,
                    category TEXT NOT NULL,
                    target_date TEXT NOT NULL,
                    weekly_hours_available REAL NOT NULL,
                    success_metric TEXT NOT NULL,
                    milestones_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS checkins (
                    checkin_id TEXT PRIMARY KEY,
                    goal_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    checkin_date TEXT NOT NULL,
                    completed_tasks_json TEXT NOT NULL,
                    hours_spent REAL NOT NULL,
                    effort_rating INTEGER NOT NULL,
                    blockers TEXT NOT NULL,
                    reflection_note TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS commitments (
                    commitment_id TEXT PRIMARY KEY,
                    goal_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    week_start_date TEXT NOT NULL,
                    blocks_json TEXT NOT NULL,
                    total_hours REAL NOT NULL,
                    artifact_path TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS memories (
                    memory_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    goal_id TEXT,
                    category TEXT NOT NULL,
                    content TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_goals_user ON goals(user_id, status);
                CREATE INDEX IF NOT EXISTS idx_checkins_goal ON checkins(goal_id, user_id);
                CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id);
                """
            )

    def create_goal(
        self,
        *,
        user_id: str,
        goal_title: str,
        category: str,
        target_date: str,
        weekly_hours_available: float,
        success_metric: str,
        milestones: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Persist a new SMART goal and milestone roadmap (PII-redacted)."""
        now = datetime.now(UTC).isoformat()
        goal_id = f"gp-{uuid.uuid4().hex[:8]}"
        clean_title = str(redact_pii(goal_title))
        clean_metric = str(redact_pii(success_metric))
        clean_milestones = redact_pii(milestones)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO goals (
                    goal_id, user_id, goal_title, category, target_date,
                    weekly_hours_available, success_metric, milestones_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    goal_id,
                    user_id,
                    clean_title,
                    category,
                    target_date,
                    weekly_hours_available,
                    clean_metric,
                    json.dumps(clean_milestones),
                    now,
                    now,
                ),
            )

        return {
            "goal_id": goal_id,
            "user_id": user_id,
            "goal_title": clean_title,
            "category": category,
            "target_date": target_date,
            "weekly_hours_available": weekly_hours_available,
            "success_metric": clean_metric,
            "milestones": clean_milestones,
            "created_at": now,
        }

    def get_goal(self, *, user_id: str, goal_id: str) -> dict[str, Any] | None:
        """Fetch an active goal by ID for a user."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM goals
                WHERE goal_id = ? AND user_id = ? AND status = 'active'
                """,
                (goal_id, user_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "goal_id": row["goal_id"],
            "user_id": row["user_id"],
            "goal_title": row["goal_title"],
            "category": row["category"],
            "target_date": row["target_date"],
            "weekly_hours_available": float(row["weekly_hours_available"]),
            "success_metric": row["success_metric"],
            "milestones": json.loads(row["milestones_json"]),
            "status": row["status"],
            "created_at": row["created_at"],
        }

    def list_goals(self, *, user_id: str) -> list[dict[str, Any]]:
        """List all active goals for a user ordered by recency."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM goals
                WHERE user_id = ? AND status = 'active'
                ORDER BY created_at DESC
                """,
                (user_id,),
            ).fetchall()
        return [
            {
                "goal_id": r["goal_id"],
                "goal_title": r["goal_title"],
                "category": r["category"],
                "target_date": r["target_date"],
                "weekly_hours_available": float(r["weekly_hours_available"]),
                "success_metric": r["success_metric"],
                "milestones": json.loads(r["milestones_json"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def record_checkin(
        self,
        *,
        user_id: str,
        goal_id: str,
        completed_tasks: list[str],
        hours_spent: float,
        effort_rating: int,
        blockers: str = "",
        reflection_note: str = "",
        checkin_date: str | None = None,
    ) -> dict[str, Any] | None:
        """Record a daily check-in for an active goal and return streak stats."""
        goal = self.get_goal(user_id=user_id, goal_id=goal_id)
        if goal is None:
            return None

        now = datetime.now(UTC).isoformat()
        day = checkin_date or date.today().isoformat()
        checkin_id = f"chk-{uuid.uuid4().hex[:8]}"
        clean_tasks = redact_pii(completed_tasks)
        clean_blockers = str(redact_pii(blockers))
        clean_reflection = str(redact_pii(reflection_note))

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO checkins (
                    checkin_id, goal_id, user_id, checkin_date,
                    completed_tasks_json, hours_spent, effort_rating,
                    blockers, reflection_note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    checkin_id,
                    goal_id,
                    user_id,
                    day,
                    json.dumps(clean_tasks),
                    hours_spent,
                    effort_rating,
                    clean_blockers,
                    clean_reflection,
                    now,
                ),
            )
            stats_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(hours_spent), 0.0) AS hrs
                FROM checkins
                WHERE goal_id = ? AND user_id = ?
                """,
                (goal_id, user_id),
            ).fetchone()
            date_rows = conn.execute(
                """
                SELECT DISTINCT checkin_date FROM checkins
                WHERE goal_id = ? AND user_id = ?
                ORDER BY checkin_date DESC
                """,
                (goal_id, user_id),
            ).fetchall()

        streak = _calculate_streak([r["checkin_date"] for r in date_rows])
        return {
            "checkin_id": checkin_id,
            "goal_id": goal_id,
            "goal_title": goal["goal_title"],
            "checkin_date": day,
            "current_streak_days": streak,
            "total_checkins": int(stats_row["cnt"]) if stats_row else 1,
            "total_hours_logged": float(stats_row["hrs"]) if stats_row else hours_spent,
        }

    def save_commitment(
        self,
        *,
        user_id: str,
        goal_id: str,
        week_start_date: str,
        blocks: list[dict[str, Any]],
        total_hours: float,
        artifact_path: str,
    ) -> dict[str, Any]:
        """Persist a confirmed weekly schedule commitment."""
        now = datetime.now(UTC).isoformat()
        commitment_id = f"cmt-{uuid.uuid4().hex[:8]}"
        clean_blocks = redact_pii(blocks)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO commitments (
                    commitment_id, goal_id, user_id, week_start_date,
                    blocks_json, total_hours, artifact_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    commitment_id,
                    goal_id,
                    user_id,
                    week_start_date,
                    json.dumps(clean_blocks),
                    total_hours,
                    artifact_path,
                    now,
                ),
            )
        return {
            "commitment_id": commitment_id,
            "goal_id": goal_id,
            "week_start_date": week_start_date,
            "total_hours": total_hours,
            "artifact_path": artifact_path,
            "created_at": now,
        }

    def delete_goal(self, *, user_id: str, goal_id: str) -> dict[str, Any] | None:
        """Permanently delete a goal and its check-ins, commitments, and goal memories."""
        goal = self.get_goal(user_id=user_id, goal_id=goal_id)
        if goal is None:
            return None

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM checkins WHERE goal_id = ? AND user_id = ?",
                (goal_id, user_id),
            )
            removed_checkins = cur.rowcount
            conn.execute(
                "DELETE FROM commitments WHERE goal_id = ? AND user_id = ?",
                (goal_id, user_id),
            )
            conn.execute(
                "DELETE FROM memories WHERE goal_id = ? AND user_id = ?",
                (goal_id, user_id),
            )
            conn.execute(
                "DELETE FROM goals WHERE goal_id = ? AND user_id = ?",
                (goal_id, user_id),
            )

        return {
            "deleted_goal_id": goal_id,
            "deleted_goal_title": goal["goal_title"],
            "removed_checkins": int(removed_checkins),
        }

    def add_memory(
        self,
        *,
        user_id: str,
        category: str,
        content: str,
        goal_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Persist a PII-redacted memory snippet with vector embedding."""
        clean_content = str(redact_pii(content)).strip()
        if not clean_content:
            return None

        now = datetime.now(UTC).isoformat()
        memory_id = f"mem-{uuid.uuid4().hex[:8]}"
        embedding = compute_text_embedding(clean_content)

        with self._lock, self._connect() as conn:
            # Avoid duplicating identical memory content for the same user
            existing = conn.execute(
                "SELECT memory_id FROM memories WHERE user_id = ? AND content = ?",
                (user_id, clean_content),
            ).fetchone()
            if existing is not None:
                return None

            conn.execute(
                """
                INSERT INTO memories (
                    memory_id, user_id, goal_id, category, content, embedding_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    user_id,
                    goal_id,
                    category,
                    clean_content,
                    json.dumps(embedding),
                    now,
                ),
            )

        return {
            "memory_id": memory_id,
            "user_id": user_id,
            "goal_id": goal_id,
            "category": category,
            "content": clean_content,
            "created_at": now,
        }

    def search_history(
        self,
        *,
        user_id: str,
        query: str = "",
        goal_id: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Hybrid keyword + vector similarity search across goals, check-ins, and memories."""
        clean_query = str(redact_pii(query)).strip()
        q_vec = compute_text_embedding(clean_query) if clean_query else []

        with self._lock, self._connect() as conn:
            goals_sql = "SELECT * FROM goals WHERE user_id = ? AND status = 'active'"
            goal_params: list[Any] = [user_id]
            if goal_id:
                goals_sql += " AND goal_id = ?"
                goal_params.append(goal_id)
            goals_rows = conn.execute(goals_sql, goal_params).fetchall()

            checkins_sql = "SELECT * FROM checkins WHERE user_id = ?"
            chk_params: list[Any] = [user_id]
            if goal_id:
                checkins_sql += " AND goal_id = ?"
                chk_params.append(goal_id)
            checkin_rows = conn.execute(checkins_sql, chk_params).fetchall()

            mem_sql = "SELECT * FROM memories WHERE user_id = ?"
            mem_params: list[Any] = [user_id]
            if goal_id:
                mem_sql += " AND goal_id = ?"
                mem_params.append(goal_id)
            mem_rows = conn.execute(mem_sql, mem_params).fetchall()

            total_active = conn.execute(
                "SELECT COUNT(*) AS cnt FROM goals WHERE user_id = ? AND status = 'active'",
                (user_id,),
            ).fetchone()["cnt"]

        candidates: list[dict[str, Any]] = []

        for row in goals_rows:
            snippet = (
                f"[{row['goal_id']}] {row['goal_title']} ({row['category']}, "
                f"target {row['target_date']}, {row['weekly_hours_available']}h/wk) — "
                f"Success: {row['success_metric']}"
            )
            score = _hybrid_score(clean_query, q_vec, snippet)
            candidates.append(
                {
                    "source": "goal",
                    "goal_id": row["goal_id"],
                    "timestamp": row["created_at"],
                    "score": score,
                    "snippet": snippet,
                }
            )

        for row in checkin_rows:
            tasks = ", ".join(json.loads(row["completed_tasks_json"]))
            snippet = (
                f"Check-in {row['checkin_date']} ({row['hours_spent']}h, effort {row['effort_rating']}/5): "
                f"Done: {tasks}"
            )
            if row["blockers"]:
                snippet += f" | Blockers: {row['blockers']}"
            if row["reflection_note"]:
                snippet += f" | Reflection: {row['reflection_note']}"
            score = _hybrid_score(clean_query, q_vec, snippet)
            candidates.append(
                {
                    "source": "checkin",
                    "goal_id": row["goal_id"],
                    "timestamp": row["created_at"],
                    "score": score,
                    "snippet": snippet,
                }
            )

        for row in mem_rows:
            vec = json.loads(row["embedding_json"])
            snippet = f"[{row['category']}] {row['content']}"
            score = _hybrid_score(clean_query, q_vec, snippet, precomputed_vec=vec)
            candidates.append(
                {
                    "source": "memory",
                    "goal_id": row["goal_id"],
                    "timestamp": row["created_at"],
                    "score": score,
                    "snippet": snippet,
                }
            )

        if clean_query:
            candidates.sort(key=lambda item: (item["score"], item["timestamp"]), reverse=True)
        else:
            candidates.sort(key=lambda item: item["timestamp"], reverse=True)

        return {
            "total_active_goals": int(total_active),
            "matches": candidates[:limit],
        }


def _hybrid_score(
    query: str,
    query_vec: list[float],
    text: str,
    *,
    precomputed_vec: list[float] | None = None,
) -> float:
    if not query:
        return 1.0
    kw = keyword_overlap_score(query, text)
    doc_vec = precomputed_vec if precomputed_vec is not None else compute_text_embedding(text)
    vec = cosine_similarity(query_vec, doc_vec)
    return round(0.55 * kw + 0.45 * vec, 4)


def _calculate_streak(sorted_desc_dates: list[str]) -> int:
    """Count consecutive calendar days backwards from the most recent check-in."""
    if not sorted_desc_dates:
        return 0
    parsed: list[date] = []
    for raw in sorted_desc_dates:
        try:
            parsed.append(date.fromisoformat(raw))
        except ValueError:
            continue
    if not parsed:
        return 0
    streak = 1
    prev = parsed[0]
    for cur in parsed[1:]:
        if (prev - cur).days == 1:
            streak += 1
            prev = cur
        else:
            break
    return streak


_DEFAULT_STORE_LOCK = threading.Lock()
_DEFAULT_STORE: GoalPilotStore | None = None
_DEFAULT_STORE_PATH: Path | None = None


def get_default_store() -> GoalPilotStore:
    """Return process-wide GoalPilotStore aligned with current config."""
    global _DEFAULT_STORE, _DEFAULT_STORE_PATH
    cfg = load_config()
    with _DEFAULT_STORE_LOCK:
        if _DEFAULT_STORE is None or _DEFAULT_STORE_PATH != cfg.data_db_path:
            _DEFAULT_STORE = GoalPilotStore(cfg.data_db_path)
            _DEFAULT_STORE_PATH = cfg.data_db_path
        return _DEFAULT_STORE
