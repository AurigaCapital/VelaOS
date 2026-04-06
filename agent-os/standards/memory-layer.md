# Memory Layer

## Stack
- PostgreSQL 16 with `pgvector` extension
- `fastembed` (`BAAI/bge-small-en-v1.5`, 384-dim) — runs in-process, no external server
- BM25 via `rank-bm25` for keyword ranking

## Schema (5 tables)
All tables created by `memory.init_db()` — never manage schema outside this function.

```sql
-- Conversation history with vector search
messages(id SERIAL PRIMARY KEY, agent_id TEXT, role TEXT, content TEXT,
         embedding vector(384), created_at TIMESTAMPTZ DEFAULT NOW())

-- Task lifecycle tracking
tasks(id SERIAL PRIMARY KEY, description TEXT, status TEXT, result TEXT,
      created_at TIMESTAMPTZ DEFAULT NOW(), completed_at TIMESTAMPTZ)

-- Lessons learned, searchable by semantic similarity
lessons(id SERIAL PRIMARY KEY, source TEXT, content TEXT,
        embedding vector(384), created_at TIMESTAMPTZ DEFAULT NOW())

-- Append-only audit log — NO deletes, NO updates
audit_log(id SERIAL PRIMARY KEY, incident_id TEXT, timestamp TIMESTAMPTZ DEFAULT NOW(),
          agent TEXT, action TEXT, reason TEXT, details JSONB)

-- Memory health metrics (written by memory_monitor on each heartbeat)
memory_health(id SERIAL PRIMARY KEY, date DATE, contradiction_rate FLOAT,
              retrieval_miss_rate FLOAT, total_decisions INT,
              flag_triggered BOOL, notes TEXT)
```

## Hybrid Search
- Single function: `hybrid_search(query, limit=5)` in `memory.py`
- Formula: `score = 0.7 * cosine_similarity(embedding) + 0.3 * BM25_rank(content)`
- Searches `lessons` + `messages` tables together
- Used by all specialists and AutoResearch — never query DB directly for context

## Embedding Rules
- Call `embed(text)` from `memory.py` — never instantiate `TextEmbedding` elsewhere
- Model loaded once at module import (singleton) — not per-call
- Model baked into Docker image at build time, not downloaded at runtime

## Write Patterns
- `save_message(agent_id, role, content)` — always store assistant + user exchanges
- `save_lesson(source, content)` — after every AutoResearch cycle
- `log_audit(incident_id, agent, action, reason, details)` — every guardrail event
- Never delete from `audit_log` — it is append-only by design
