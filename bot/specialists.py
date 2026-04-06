"""
bot/specialists.py — Loads skills/*.md, runs specialists in parallel via asyncio.gather.

Standard: agent-os/standards/skills-system.md
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import litellm

from bot.utils import load_config, log
from bot import memory

# ── Specialist Registry ───────────────────────────────────────────────────────
# To add a new specialist: drop skills/your-skill.md and add one line here.
SPECIALIST_REGISTRY: dict[str, str] = {
    "researcher":     "researcher.md",
    "coder":          "coder.md",
    "analyst":        "analyst.md",
    "reflector":      "reflector.md",
    "memory_monitor": "memory_monitor.md",
}

_SKILLS_DIR = Path(__file__).parent.parent / "skills"


# ── Skill Loading ─────────────────────────────────────────────────────────────

def load_skill(name: str) -> str:
    """Read skills/{filename} at call time — changes take effect without restart.

    Standard: agent-os/standards/skills-system.md § Loading Rule
    """
    filename = SPECIALIST_REGISTRY.get(name)
    if not filename:
        raise ValueError(f"Unknown specialist '{name}'. Register it in SPECIALIST_REGISTRY.")
    path = _SKILLS_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"Skill file not found: {path}")
    return path.read_text(encoding="utf-8")


# ── Single Specialist ─────────────────────────────────────────────────────────

async def run_specialist(
    name: str,
    task: str,
    context: str = "",
    model_role: str = "default",
) -> dict[str, Any]:
    """Run one specialist and return structured result dict.

    Standard: agent-os/standards/skills-system.md § Output Contract
    Returns: {specialist, result, tokens_used, model}
    """
    cfg = load_config()
    models = cfg.get("models", {})
    routing = cfg.get("routing", {})
    role = routing.get("default_role", "default") if model_role == "default" else model_role
    model = models.get(role, "gemini/gemini-2.0-flash")

    skill_prompt = load_skill(name)

    # Retrieve relevant memory context
    if context:
        memory_hits = await memory.hybrid_search(f"{task} {context}", limit=3)
    else:
        memory_hits = await memory.hybrid_search(task, limit=3)

    memory_block = "\n".join(
        f"[Memory {i+1}] {h['content']}" for i, h in enumerate(memory_hits)
    )

    user_message = f"{task}"
    if context:
        user_message += f"\n\nContext: {context}"
    if memory_block:
        user_message += f"\n\nRelevant memory:\n{memory_block}"

    log.info({
        "message": f"Running specialist '{name}'",
        "model": model,
        "task_preview": task[:80],
    })

    try:
        response = await asyncio.to_thread(
            litellm.completion,
            model=model,
            messages=[
                {"role": "system", "content": skill_prompt},
                {"role": "user",   "content": user_message},
            ],
        )
        result_text = response.choices[0].message.content
        tokens = response.usage.total_tokens if response.usage else 0

        # Store assistant message in memory
        await memory.save_message(name, "assistant", result_text)

        return {
            "specialist": name,
            "result": result_text,
            "tokens_used": tokens,
            "model": model,
        }

    except Exception as exc:
        log.error({"message": f"Specialist '{name}' failed: {exc}"})
        return {
            "specialist": name,
            "result": f"[ERROR] Specialist {name} failed: {exc}",
            "tokens_used": 0,
            "model": model,
        }


# ── Parallel Execution ────────────────────────────────────────────────────────

async def run_specialists_parallel(
    tasks: list[dict],
) -> list[dict[str, Any]]:
    """Run multiple specialists concurrently; return list of result dicts.

    Each task dict must have: {name, task, context (opt), model_role (opt)}
    Standard: agent-os/standards/skills-system.md
    """
    coroutines = [
        run_specialist(
            name=t["name"],
            task=t["task"],
            context=t.get("context", ""),
            model_role=t.get("model_role", "default"),
        )
        for t in tasks
    ]
    return list(await asyncio.gather(*coroutines, return_exceptions=False))
