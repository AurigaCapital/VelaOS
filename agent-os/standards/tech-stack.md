# Tech Stack

## Language & Runtime
- Python 3.12 (slim Docker base)
- All async code uses `asyncio` — no threading unless forced by a library
- Use `asyncpg` for all Postgres access (never psycopg2 in async paths)

## LLM Routing
- **LiteLLM only** for all model calls — never call provider SDKs (openai, anthropic, google-generativeai) directly
- Model names come from `guardrails/config.yaml` under `models:` — never hardcode a model string in Python
- `select_model(role)` in `orchestrator.py` is the single source of truth for model selection
- Supported roles: `default`, `premium`, `fast`, `autoresearch` — add new roles in config only

## Package Rules
- **Forbidden:** LangChain, LangGraph, CrewAI, LlamaIndex, or any agent framework
- Embeddings: `fastembed` with `BAAI/bge-small-en-v1.5` (384-dim) — runs in-process, no network call
- Scheduling: `apscheduler` (AsyncIOScheduler)
- Slack: `slack-bolt` in Socket Mode
- HTTP server: `aiohttp` (for Mission Control endpoints only)
- Config: `pyyaml` + `python-dotenv`
- BM25: `rank-bm25`
- Git automation: `gitpython`

## Environment Variables
- `.env` holds API keys and connection strings only
- Never put model names, thresholds, or business logic in `.env`
- All tunable parameters live in `guardrails/config.yaml`

## RAM Budget (e2-micro target)
- FastEmbed model: ~90MB
- PostgreSQL idle: ~60MB
- Bot process: ~150MB
- Total target: <400MB — keep dependencies minimal
