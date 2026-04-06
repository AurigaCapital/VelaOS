# VelaOS

**A reusable, lightweight multi-purpose agent framework.**
Bare-naked LLM + Docker + local `.md` skills + lightweight Python orchestration.
No LangChain, no CrewAI, no LangGraph — everything self-contained, model-agnostic, forkable.

```
Slack / Scheduler → Orchestrator → Guardrails → Specialists (parallel)
                                                      ↓
                                               PostgreSQL + pgvector
```

---

## Quick Start

```bash
# 1. Clone
git clone https://github.com/your-org/VelaOS.git
cd VelaOS

# 2. Configure
cp .env.example .env
# Edit .env — add your Slack tokens and API keys

# 3. Launch
docker compose up --build
```

The bot connects to Slack via Socket Mode. No public URL or webhook needed.

---

## Slack Commands

| Command | What it does |
|---|---|
| `@team status` | Fleet overview: token spend, open tasks, model roster, recent lessons |
| `@team run-task "description"` | Route task to specialists, post aggregated reply |
| `@team research "topic"` | Trigger AutoResearch loop: hypothesis → experiment → commit/discard |
| `@team approve [incident_id]` | Grant approval for a blocked high-risk action |
| React 👍 to a blocked-action message | Approve the pending action |

---

## Forking for a New App

1. **Copy the repo** — `git clone` or use as a GitHub template
2. **Edit `skills/program.md`** — replace the AutoResearch template with your domain's loop
3. **Edit `skills/*.md`** — replace or add specialist personas for your use case
4. **Edit `guardrails/config.yaml`** — add domain-specific models, thresholds, and intent permissions
5. **Drop a new `.env`** — add your provider API keys
6. Run `docker compose up --build`

Adding a new specialist capability = one `.md` file in `skills/` + one line in `SPECIALIST_REGISTRY` in `bot/specialists.py`.

---

## Swapping or Adding Models

All model names live in `guardrails/config.yaml`. No Python editing required.

```yaml
models:
  default: "gemini/gemini-2.0-flash"        # Change this to swap the default
  premium: "anthropic/claude-sonnet-4-5"    # Change this for deep reasoning
  fast:    "gemini/gemini-2.0-flash"
  autoresearch: "anthropic/claude-sonnet-4-5"

  # Examples — uncomment to use:
  # default: "openai/gpt-4o-mini"
  # premium: "groq/llama3-70b-8192"
  # default: "ollama/llama3"               # Fully local, no API key
```

All routing (which role is used for simple vs complex tasks) is also in config under `routing:`.

---

## Deployment

### GCP e2-micro (Free Tier)
```bash
# On your VM
git clone https://github.com/your-org/VelaOS.git
cd VelaOS && cp .env.example .env
# Edit .env
docker compose up -d
```
RAM budget: FastEmbed ~90MB + Postgres ~60MB + bot ~150MB = **~300MB total** ✅

### Oracle Cloud Free Tier
Same as above — Oracle's ARM free instances provide 24GB RAM. Comfortable headroom.

### Local Development
```bash
cp .env.example .env
# Edit .env
docker compose up --build
```

---

## Mission Control

[Mission Control](https://github.com/builderz-labs/mission-control) is an optional real-time dashboard.

### Run locally
```bash
git clone https://github.com/builderz-labs/mission-control.git
cd mission-control
pnpm install && pnpm dev
```

### Register VelaOS
1. Open Mission Control in your browser (default: `http://localhost:3000`)
2. Add a new agent with the ID matching `MISSION_CONTROL_AGENT_ID` in your `.env`
3. Set the agent URL to your VelaOS host

VelaOS exposes:
- `GET /status.json` — current fleet status
- `POST /api/agents/{id}/heartbeat` — receives heartbeats every 30 min (configurable)

---

## Guardrail Philosophy

Every action the agent takes is classified into a risk tier before execution:

| Level | Examples | Action |
|---|---|---|
| `read-only` | search_web, query_memory | Auto-allowed |
| `low-risk-write` | log_note, write_lesson | Auto-allowed |
| `medium-risk` | send_message, create_branch | Allowed, logged |
| `high-risk` | execute_live_trade, send_email | Blocked until Slack approval |
| `critical` | shell_exec, delete_file | Always blocked |

**Safer substitutions** apply before rejection: `live_trade → paper_trade`, `file_write → /tmp`.

**Extending `intent_permissions`:** edit `guardrails/config.yaml` — no Python change needed.

All guardrail events generate an 8-char incident ID and are written to the `audit_log` table (append-only, never deleted).

---

## Security Notes

- **No shell access** — `shell_exec` and `delete_file` are in `blocked_actions` by default.
- **No live trading** — `live_mode: false` and `max_order_size_pct: 0` by default.
- **All secrets in `.env`** — never committed; `.gitignore` covers `.env`.
- **Model names in config** — no provider credentials or model strings in Python source.
- **Audit log is append-only** — the DB schema enforces no deletes or updates on `audit_log`.
- **FastEmbed runs in-process** — no external embedding API calls; your data stays local.
- **Docker non-root** — bot runs as user `vela` (UID 1000), not root.

---

## Repo Structure

```
VelaOS/
├── bot/
│   ├── orchestrator.py      # Lead agent, task routing, Mission Control HTTP
│   ├── specialists.py       # Parallel specialist runner, skill loader
│   ├── autoresearch.py      # Hypothesis → experiment → commit loop
│   ├── guardrails.py        # Intent classifier, allowlist, approval gates
│   ├── memory.py            # Postgres + pgvector + FastEmbed + BM25
│   ├── slack_bot.py         # Slack Socket Mode + APScheduler
│   └── utils.py             # Incident IDs, logging, config loader
├── skills/
│   ├── researcher.md
│   ├── coder.md
│   ├── analyst.md
│   ├── reflector.md
│   ├── program.md           # AutoResearch loop template (not a specialist)
│   └── memory_monitor.md   # Memory health observer
├── agent-os/
│   └── standards/           # Agent OS coding standards for this project
│       ├── index.yml
│       ├── tech-stack.md
│       ├── architecture.md
│       ├── code-style.md
│       ├── memory-layer.md
│       ├── guardrails.md
│       └── skills-system.md
├── guardrails/
│   └── config.yaml          # All tunables: models, routing, thresholds, safety
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
├── .env.example
├── .gitignore
├── LICENSE
└── README.md
```

---

## Agent OS Standards

This repo uses [Agent OS](https://buildermethods.com/agent-os) to maintain
coding standards across all AI-powered development work.

Standards live in `agent-os/standards/` and cover:
- **tech-stack.md** — allowed packages, model routing rules, RAM budget
- **architecture.md** — module responsibilities, data flow, LOC budget
- **code-style.md** — async patterns, naming, error handling, logging
- **memory-layer.md** — schema, hybrid search formula, write patterns
- **guardrails.md** — intent levels, safer substitutions, incident IDs
- **skills-system.md** — skill file format, registry, output contract

When prompting an AI coding assistant on this repo, inject relevant standards
by referencing the files in `agent-os/standards/`. This keeps every change
consistent with the established architecture and conventions.

---

## License

MIT — see [LICENSE](LICENSE).
