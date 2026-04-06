"""
bot/orchestrator.py — Lead agent: task routing, specialist spawning, Mission Control HTTP.

Standard: agent-os/standards/architecture.md
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone

import aiohttp
from aiohttp import web

import litellm

from bot.utils import generate_incident_id, format_incident_log, load_config, get_utc_now, log
from bot import memory, guardrails
from bot.specialists import run_specialists_parallel

# ── State ─────────────────────────────────────────────────────────────────────

_token_spend_today: int = 0
_post_slack_fn = None  # Set by slack_bot at startup

# ── Model Selection ───────────────────────────────────────────────────────────

def select_model(role: str) -> str:
    """Return LiteLLM model string for the given role from config.yaml.

    Standard: agent-os/standards/tech-stack.md § LLM Routing
    Roles: default | premium | fast | autoresearch
    """
    cfg = load_config()
    models: dict = cfg.get("models", {})
    routing: dict = cfg.get("routing", {})
    resolved_role = routing.get(f"{role}_role", role)
    model = models.get(resolved_role, models.get("default", "gemini/gemini-2.0-flash"))
    log.debug({"message": f"Model selected: role={role} → {model}"})
    return model


def _track_tokens(tokens: int) -> None:
    global _token_spend_today
    _token_spend_today += tokens


# ── Task Handling ─────────────────────────────────────────────────────────────

async def handle_task(description: str, source: str = "slack") -> str:
    """Main entry point for all incoming tasks.

    1. Classify complexity → choose model role
    2. Decompose into specialist sub-tasks via LLM
    3. Enforce guardrails on each proposed action
    4. Run specialists in parallel
    5. Aggregate + return reply text
    """
    cfg = load_config()

    # ── Cost check ────────────────────────────────────────────────────────────
    cost_status = guardrails.check_cost_limit(_token_spend_today, _post_slack_fn)
    if cost_status == "hard":
        return ":stop_sign: Daily token hard limit reached. No new tasks accepted until reset."

    model_role = "fast" if cost_status == "soft" else "default"

    # ── Guardrails pre-check for the task itself ──────────────────────────────
    allowed, inc_id = await guardrails.enforce_guardrails(
        "orchestrator", "run_task", post_slack_fn=_post_slack_fn
    )
    if not allowed:
        return f":no_entry: Task blocked. Incident `{inc_id}`."

    task_id = await memory.save_task(description)
    await memory.update_task(task_id, "running")

    # ── Complexity classification → choose model role ─────────────────────────
    complexity_model = select_model("simple_task")
    try:
        complexity_resp = await asyncio.to_thread(
            litellm.completion,
            model=complexity_model,
            messages=[{
                "role": "user",
                "content": (
                    f"Rate the complexity of this task as 'simple' or 'complex'. "
                    f"Reply with one word only.\nTask: {description}"
                ),
            }],
            max_tokens=5,
        )
        complexity = complexity_resp.choices[0].message.content.strip().lower()
        _track_tokens(complexity_resp.usage.total_tokens if complexity_resp.usage else 0)
    except Exception:
        complexity = "simple"

    if "complex" in complexity:
        model_role = "complex_task"

    # ── Decompose into specialist sub-tasks ───────────────────────────────────
    decompose_model = select_model(model_role)
    try:
        decompose_resp = await asyncio.to_thread(
            litellm.completion,
            model=decompose_model,
            messages=[{
                "role": "system",
                "content": (
                    "You are a lead agent. Break the user's task into sub-tasks for specialists. "
                    "Available specialists: researcher, coder, analyst, reflector.\n"
                    "Reply with a JSON array of objects: "
                    '[{"name":"specialist_name","task":"what to do","context":"optional context"}]'
                ),
            }, {
                "role": "user",
                "content": description,
            }],
        )
        raw_json = decompose_resp.choices[0].message.content
        _track_tokens(decompose_resp.usage.total_tokens if decompose_resp.usage else 0)

        # Strip markdown code fences if present
        raw_json = raw_json.strip().strip("```json").strip("```").strip()
        sub_tasks: list[dict] = json.loads(raw_json)
    except Exception as exc:
        log.warning({"message": f"Decomposition failed, using single analyst: {exc}"})
        sub_tasks = [{"name": "analyst", "task": description}]

    # Attach model_role to each sub-task
    for st in sub_tasks:
        st.setdefault("model_role", model_role)

    # ── Run specialists in parallel ───────────────────────────────────────────
    results = await run_specialists_parallel(sub_tasks)

    # Track token spend
    total_specialist_tokens = sum(r.get("tokens_used", 0) for r in results)
    _track_tokens(total_specialist_tokens)

    # ── Aggregate ─────────────────────────────────────────────────────────────
    aggregate_model = select_model(model_role)
    results_text = "\n\n".join(
        f"**{r['specialist'].upper()}:**\n{r['result']}" for r in results
    )
    try:
        agg_resp = await asyncio.to_thread(
            litellm.completion,
            model=aggregate_model,
            messages=[{
                "role": "system",
                "content": "You are a lead agent. Synthesise the specialist outputs into one concise reply for Slack.",
            }, {
                "role": "user",
                "content": f"Original task: {description}\n\nSpecialist results:\n{results_text}",
            }],
        )
        reply = agg_resp.choices[0].message.content
        _track_tokens(agg_resp.usage.total_tokens if agg_resp.usage else 0)
    except Exception as exc:
        reply = results_text  # Fallback to raw results

    await memory.save_message("orchestrator", "assistant", reply)
    await memory.update_task(task_id, "done", reply[:500])

    return reply


# ── Status ────────────────────────────────────────────────────────────────────

async def get_status() -> str:
    """Return a formatted Slack status message for @team status."""
    open_tasks = await memory.get_open_tasks()
    recent_lessons = await memory.get_recent_lessons(limit=3)
    cfg = load_config()
    models: dict = cfg.get("models", {})
    limits = cfg.get("cost_limits", {})
    soft = limits.get("daily_soft", 50000)
    hard = limits.get("daily_hard", 100000)

    tasks_text = "\n".join(
        f"  • [{t['status']}] {t['description'][:60]}" for t in open_tasks
    ) or "  No open tasks."

    lessons_text = "\n".join(
        f"  • {l['content'][:80]}" for l in recent_lessons
    ) or "  No lessons yet."

    model_text = "\n".join(f"  • `{role}` → `{name}`" for role, name in models.items())

    return (
        f":satellite: *VelaOS Fleet Status* — {get_utc_now().strftime('%Y-%m-%d %H:%M UTC')}\n"
        f"\n*Token spend today:* {_token_spend_today:,} / {hard:,} "
        f"({'⚠️ soft limit' if _token_spend_today >= soft else 'OK'})\n"
        f"\n*Open tasks:*\n{tasks_text}\n"
        f"\n*Recent lessons:*\n{lessons_text}\n"
        f"\n*Active model roster:*\n{model_text}"
    )


async def get_status_json() -> dict:
    """Return machine-readable status for Mission Control GET /status.json."""
    open_tasks = await memory.get_open_tasks()
    cfg = load_config()
    return {
        "agent_id": os.environ.get("MISSION_CONTROL_AGENT_ID", "velaos-main"),
        "timestamp": get_utc_now().isoformat(),
        "token_spend_today": _token_spend_today,
        "cost_limits": cfg.get("cost_limits", {}),
        "models": cfg.get("models", {}),
        "open_tasks": len(open_tasks),
        "status": "running",
    }


# ── Mission Control HTTP Server ───────────────────────────────────────────────

async def _handle_status_json(request: web.Request) -> web.Response:
    data = await get_status_json()
    return web.json_response(data)


async def _handle_heartbeat(request: web.Request) -> web.Response:
    agent_id = request.match_info.get("id", "unknown")
    payload = await request.json() if request.can_read_body else {}
    log.debug({"message": f"Mission Control heartbeat received: agent={agent_id}"})
    return web.json_response({"ok": True, "agent_id": agent_id})


async def post_heartbeat_to_mission_control() -> None:
    """POST heartbeat to Mission Control if configured."""
    mc_url = os.environ.get("MISSION_CONTROL_URL")
    agent_id = os.environ.get("MISSION_CONTROL_AGENT_ID", "velaos-main")
    if not mc_url:
        return
    try:
        status = await get_status_json()
        async with aiohttp.ClientSession() as session:
            await session.post(
                f"{mc_url}/api/agents/{agent_id}/heartbeat",
                json=status,
                timeout=aiohttp.ClientTimeout(total=10),
            )
        log.debug({"message": "Mission Control heartbeat sent"})
    except Exception as exc:
        log.warning({"message": f"Mission Control heartbeat failed: {exc}"})


async def start_http_server(host: str = "0.0.0.0", port: int = 8080) -> None:
    """Start lightweight aiohttp HTTP server for Mission Control integration."""
    app = web.Application()
    app.router.add_get("/status.json", _handle_status_json)
    app.router.add_post("/api/agents/{id}/heartbeat", _handle_heartbeat)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    log.info({"message": f"Mission Control HTTP server listening on {host}:{port}"})


# ── Initialise ────────────────────────────────────────────────────────────────

def set_post_slack_fn(fn) -> None:
    """Inject the Slack post function so orchestrator can send alerts."""
    global _post_slack_fn
    _post_slack_fn = fn
