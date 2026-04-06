"""
bot/utils.py — Shared helpers for VelaOS.

Standard: agent-os/standards/code-style.md
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# ── Logging ───────────────────────────────────────────────────────────────────

class _JsonFormatter(logging.Formatter):
    """Emit structured JSON log lines."""

    def format(self, record: logging.LogRecord) -> str:
        log: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "module": record.module,
            "message": record.getMessage(),
        }
        if hasattr(record, "incident_id"):
            log["incident_id"] = record.incident_id
        if record.exc_info:
            log["exception"] = self.formatException(record.exc_info)
        return json.dumps(log)


def _build_logger() -> logging.Logger:
    logger = logging.getLogger("velaos")
    if logger.handlers:
        return logger
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG if os.getenv("DEBUG") else logging.INFO)
    return logger


log = _build_logger()


# ── Incident IDs ──────────────────────────────────────────────────────────────

def generate_incident_id(agent: str, action: str, reason: str) -> str:
    """Return an 8-char hex incident ID deterministic on the inputs + timestamp.

    Standard: agent-os/standards/guardrails.md § Incident IDs
    """
    timestamp = get_utc_now().isoformat()
    raw = f"{timestamp}:{agent}:{action}:{reason}".encode()
    return hashlib.sha256(raw).hexdigest()[:8]


def format_incident_log(
    incident_id: str,
    agent: str,
    action: str,
    reason: str,
    details: str = "",
) -> str:
    """Return the standard [INCIDENT-{id}] log line."""
    ts = get_utc_now().isoformat()
    line = f"[INCIDENT-{incident_id}] {ts} agent={agent} action={action} reason={reason}"
    if details:
        line += f" details={details}"
    return line


# ── Time ──────────────────────────────────────────────────────────────────────

def get_utc_now() -> datetime:
    """Return current UTC datetime (timezone-aware)."""
    return datetime.now(timezone.utc)


# ── Config ────────────────────────────────────────────────────────────────────

_CONFIG_PATH = Path(__file__).parent.parent / "guardrails" / "config.yaml"
_config_cache: dict | None = None


def load_config() -> dict:
    """Load guardrails/config.yaml; cached after first call."""
    global _config_cache
    if _config_cache is None:
        import yaml
        with open(_CONFIG_PATH) as f:
            _config_cache = yaml.safe_load(f)
    return _config_cache


def reload_config() -> dict:
    """Force-reload config from disk (useful after AutoResearch edits it)."""
    global _config_cache
    _config_cache = None
    return load_config()
