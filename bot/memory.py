"""
bot/memory.py — PostgreSQL + pgvector + FastEmbed + BM25 hybrid search.

Standard: agent-os/standards/memory-layer.md
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from typing import Any

import asyncpg
from rank_bm25 import BM25Okapi

from bot.utils import log

# ── Singleton resources ───────────────────────────────────────────────────────

_pool: asyncpg.Pool | None = None
_embedder = None  # fastembed.TextEmbedding singleton


def _get_embedder():
    """Lazy-load FastEmbed model (baked into Docker image at build time)."""
    global _embedder
    if _embedder is None:
        from fastembed import TextEmbedding
        log.info({"message": "Loading FastEmbed model BAAI/bge-small-en-v1.5"})
        _embedder = TextEmbedding("BAAI/bge-small-en-v1.5")
    return _embedder


async def _get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        dsn = os.environ["DATABASE_URL"]
        _pool = await asyncpg.create_pool(dsn, min_size=2, max_size=10)
        log.info({"message": "Postgres connection pool created"})
    return _pool


# ── Embed ─────────────────────────────────────────────────────────────────────

def embed(text: str) -> list[float]:
    """Embed a single string using BAAI/bge-small-en-v1.5 (384-dim)."""
    embedder = _get_embedder()
    vectors = list(embedder.embed([text]))
    return vectors[0].tolist()


# ── Schema Init ───────────────────────────────────────────────────────────────

CREATE_TABLES_SQL = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS messages (
    id          SERIAL PRIMARY KEY,
    agent_id    TEXT        NOT NULL,
    role        TEXT        NOT NULL,       -- 'user' | 'assistant' | 'system'
    content     TEXT        NOT NULL,
    embedding   vector(384),
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS tasks (
    id           SERIAL PRIMARY KEY,
    description  TEXT        NOT NULL,
    status       TEXT        NOT NULL DEFAULT 'open',  -- open | running | done | failed
    result       TEXT,
    created_at   TIMESTAMPTZ DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS lessons (
    id          SERIAL PRIMARY KEY,
    source      TEXT        NOT NULL,    -- 'autoresearch' | 'reflector' | 'manual'
    content     TEXT        NOT NULL,
    embedding   vector(384),
    created_at  TIMESTAMPTZ DEFAULT NOW()
);

-- Append-only compliance log; no deletes, no updates
CREATE TABLE IF NOT EXISTS audit_log (
    id           SERIAL PRIMARY KEY,
    incident_id  TEXT        NOT NULL,
    timestamp    TIMESTAMPTZ DEFAULT NOW(),
    agent        TEXT        NOT NULL,
    action       TEXT        NOT NULL,
    reason       TEXT        NOT NULL,
    details      JSONB
);

CREATE TABLE IF NOT EXISTS memory_health (
    id                    SERIAL PRIMARY KEY,
    date                  DATE        NOT NULL,
    contradiction_rate    FLOAT       NOT NULL,
    retrieval_miss_rate   FLOAT       NOT NULL,
    total_decisions       INT         NOT NULL,
    flag_triggered        BOOL        NOT NULL DEFAULT FALSE,
    notes                 TEXT
);

-- Vector similarity indexes for fast cosine search
CREATE INDEX IF NOT EXISTS idx_messages_embedding
    ON messages USING ivfflat (embedding vector_cosine_ops) WITH (lists = 50);

CREATE INDEX IF NOT EXISTS idx_lessons_embedding
    ON lessons USING ivfflat (embedding vector_cosine_ops) WITH (lists = 50);
"""


