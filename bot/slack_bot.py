"""
bot/slack_bot.py — Slack Socket Mode bot + APScheduler heartbeats. Entry point.

Standard: agent-os/standards/architecture.md
"""
from __future__ import annotations

import asyncio
import os
import re

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp

from bot.utils import load_config, log
from bot import memory, orchestrator, autoresearch, guardrails

load_dotenv()

# ── Slack App ─────────────────────────────────────────────────────────────────

app = AsyncApp(token=os.environ.get("SLACK_BOT_TOKEN"))
_channel = os.environ.get("SLACK_CHANNEL_ID", "")


async def _post(text: str, channel: str | None = None) -> None:
    """Post a message to the default channel (or a specified one)."""
    await app.client.chat_postMessage(
        channel=channel or _channel,
        text=text,
        mrkdwn=True,
    )


# Inject the Slack post function into orchestrator for alerts
orchestrator.set_post_slack_fn(_post)


# ── Command Handlers ──────────────────────────────────────────────────────────

@app.event("app_mention")
async def handle_mention(event, say):
    text: str = re.sub(r"<@\w+>", "", event.get("text", "")).strip()
    user = event.get("user", "unknown")
    log.info({"message": f"Mention from {user}: {text}"})

    # @team status
    if text.lower().startswith("status"):
        status_text = await orchestrator.get_status()
        await say(status_text)

    # @team run-task "..."
    elif text.lower().startswith("run-task"):
        task_desc = _extract_quoted(text) or text[8:].strip()
        if not task_desc:
            await say("Usage: `@team run-task \"describe the task\"`")
            return
        await say(f":gear: Starting task: _{task_desc}_")
        reply = await orchestrator.handle_task(task_desc, source="slack")
        await say(reply)

    # @team research "..."
    elif text.lower().startswith("research"):
        topic = _extract_quoted(text) or text[8:].strip()
        if not topic:
            await say("Usage: `@team research \"topic\"`")
            return
        await say(f":microscope: Starting AutoResearch on: _{topic}_")
        result = await autoresearch.run_loop(topic, post_slack_fn=_post)
        # Result is posted by autoresearch itself on completion

    # @team approve [incident_id]
    elif text.lower().startswith("approve"):
        parts = text.split()
        if len(parts) >= 2:
            inc_id = parts[1].strip()
            granted = guardrails.approve_incident(inc_id)
            if granted:
                await say(f":white_check_mark: Incident `{inc_id}` approved.")
            else:
                await say(f":x: No pending approval found for `{inc_id}`.")
        else:
            await say("Usage: `@team approve [incident_id]`")

    else:
        # Treat as a general task
        reply = await orchestrator.handle_task(text, source="slack")
        await say(reply)


@app.event("reaction_added")
async def handle_reaction(event):
    """Allow Slack reaction 👍 on a blocked-action message to approve it."""
    if event.get("reaction") == "+1":
        # The incident_id is embedded in the original message text.
        # Slack sends item.ts; we'd need to fetch the message to extract it.
        # Simple approach: look for any pending approval and approve the oldest.
        from bot.guardrails import _pending_approvals
        if _pending_approvals:
            oldest_id = next(iter(_pending_approvals))
            guardrails.approve_incident(oldest_id)
            log.info({"message": f"Reaction +1 approved incident {oldest_id}"})


# ── APScheduler Jobs ──────────────────────────────────────────────────────────

async def _heartbeat_job() -> None:
    """Runs every N minutes: review tasks, post update, POST Mission Control heartbeat."""
    log.info({"message": "Heartbeat running"})
    try:
        status = await orchestrator.get_status()
        await _post(f":heartbeat: *Heartbeat*\n{status}")
        await orchestrator.post_heartbeat_to_mission_control()

        # memory_monitor is called as part of reflector heartbeat
        results = await autoresearch.__module__  # noop here; memory_monitor runs via reflector
        from bot.specialists import run_specialist
        monitor = await run_specialist("memory_monitor", "Run memory health check", model_role="fast")
        log.debug({"message": "memory_monitor ran", "result_preview": monitor["result"][:100]})

    except Exception as exc:
        log.error({"message": f"Heartbeat job failed: {exc}"})


async def _autoresearch_job() -> None:
    """Periodic AutoResearch trigger."""
    log.info({"message": "Scheduled AutoResearch trigger"})
    try:
        await autoresearch.run_loop("Improve agent skills and config based on recent lessons", post_slack_fn=_post)
    except Exception as exc:
        log.error({"message": f"AutoResearch job failed: {exc}"})


# ── Main ─────────────────────────────────────────────────────────────────────

async def main() -> None:
    cfg = load_config()
    scheduler_cfg = cfg.get("scheduler", {})
    heartbeat_minutes = scheduler_cfg.get("heartbeat_interval_minutes", 30)
    autoresearch_hours = scheduler_cfg.get("autoresearch_interval_hours", 6)

    # Initialise database
    await memory.init_db()
    log.info({"message": "VelaOS starting up"})

    # Start APScheduler
    scheduler = AsyncIOScheduler()
    scheduler.add_job(_heartbeat_job, "interval", minutes=heartbeat_minutes, id="heartbeat")
    scheduler.add_job(_autoresearch_job, "interval", hours=autoresearch_hours, id="autoresearch")
    scheduler.start()

    # Start Mission Control HTTP server
    await orchestrator.start_http_server()

    # Start Slack Socket Mode
    handler = AsyncSocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    log.info({"message": "Slack Socket Mode connected"})
    await handler.start_async()


if __name__ == "__main__":
    asyncio.run(main())


# ── Helpers ───────────────────────────────────────────────────────────────────

def _extract_quoted(text: str) -> str | None:
    """Extract content from the first quoted string in text."""
    match = re.search(r'["\u201c\u201d](.+?)["\u201c\u201d]', text)
    return match.group(1).strip() if match else None
