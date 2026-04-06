"""
bot/autoresearch.py — Karpathy-style hypothesis → experiment → evaluate → commit loop.

Standard: agent-os/standards/architecture.md § AutoResearch
"""
from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

import litellm

from bot.utils import generate_incident_id, load_config, log
from bot import memory

_REPO_ROOT = Path(os.environ.get("REPO_ROOT", Path(__file__).parent.parent))
_SKILLS_DIR = _REPO_ROOT / "skills"
_PROGRAM_MD = _SKILLS_DIR / "program.md"


# ── Git Auto-Commit ───────────────────────────────────────────────────────────

def _auto_commit(files_changed: list[str], experiment_id: str, agent: str = "autoresearch") -> bool:
    """Stage and commit changed files. Returns True on success.

    Standard: agent-os/standards/architecture.md § Version Control
    Commit format: auto: {agent} updated {file} after {experiment_id}
    """
    try:
        import git
        repo = git.Repo(_REPO_ROOT)
        for f in files_changed:
            repo.index.add([f])
        file_list = ", ".join(Path(f).name for f in files_changed)
        msg = f"auto: {agent} updated {file_list} after {experiment_id}"
        repo.index.commit(msg)
        log.info({"message": f"Auto-committed: {msg}"})
        return True
    except Exception as exc:
        log.error({"message": f"Git auto-commit failed: {exc}"})
        return False


# ── LLM Helpers ──────────────────────────────────────────────────────────────

def _call_llm(system_prompt: str, user_prompt: str) -> tuple[str, int]:
    """Call LLM synchronously; return (text, tokens_used)."""
    cfg = load_config()
    models = cfg.get("models", {})
    routing = cfg.get("routing", {})
    role = routing.get("autoresearch_role", "autoresearch")
    model = models.get(role, models.get("default", "gemini/gemini-2.0-flash"))

    response = litellm.completion(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_prompt},
        ],
    )
    text = response.choices[0].message.content
    tokens = response.usage.total_tokens if response.usage else 0
    return text, tokens


# ── AutoResearch Loop ─────────────────────────────────────────────────────────

