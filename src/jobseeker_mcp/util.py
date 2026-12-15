"""Small shared helpers: time and stable IDs."""

from __future__ import annotations

from datetime import datetime, timezone
import uuid


def utc_now() -> str:
    """UTC timestamp in ISO-8601 with second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def today_utc() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def one_line(value: str, limit: int = 140) -> str:
    """Collapse whitespace and truncate for audit summaries (never full text)."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
