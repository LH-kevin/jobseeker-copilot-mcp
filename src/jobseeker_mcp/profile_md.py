"""Markdown <-> CandidateProfile adapter.

Keeps the Skill's templates/candidate-profile.md as the user-controlled,
cross-platform format. The database never becomes a lock-in: export renders
this template and import parses it back into the same structured profile.
"""

from __future__ import annotations

import re
from typing import Any

from .schemas import (
    FIELD_LABELS,
    CandidateProfile,
    ExperienceSummary,
    JobSearchStatus,
    JobTargets,
    Preferences,
    SkillItem,
)
from .errors import VALIDATION_ERROR, McpToolError

HEADER = "# 求职者档案（由用户控制）"
NOTE = "> 只填写当前求职任务需要的信息。可留空；不要填写身份证号、银行卡号、密码、验证码或详细家庭隐私。"

SECTION_ORDER = ("求职目标", "经历摘要", "能力清单", "求职偏好", "当前求职状态", "待核实事项")


def render_profile_markdown(profile: CandidateProfile) -> str:
    data = profile.model_dump()
    lines: list[str] = [HEADER, "", NOTE, ""]

    lines.append("## 求职目标")
    for field, label in FIELD_LABELS["targets"].items():
        lines.append(f"- {label}：{data['targets'].get(field, '')}")
    lines.append("")

    lines.append("## 经历摘要")
    for field, label in FIELD_LABELS["experience"].items():
        lines.append(f"- {label}：{data['experience'].get(field, '')}")
    lines.append("")

    lines.append("## 能力清单")
    lines.append("| 能力/技能 | 熟练程度 | 实际使用场景 | 证据 |")
    lines.append("|---|---|---|---|")
    for item in data["skills"]:
        cells = [
            item.get("skill", ""),
            item.get("level", ""),
            item.get("scenario", ""),
            item.get("evidence", ""),
        ]
        escaped = [str(c).replace("|", "\\|").replace("\n", " ") for c in cells]
        lines.append("| " + " | ".join(escaped) + " |")
    if not data["skills"]:
        lines.append("| | | | |")
    lines.append("")

    lines.append("## 求职偏好")
    for field, label in FIELD_LABELS["preferences"].items():
        lines.append(f"- {label}：{data['preferences'].get(field, '')}")
    lines.append("")

    lines.append("## 当前求职状态")
    for field, label in FIELD_LABELS["status"].items():
        lines.append(f"- {label}：{data['status'].get(field, '')}")
    lines.append("")

    lines.append("## 待核实事项")
    for item in data["pending_verifications"]:
        lines.append(f"- {item}")
    if not data["pending_verifications"]:
        lines.append("- ")
    lines.append("")
    return "\n".join(lines)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    # Split on unescaped pipes.
    cells = re.split(r"(?<!\\)\|", stripped)
    return [c.strip().replace("\\|", "|") for c in cells]


def parse_profile_markdown(text: str) -> CandidateProfile:
    """Parse the Skill's candidate-profile template into a profile model."""
    if not isinstance(text, str) or not text.strip():
        raise McpToolError(VALIDATION_ERROR, "导入内容为空，无法解析档案。")

    sections: dict[str, list[str]] = {}
    current: str | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)

    if not any(name in sections for name in SECTION_ORDER):
        raise McpToolError(VALIDATION_ERROR, "未找到任何「## 章节」标题，不符合 candidate-profile.md 模板。")

    data: dict[str, Any] = {
        "targets": {},
        "experience": {},
        "skills": [],
        "preferences": {},
        "status": {},
        "pending_verifications": [],
    }
    label_maps = {
        "求职目标": {v: k for k, v in FIELD_LABELS["targets"].items()},
        "经历摘要": {v: k for k, v in FIELD_LABELS["experience"].items()},
        "求职偏好": {v: k for k, v in FIELD_LABELS["preferences"].items()},
        "当前求职状态": {v: k for k, v in FIELD_LABELS["status"].items()},
    }
    target = {
        "求职目标": "targets",
        "经历摘要": "experience",
        "求职偏好": "preferences",
        "当前求职状态": "status",
    }

    for heading, lines in sections.items():
        if heading in target:
            dest = data[target[heading]]
            for line in lines:
                stripped = line.strip()
                if not stripped.startswith("-"):
                    continue
                body = stripped[1:].strip()
                if not body:
                    continue
                key, sep, value = _split_label(body)
                if not sep:
                    continue
                field = label_maps[heading].get(key)
                if field:
                    dest[field] = value
        elif heading == "能力清单":
            rows = [ln for ln in lines if ln.strip().startswith("|")]
            for row in rows:
                cells = _split_table_row(row)
                if len(cells) < 4:
                    continue
                if cells[0] in ("能力/技能", "") and cells[1] in ("熟练程度", ""):
                    continue
                if set("".join(cells)) <= set("-: "):
                    continue
                if not cells[0]:
                    continue
                data["skills"].append(
                    {
                        "skill": cells[0],
                        "level": cells[1],
                        "scenario": cells[2],
                        "evidence": cells[3],
                    }
                )
        elif heading == "待核实事项":
            for line in lines:
                stripped = line.strip()
                if stripped.startswith("-"):
                    value = stripped[1:].strip()
                    if value:
                        data["pending_verifications"].append(value)

    try:
        return CandidateProfile(
            targets=JobTargets(**data["targets"]),
            experience=ExperienceSummary(**data["experience"]),
            skills=[SkillItem(**item) for item in data["skills"]],
            preferences=Preferences(**data["preferences"]),
            status=JobSearchStatus(**data["status"]),
            pending_verifications=data["pending_verifications"],
        )
    except Exception as exc:
        raise McpToolError(VALIDATION_ERROR, "档案解析失败：字段不符合 candidate-profile.md 模板。") from exc


def _split_label(body: str) -> tuple[str, bool, str]:
    for sep in ("：", ":"):
        if sep in body:
            key, value = body.split(sep, 1)
            return key.strip(), True, value.strip()
    return body, False, ""


def diff_profiles(old: CandidateProfile, new: CandidateProfile) -> dict[str, Any]:
    """Return a compact field-level diff used by import dry-run reports."""
    old_data = old.model_dump()
    new_data = new.model_dump()
    changed: list[str] = []
    added: list[str] = []

    for section in ("targets", "experience", "preferences", "status"):
        for field in old_data[section]:
            before, after = old_data[section][field], new_data[section][field]
            if before != after:
                path = f"{section}.{field}"
                if before == "" and after != "":
                    added.append(path)
                else:
                    changed.append(path)
    if old_data["skills"] != new_data["skills"]:
        if not old_data["skills"]:
            added.append("skills")
        else:
            changed.append("skills")
    if old_data["pending_verifications"] != new_data["pending_verifications"]:
        changed.append("pending_verifications")
    return {"added_fields": added, "changed_fields": changed}
