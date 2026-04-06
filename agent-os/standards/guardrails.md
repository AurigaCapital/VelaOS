# Guardrails

## Intent Classification
Every action must be classified before execution. Levels (low → high risk):
- `read-only` — auto-allowed
- `low-risk-write` — auto-allowed
- `medium-risk` — allowed, logged
- `high-risk` — blocked until human approval via Slack
- `critical` — blocked by default; requires manual config override

## Classification Order
1. Check action name against `intent_permissions` allowlists in `config.yaml` (fast, no LLM)
2. If not in any list → fall back to LLM classification call (uses `fast` model role)
3. Check against `blocked_actions` list — these are always rejected regardless of level

## Safer Substitutions
Before rejecting a high-risk action, check `safer_substitutions` in `config.yaml`.
If a substitution exists, apply it and log with incident ID — do not reject.

```
live_trade      → paper_trade
real_api_post   → dry_run_log
file_write      → tmp_file_write
```

## Incident IDs
- Generated for every: rejection, substitution, threshold breach, guardrail violation
- Format: `hashlib.sha256(f"{timestamp}:{agent}:{action}:{reason}".encode()).hexdigest()[:8]`
- Log format: `[INCIDENT-{ID}] {timestamp} {agent} {action} {reason}`
- Always stored in `audit_log` table + included in Slack notification

## Cost Thresholds
- Token spend tracked via LiteLLM callbacks, accumulated in memory
- `daily_soft` hit → downgrade model role from `premium` to `default` + Slack notify
- `daily_hard` hit → reject all new tasks except heartbeat + Slack alert
- Thresholds configured in `config.yaml` under `cost_limits`

## Human Approval Gates
- `high` intent → block, post Slack message with incident ID and action description
- Resume when: `@team approve [incident_id]` OR Slack reaction (👍) on the block message
- `critical` intent → blocked always unless `live_mode: true` in config AND explicit approval
- Pending approvals stored in an in-memory dict keyed by incident ID

## Trading Safety Defaults (config.yaml)
- `live_mode: false` — all trades route to paper/testnet
- `use_testnet: true`
- `max_order_size_pct: 0` — no live order sizing until explicitly set
- `blocked_actions: [shell_exec, delete_file]` — always blocked at startup