async def run_loop(topic: str, post_slack_fn=None) -> dict:
    """Run one full AutoResearch cycle for the given topic.

    Loop:
      1. Generate hypothesis
      2. Propose skill/config edit
      3. Apply edit (bounded — only skills/*.md and guardrails/config.yaml)
      4. Evaluate result
      5. Commit or discard + save lesson

    Standard: agent-os/standards/architecture.md § AutoResearch
    """
    experiment_id = str(uuid.uuid4())[:8]
    log.info({"message": f"AutoResearch start: topic='{topic}' experiment={experiment_id}"})

    inc_id = generate_incident_id("autoresearch", "run_loop", topic)
    task_id = await memory.save_task(f"AutoResearch: {topic}")
    await memory.update_task(task_id, "running")
    await memory.log_audit(inc_id, "autoresearch", "run_loop", f"topic={topic}", {"experiment_id": experiment_id})

    # Load program.md as instruction template
    if _PROGRAM_MD.exists():
        program_template = _PROGRAM_MD.read_text(encoding="utf-8")
    else:
        program_template = "You are an iterative research agent. Follow the hypothesis→experiment→evaluate loop."

    # Retrieve relevant past lessons
    past_lessons = await memory.hybrid_search(topic, limit=5)
    lessons_block = "\n".join(f"- {l['content']}" for l in past_lessons) or "None yet."

    # ── Step 1: Hypothesis ────────────────────────────────────────────────────
    hypothesis_prompt = (
        f"Topic: {topic}\n\n"
        f"Past lessons:\n{lessons_block}\n\n"
        f"Generate a concise hypothesis to test. "
        f"Describe what skill file or config section you want to modify and why."
    )
    try:
        hypothesis, h_tokens = await asyncio.to_thread(
            _call_llm, program_template, hypothesis_prompt
        )
        log.info({"message": f"[{experiment_id}] Hypothesis: {hypothesis[:120]}"})
    except Exception as exc:
        log.error({"message": f"Hypothesis generation failed: {exc}"})
        await memory.update_task(task_id, "failed", str(exc))
        return {"status": "failed", "reason": str(exc), "experiment_id": experiment_id}

    # ── Step 2 & 3: Propose + Apply edit ─────────────────────────────────────
    edit_prompt = (
        f"Hypothesis: {hypothesis}\n\n"
        f"Propose a minimal edit to one of these files only:\n"
        f"- skills/researcher.md\n"
        f"- skills/coder.md\n"
        f"- skills/analyst.md\n"
        f"- skills/reflector.md\n"
        f"- skills/program.md\n"
        f"- guardrails/config.yaml\n\n"
        f"Reply in this exact format:\n"
        f"FILE: <relative file path>\n"
        f"EDIT: <full replacement content for that file>"
    )
    try:
        edit_proposal, e_tokens = await asyncio.to_thread(
            _call_llm, program_template, edit_prompt
        )
    except Exception as exc:
        log.error({"message": f"Edit proposal failed: {exc}"})
        await memory.update_task(task_id, "failed", str(exc))
        return {"status": "failed", "reason": str(exc), "experiment_id": experiment_id}

    # Parse proposal
    file_path, new_content, parse_ok = _parse_edit_proposal(edit_proposal)
    original_content: str | None = None

    if parse_ok:
        target = _REPO_ROOT / file_path
        if target.exists() and _is_allowed_edit_target(file_path):
            original_content = target.read_text(encoding="utf-8")
            target.write_text(new_content, encoding="utf-8")
            log.info({"message": f"[{experiment_id}] Applied edit to {file_path}"})
        else:
            parse_ok = False
            log.warning({"message": f"[{experiment_id}] Disallowed edit target: {file_path}"})

    # ── Step 4: Evaluate ──────────────────────────────────────────────────────
    eval_prompt = (
        f"Hypothesis: {hypothesis}\n\n"
        f"Edit applied: {('Yes — ' + file_path) if parse_ok else 'No — could not apply'}\n\n"
        f"Evaluate the quality of this hypothesis and edit. "
        f"Reply: COMMIT or DISCARD, then one paragraph explaining the lesson learned."
    )
    try:
        evaluation, v_tokens = await asyncio.to_thread(
            _call_llm, program_template, eval_prompt
        )
    except Exception as exc:
        evaluation = f"DISCARD — evaluation failed: {exc}"
        v_tokens = 0

    decision = "commit" if evaluation.strip().upper().startswith("COMMIT") else "discard"
    lesson = evaluation.strip()

    # ── Step 5: Commit or revert ──────────────────────────────────────────────
    committed = False
    if decision == "commit" and parse_ok:
        committed = _auto_commit([str(_REPO_ROOT / file_path)], experiment_id)
    elif decision == "discard" and parse_ok and original_content is not None:
        # Revert the file to its original content
        (_REPO_ROOT / file_path).write_text(original_content, encoding="utf-8")
        log.info({"message": f"[{experiment_id}] Reverted {file_path} (discard)"})

    # Save lesson regardless of decision
    lesson_text = f"[AutoResearch {experiment_id}] topic={topic} | decision={decision} | {lesson}"
    await memory.save_lesson("autoresearch", lesson_text)
    await memory.update_task(task_id, "done" if decision == "commit" else "failed", lesson)

    # Mission Control log
    await memory.log_audit(
        inc_id, "autoresearch", "loop_complete", decision,
        {"experiment_id": experiment_id, "topic": topic, "file": file_path if parse_ok else None},
    )

    total_tokens = h_tokens + e_tokens + v_tokens
    result = {
        "status": decision,
        "experiment_id": experiment_id,
        "topic": topic,
        "hypothesis": hypothesis,
        "file_changed": file_path if parse_ok else None,
        "committed": committed,
        "lesson": lesson,
        "tokens_used": total_tokens,
    }

    if post_slack_fn:
        emoji = ":white_check_mark:" if decision == "commit" else ":x:"
        await post_slack_fn(
            f"{emoji} *AutoResearch {experiment_id}* — `{decision.upper()}`\n"
            f"Topic: {topic}\n"
            f"File: `{file_path if parse_ok else 'none'}`\n"
            f"Lesson: {lesson[:200]}"
        )

    log.info({"message": f"AutoResearch complete: {experiment_id} → {decision}"})
    return result


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_edit_proposal(proposal: str) -> tuple[str, str, bool]:
    """Parse FILE:/EDIT: format from LLM proposal. Return (path, content, ok)."""
    try:
        lines = proposal.strip().splitlines()
        file_line = next(l for l in lines if l.startswith("FILE:"))
        edit_idx = proposal.index("EDIT:")
        file_path = file_line.replace("FILE:", "").strip()
        new_content = proposal[edit_idx + 5:].strip()
        return file_path, new_content, bool(file_path and new_content)
    except Exception:
        return "", "", False


def _is_allowed_edit_target(relative_path: str) -> bool:
    """Only allow edits to skills/*.md and guardrails/config.yaml."""
    allowed_prefixes = ("skills/", "guardrails/config.yaml")
    return any(relative_path.startswith(p) for p in allowed_prefixes)
