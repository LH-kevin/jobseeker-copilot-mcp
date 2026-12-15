"""CSV <-> application records adapter for templates/application-tracker.csv.

The template header is treated as a fixed contract with the Skill. Import
requires the full header (order may differ); export always writes the header
in template order so Excel/Sheets and the Skill can re-read it unchanged.
"""

from __future__ import annotations

import csv
import io
from typing import Any

from .errors import VALIDATION_ERROR, McpToolError

TRACKER_COLUMNS: tuple[str, ...] = (
    "company",
    "role",
    "location",
    "source_url",
    "posted_date",
    "salary_range",
    "salary_basis",
    "match_level",
    "risk_level",
    "applied_date",
    "status",
    "contact",
    "interview_round",
    "last_update",
    "next_action",
    "next_follow_up_date",
    "notes",
)


def parse_tracker_csv(text: str) -> list[dict[str, str]]:
    if not isinstance(text, str) or not text.strip():
        raise McpToolError(VALIDATION_ERROR, "CSV 内容为空。")
    stream = io.StringIO(text.lstrip("\ufeff"))
    reader = csv.DictReader(stream)
    if not reader.fieldnames:
        raise McpToolError(VALIDATION_ERROR, "CSV 缺少表头。")
    fields = [f.strip() for f in reader.fieldnames]
    missing = [c for c in TRACKER_COLUMNS if c not in fields]
    if missing:
        raise McpToolError(
            VALIDATION_ERROR,
            "CSV 表头与 application-tracker.csv 模板不一致，缺少列：" + ", ".join(missing),
        )
    rows: list[dict[str, str]] = []
    for raw in reader:
        normalized = {k.strip(): (v if isinstance(v, str) else "") for k, v in raw.items() if k is not None}
        if not any((normalized.get(c, "") or "").strip() for c in TRACKER_COLUMNS):
            continue
        company = normalized.get("company", "").strip()
        role = normalized.get("role", "").strip()
        if not company or not role:
            raise McpToolError(VALIDATION_ERROR, "CSV 中存在缺少 company 或 role 的行。")
        row = {c: normalized.get(c, "").strip() for c in TRACKER_COLUMNS}
        row["company"] = company
        row["role"] = role
        rows.append(row)
    return rows


def render_tracker_csv(rows: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(TRACKER_COLUMNS), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: str(row.get(c, "") or "") for c in TRACKER_COLUMNS})
    return buffer.getvalue()
