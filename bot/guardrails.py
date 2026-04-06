"""
bot/guardrails.py — Intent classification, allowlist enforcement, safer substitutions.

Standard: agent-os/standards/guardrails.md
"""
from __future__ import annotations

import asyncio
from typing import Any

import litellm

from bot.utils import generate_incident_id, format_incident_log, load_config, log
from bot import memory

# ── Pending Approval Gate ─────────────────────────────────────────────────────
# Maps incident_id → {agent, action, reason, callback (asyncio.Event)}
_pending_approvals: dict[str, dict] = {}


# ── Intent Classification ─────────────────────────────────────────────────────

def classify_intent(action: str) -> str:
    """Classify action into intent level using allowlist first, LLM fallback.

    Returns: 'read-only' | 'low-risk-write' | 'medium-risk' | 'high-risk' | 'critical'
    Standard: agent-os/standards/guardrails.md § Intent Classification
    """
    cfg = load_config()
    permissions: dict[str, list] = cfg.get("intent_permissions", {})

    # Rule-based allowlist (no LLM call)
    for level, actions in permissions.items():
        if action in actions:
            return level

    # Always-blocked actions
    blocked = cfg.get("blocked_actions", [])
    if action in blocked:
        return "critical"

    # LLM fallback for ambiguous actions
    return _llm_classify_intent(action, cfg)


def _llm_classify_intent(action: str, cfg: dict) -> str:
    """Ask the LLM to classify an unknown action. Uses 'fast' model role."""
    levels = ["read-only", "low-risk-write", "medium-risk", "high-risk", "critical"]
    prompt = (
        f"Classify this agent action into exactly one risk level.\n"
        f"Action: {action}\n"
        f"Risk levels (lowest to highest): {', '.join(levels)}\n"
        f"Reply with only the risk level string, nothing else."
    )
    models = cfg.get("models", {})
    routing = cfg.get("routing", {})
    model = models.get(routing.get("simple_task_role", "fast"), "gemini/gemini-2.0-flash")

    try:
        resp = litellm.completion(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=20,
        )
        level = resp.choices[0].message.content.strip().lower()
        if level in levels:
            log.info({"message": f"LLM classified '{action}' → '{level}'"})
            return level
    except Exception as exc:
        log.warning({"message": f"LLM intent classification failed: {exc}"})

    # Conservative fallback
    return "high-risk"


# ── Safer Substitutions ───────────────────────────────────────────────────────

async def check_and_substitute(
    agent: str, action: str
) -> tuple[str, str | None]:
    """Apply safer substitution if available; return (final_action, incident_id | None).

    If the action was substituted, logs to audit_log and returns an incident_id.
    Standard: agent-os/standards/guardrails.md § Safer Substitutions
    """
    cfg = load_config()
    substitutions: dict = cfg.get("safer_substitutions", {})

    if action in substitutions:
        safe_action = substitutions[action]
        reason = f"safer_substitution: {action} → {safe_action}"
        inc_id = generate_incident_id(agent, action, reason)
        log.info({"message": format_incident_log(inc_id, agent, action, reason)})
        await memory.log_audit(inc_id, agent, action, reason, {"safe_action": safe_action})
        return safe_action, inc_id

    return action, None


# ── Approval Gates ────────────────────────────────────────────────────────────

async def enforce_guardrails(
    agent: str,
    action: str,
    post_slack_fn=None,
) -> tuple[bool, str | None]:
    """Check intent level and enforce gates. Return (allowed, incident_id).

    - read-only / low-risk-write / medium-risk → allowed (logged if medium)
    - high-risk → post Slack approval request; block until approved
    - critical → always blocked (returns False)
    Standard: agent-os/standards/guardrails.md § Human Approval Gates
    """
    cfg = load_config()
    blocked = cfg.get("blocked_actions", [])

    # Hard-blocked actions — reject immediately
    if action in blocked:
        reason = "action_in_blocked_list"
        inc_id = generate_incident_id(agent, action, reason)
        log.warning({"message": format_incident_log(inc_id, agent, action, reason)})
        await memory.log_audit(inc_id, agent, action, reason)
        return False, inc_id

    level = classify_intent(action)

    if level in ("read-only", "low-risk-write"):
        return True, None

    if level == "medium-risk":
        log.info({"message": f"medium-risk action allowed: {action} by {agent}"})
        return True, None

    # high-risk or critical
    reason = f"intent_level={level}"
    inc_id = generate_incident_id(agent, action, reason)
    await memory.log_audit(inc_id, agent, action, reason, {"level": level})

    if level == "critical":
        log.warning({
            "message": f"CRITICAL action blocked: {action}",
            "incident_id": inc_id,
        })
        if post_slack_fn:
            await post_slack_fn(
                f":no_entry: *CRITICAL action blocked* `[INCIDENT-{inc_id}]`\n"
                f"Agent: `{agent}` | Action: `{action}`\n"
                f"Override requires `live_mode: true` in config."
            )
        return False, inc_id

    # high-risk — post Slack + wait for approval
    event = asyncio.Event()
    _pending_approvals[inc_id] = {
        "agent": agent,
        "action": action,
        "reason": reason,
        "event": event,
    }

    if post_slack_fn:
        await post_slack_fn(
            f":warning: *Approval required* `[INCIDENT-{inc_id}]`\n"
            f"Agent: `{agent}` | Action: `{action}` | Risk: `{level}`\n"
            f"React :thumbsup: or type `@team approve {inc_id}` to allow."
        )

    log.info({"message": f"Waiting for approval: {inc_id}"})
    try:
        await asyncio.wait_for(event.wait(), timeout=3600)  # 1-hour timeout
        log.info({"message": f"Approval granted: {inc_id}"})
        return True, inc_id
    except asyncio.TimeoutError:
        log.warning({"message": f"Approval timed out: {inc_id}"})
        _pending_approvals.pop(inc_id, None)
        return False, inc_id


def approve_incident(incident_id: str) -> bool:
    """Grant approval for a pending high-risk action. Called by Slack command."""
    pending = _pending_approvals.pop(incident_id, None)
    if pending:
        pending["event"].set()
        log.info({"message": f"Incident {incident_id} approved by human"})
        return True
    log.warning({"message": f"No pending approval for incident {incident_id}"})
    return False


# ── Cost Threshold Checks ─────────────────────────────────────────────────────

def check_cost_limit(
    current_tokens: int, post_slack_fn=None
) -> str:
    """Check token spend against daily limits. Return 'ok' | 'soft' | 'hard'.

    Standard: agent-os/standards/guardrails.md § Cost Thresholds
    """
    cfg = load_config()
    limits = cfg.get("cost_limits", {})
    soft = limits.get("daily_soft", 50000)
    hard = limits.get("daily_hard", 100000)

    if current_tokens >= hard:
        log.warning({"message": f"Daily hard token limit reached: {current_tokens}/{hard}"})
        return "hard"
    if current_tokens >= soft:
        log.warning({"message": f"Daily soft token limit reached: {current_tokens}/{soft}"})
        return "soft"
    return "ok"
