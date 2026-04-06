# Code Style

## General
- All functions are `async def` unless the function has zero I/O and is a pure utility
- Type hints on all function signatures (args + return type)
- Max line length: 100 characters
- Docstrings: one-line for simple helpers, full description for public-facing functions

## Naming
- `snake_case` for everything (modules, functions, variables)
- Constants: `UPPER_SNAKE_CASE` at module top
- Config keys from YAML accessed as `config["section"]["key"]` — no attribute-style access

## Error Handling
- Every external call (LLM, DB, Slack, git) wrapped in `try/except` with structured log
- Never swallow exceptions silently — log with `utils.log` at minimum
- DB errors: log + raise; LLM errors: log + return error string to caller

## Logging
- Use the shared logger from `utils.py` for all log output
- Format: structured JSON with `timestamp`, `level`, `module`, `message`, plus optional `incident_id`
- Log levels: `DEBUG` for memory ops, `INFO` for actions, `WARNING` for threshold hits, `ERROR` for failures

## Imports
- Standard library first, then third-party, then local (`bot.*`)
- No star imports (`from x import *`)
- Lazy-import heavy libs (e.g. FastEmbed) inside the function that first needs them if startup time matters

## Config Access Pattern
```python
# Always load config once at module top
import yaml, os
_config = yaml.safe_load(open(os.path.join(os.path.dirname(__file__), "../guardrails/config.yaml")))

# Access by path
model = _config["models"][role]
limit = _config["cost_limits"]["daily_soft"]
```

## Async Patterns
- Use `asyncio.gather(*tasks)` for true parallel specialist execution
- Never `time.sleep()` in async code — use `await asyncio.sleep()`
- DB connections: use a module-level `asyncpg` pool, not per-request connect

## LOC Discipline
- If a function exceeds 40 lines, consider splitting
- No commented-out code blocks in committed files
- Prefer explicit over clever — this codebase must be readable by a new dev in 30 min