async def init_db() -> None:
    """Create all tables and extensions if they don't exist."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(CREATE_TABLES_SQL)
    log.info({"message": "Database schema initialised"})


# ── Hybrid Search ─────────────────────────────────────────────────────────────

async def hybrid_search(query: str, limit: int = 5) -> list[dict]:
    """Search lessons + messages using 0.7 * cosine_sim + 0.3 * BM25.

    Standard: agent-os/standards/memory-layer.md § Hybrid Search
    Returns list of dicts with keys: source, content, score.
    """
    query_vec = embed(query)
    pool = await _get_pool()

    async with pool.acquire() as conn:
        # Vector similarity from lessons
        lesson_rows = await conn.fetch(
            """
            SELECT 'lesson' AS source, content,
                   1 - (embedding <=> $1::vector) AS cosine_score
            FROM lessons
            ORDER BY embedding <=> $1::vector
            LIMIT $2
            """,
            query_vec, limit * 2,
        )
        # Vector similarity from messages
        message_rows = await conn.fetch(
            """
            SELECT 'message' AS source, content,
                   1 - (embedding <=> $1::vector) AS cosine_score
            FROM messages
            ORDER BY embedding <=> $1::vector
            LIMIT $2
            """,
            query_vec, limit * 2,
        )

    all_rows = list(lesson_rows) + list(message_rows)
    if not all_rows:
        return []

    # BM25 over the combined corpus
    corpus = [row["content"].split() for row in all_rows]
    bm25 = BM25Okapi(corpus)
    bm25_scores = bm25.get_scores(query.split())

    max_bm25 = max(bm25_scores) if max(bm25_scores) > 0 else 1.0

    results = []
    for i, row in enumerate(all_rows):
        score = 0.7 * row["cosine_score"] + 0.3 * (bm25_scores[i] / max_bm25)
        results.append({
            "source": row["source"],
            "content": row["content"],
            "score": round(score, 4),
        })

    results.sort(key=lambda x: x["score"], reverse=True)
    return results[:limit]


# ── Write Helpers ─────────────────────────────────────────────────────────────

async def save_message(agent_id: str, role: str, content: str) -> None:
    """Store a conversation message with its embedding."""
    vec = embed(content)
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO messages (agent_id, role, content, embedding) VALUES ($1,$2,$3,$4::vector)",
            agent_id, role, content, vec,
        )


async def save_task(description: str) -> int:
    """Create a new task record; return its id."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO tasks (description) VALUES ($1) RETURNING id", description
        )
    return row["id"]


async def update_task(
    task_id: int, status: str, result: str | None = None
) -> None:
    """Update task status and optionally set result + completed_at."""
    pool = await _get_pool()
    completed_at = datetime.now(timezone.utc) if status in ("done", "failed") else None
    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE tasks SET status=$2, result=$3, completed_at=$4 WHERE id=$1""",
            task_id, status, result, completed_at,
        )


async def save_lesson(source: str, content: str) -> None:
    """Store a lesson from AutoResearch or the reflector."""
    vec = embed(content)
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO lessons (source, content, embedding) VALUES ($1,$2,$3::vector)",
            source, content, vec,
        )


async def log_audit(
    incident_id: str,
    agent: str,
    action: str,
    reason: str,
    details: dict | None = None,
) -> None:
    """Append an immutable audit record. Never modify or delete audit_log rows."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO audit_log (incident_id, agent, action, reason, details)
               VALUES ($1,$2,$3,$4,$5)""",
            incident_id, agent, action, reason,
            json.dumps(details) if details else None,
        )


async def save_memory_health(
    date_: date,
    contradiction_rate: float,
    retrieval_miss_rate: float,
    total_decisions: int,
    flag_triggered: bool,
    notes: str = "",
) -> None:
    """Write memory health metrics row (one per heartbeat cycle)."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO memory_health
               (date, contradiction_rate, retrieval_miss_rate, total_decisions, flag_triggered, notes)
               VALUES ($1,$2,$3,$4,$5,$6)""",
            date_, contradiction_rate, retrieval_miss_rate,
            total_decisions, flag_triggered, notes,
        )


# ── Status Queries ────────────────────────────────────────────────────────────

async def get_open_tasks() -> list[dict]:
    """Return all tasks with status 'open' or 'running'."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, description, status, created_at FROM tasks WHERE status IN ('open','running') ORDER BY created_at DESC"
        )
    return [dict(r) for r in rows]


async def get_recent_lessons(limit: int = 5) -> list[dict]:
    """Return the most recent lessons."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT source, content, created_at FROM lessons ORDER BY created_at DESC LIMIT $1", limit
        )
    return [dict(r) for r in rows]


async def get_lessons_last_n_days(days: int = 7) -> list[dict]:
    """Return lessons from the last N days (used by memory_monitor)."""
    pool = await _get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT id, source, content, embedding, created_at FROM lessons
               WHERE created_at > NOW() - INTERVAL '1 day' * $1
               ORDER BY created_at DESC""",
            days,
        )
    return [dict(r) for r in rows]
