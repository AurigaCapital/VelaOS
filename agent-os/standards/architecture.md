# Architecture

## Core Principle
Bare-naked LLM + Docker + local `.md` skills + lightweight Python orchestration.
No agent framework. Every layer is a plain Python module you can read in one sitting.

## Module Responsibilities

| Module | Owns |
|---|---|
| `bot/orchestrator.py` | Task routing, model selection, specialist spawning, Mission Control HTTP, `@team status` |
| `bot/specialists.py` | Loads skill `.md`, calls LLM, returns structured result; parallel via `asyncio.gather` |
| `bot/autoresearch.py` | Hypothesis → experiment → evaluate → commit/discard loop; git auto-commit |
| `bot/guardrails.py` | Intent classification, allowlist enforcement, safer substitutions, approval gates |
| `bot/memory.py` | DB schema, embed, hybrid search, all writes/reads; single source of truth for Postgres |
| `bot/slack_bot.py` | Slack Socket Mode, APScheduler, command dispatch; no business logic here |
| `bot/utils.py` | Incident IDs, logging, shared helpers; imported by every other module |

## Data Flow
```
Slack / APScheduler
      ↓
slack_bot.py  →  orchestrator.handle_task()
                       ↓
              guardrails.check_and_substitute()
                       ↓
              specialists.run_specialists_parallel()
                       ↓
              memory.save / hybrid_search
                       ↓
              Slack reply + Mission Control heartbeat
```

## LOC Budget
- Target <800 LOC across all `bot/*.py` files combined
- Skills live in `.md` files — adding capability = drop a file, no Python change

## Skills System
- Each skill is a plain Markdown file in `skills/`
- Loaded at runtime by `specialists.py` — changes take effect without restart (volume-mounted)
- `skills/program.md` is the AutoResearch instruction template, not a specialist

## Configuration Hierarchy
1. `guardrails/config.yaml` — all tunable params (models, thresholds, scheduler intervals, guardrails)
2. `.env` — secrets and connection strings only
3. Code — no tunables, only logic

## Docker Layout
- Two containers only: `bot` + `postgres`
- `skills/` and `guardrails/` mounted as volumes → edit without rebuild
- FastEmbed model baked into image at build time (not downloaded at startup)
