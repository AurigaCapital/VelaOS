# Skills System

## What a Skill Is
A skill is a plain Markdown file in `skills/`. It defines a specialist's persona,
instructions, and output format. Adding a skill requires no Python changes.

## File Format
```markdown
# [Role Name]

## Persona
[One paragraph: who this specialist is, their expertise and mindset]

## Instructions
[Numbered steps or bullet list: what the specialist does when called]

## Output Format
[Exactly what the specialist should return — structure, tone, length]

## Memory
[When and what to retrieve via hybrid_search; when to save lessons]
```

## Loading Rule
`specialists.py` loads the skill file at call time (not at startup).
Because `skills/` is volume-mounted in Docker, edits take effect immediately —
no container restart needed.

## Registering a New Skill
1. Drop `skills/your-skill.md` following the format above
2. Add one line to the `SPECIALIST_REGISTRY` dict in `specialists.py`:
   ```python
   "your-skill": "your-skill.md",
   ```
That's all. The orchestrator can now route tasks to this specialist.

## Reserved Files
- `skills/program.md` — AutoResearch instruction template, not a specialist
  Used as the system prompt for the AutoResearch loop only
- `skills/memory_monitor.md` — called by the reflector during heartbeat;
  passive observer, no task routing

## Output Contract
Every specialist must return a dict:
```python
{"specialist": "name", "result": "...", "tokens_used": int, "model": "..."}
```
The orchestrator aggregates these dicts before posting to Slack.
