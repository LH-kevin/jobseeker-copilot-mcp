"""Pydantic schemas and controlled vocabularies.

The controlled vocabularies mirror SKILL.md §3 (five evidence states) and
the skill's assessment language. Anything outside them is rejected at the
tool boundary rather than silently stored.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .errors import VALIDATION_ERROR, McpToolError

VERIFIED_STATUSES: tuple[str, ...] = ("已确认", "外部核验", "合理推断", "待确认", "风险信号")
SOURCE_TYPES: tuple[str, ...] = ("user_statement", "external_link", "file", "manual")
VERDICTS: tuple[str, ...] = ("强匹配", "部分匹配", "明显缺口", "信息不足")
RISK_LEVELS: tuple[str, ...] = ("未知", "低", "中", "高")
VERIFICATION_STATUSES: tuple[str, ...] = ("待核验", "外部核验", "未核实")

MAX_TEXT = 20000
MAX_SHORT = 200


def _check_choice(value: str, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise McpToolError(
            VALIDATION_ERROR,
            f"字段 {field} 的值不在允许范围内：{', '.join(allowed)}",
        )
    return value


class JobTargets(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: str = ""
    industries: str = ""
    locations: str = ""
    expected_salary: str = ""
    work_time: str = ""
    other_constraints: str = ""


class ExperienceSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    education: str = ""
    work: str = ""
    projects: str = ""
    achievements: str = ""


class SkillItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill: str = Field(min_length=1, max_length=MAX_SHORT)
    level: str = ""
    scenario: str = ""
    evidence: str = ""


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priorities: str = ""
    unacceptable: str = ""
    negotiable: str = ""


class JobSearchStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    started_at: str = ""
    applied_count: str = ""
    interview_progress: str = ""
    near_term_goal: str = ""


class CandidateProfile(BaseModel):
    """Structured form of templates/candidate-profile.md.

    Deliberately contains no ID numbers, bank details, passwords or full
    home address fields; the template's own privacy note is enforced by the
    shape of the model.
    """

    model_config = ConfigDict(extra="forbid")
    targets: JobTargets = Field(default_factory=JobTargets)
    experience: ExperienceSummary = Field(default_factory=ExperienceSummary)
    skills: list[SkillItem] = Field(default_factory=list)
    preferences: Preferences = Field(default_factory=Preferences)
    status: JobSearchStatus = Field(default_factory=JobSearchStatus)
    pending_verifications: list[str] = Field(default_factory=list)


class EvidenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=MAX_SHORT)
    source_type: str = "user_statement"
    source_url: str = Field(default="", max_length=1000)
    observed_at: str = Field(default="", max_length=40)
    verified_status: str = "已确认"
    related_type: str = Field(default="", max_length=40)
    related_id: str = Field(default="", max_length=80)
    detail: str = Field(default="", max_length=MAX_TEXT)

    @field_validator("source_type")
    @classmethod
    def _source_type(cls, v: str) -> str:
        return _check_choice(v, SOURCE_TYPES, "source_type")

    @field_validator("verified_status")
    @classmethod
    def _verified_status(cls, v: str) -> str:
        return _check_choice(v, VERIFIED_STATUSES, "verified_status")


class JobIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company: str = Field(min_length=1, max_length=MAX_SHORT)
    title: str = Field(min_length=1, max_length=MAX_SHORT)
    location: str = ""
    source_url: str = Field(default="", max_length=1000)
    posted_date: str = ""
    salary_text: str = ""
    jd_text: str = Field(default="", max_length=MAX_TEXT)
    verification_status: str = "待核验"
    verified_at: str = ""
    risk_level: str = "未知"
    notes: str = Field(default="", max_length=MAX_TEXT)

    @field_validator("verification_status")
    @classmethod
    def _verification(cls, v: str) -> str:
        return _check_choice(v, VERIFICATION_STATUSES, "verification_status")

    @field_validator("risk_level")
    @classmethod
    def _risk(cls, v: str) -> str:
        return _check_choice(v, RISK_LEVELS, "risk_level")


class JobAssessmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(min_length=1, max_length=80)
    verdict: str
    summary: str = Field(min_length=1, max_length=MAX_TEXT)
    matched_evidence: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)

    @field_validator("verdict")
    @classmethod
    def _verdict(cls, v: str) -> str:
        return _check_choice(v, VERDICTS, "verdict")


# Fields a caller may set or patch on an application record.
APPLICATION_FIELDS: tuple[str, ...] = (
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
    "next_action",
    "next_follow_up_date",
    "notes",
)

# Fields returned by list/search tools (never full JD snapshots or notes
# unless a dedicated get_* tool is called).
APPLICATION_SUMMARY_FIELDS: tuple[str, ...] = (
    "application_id",
    "company",
    "role",
    "location",
    "status",
    "applied_date",
    "interview_round",
    "next_action",
    "next_follow_up_date",
    "last_update",
)


def validate_application_patch(patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict) or not patch:
        raise McpToolError(VALIDATION_ERROR, "patch 必须是非空对象。")
    unknown = sorted(set(patch) - set(APPLICATION_FIELDS))
    if unknown:
        raise McpToolError(
            VALIDATION_ERROR,
            f"不允许修改的字段：{', '.join(unknown)}",
        )
    cleaned: dict[str, Any] = {}
    for key, value in patch.items():
        if not isinstance(value, str):
            raise McpToolError(VALIDATION_ERROR, f"字段 {key} 必须是字符串。")
        if len(value) > MAX_TEXT:
            raise McpToolError(VALIDATION_ERROR, f"字段 {key} 超过长度上限。")
        cleaned[key] = value
    return cleaned


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in patch.items():
        if key not in result:
            # Unknown top-level key: leave it so Pydantic reports it.
            result[key] = value
            continue
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            nested = dict(result[key])
            for nkey, nvalue in value.items():
                if nkey not in nested:
                    nested[nkey] = nvalue
                elif isinstance(nvalue, dict) and isinstance(nested.get(nkey), dict):
                    nested[nkey] = _deep_merge(nested[nkey], nvalue)
                else:
                    nested[nkey] = nvalue
            result[key] = nested
        else:
            result[key] = value
    return result


def apply_profile_patch(current: dict[str, Any], patch: dict[str, Any]) -> CandidateProfile:
    """Merge a partial patch into the current profile and validate it."""
    if not isinstance(patch, dict) or not patch:
        raise McpToolError(VALIDATION_ERROR, "patch 必须是非空对象。")
    merged = _deep_merge(current, patch)
    try:
        return CandidateProfile.model_validate(merged)
    except Exception as exc:  # pydantic.ValidationError and friends
        raise McpToolError(
            VALIDATION_ERROR,
            "档案字段校验失败：请检查字段名与数据类型是否与模板一致。",
        ) from exc


def empty_profile() -> dict[str, Any]:
    return CandidateProfile().model_dump()


# --- Profile Markdown template mapping -------------------------------------

SECTION_MAP = {
    "求职目标": "targets",
    "经历摘要": "experience",
    "能力清单": "skills",
    "求职偏好": "preferences",
    "当前求职状态": "status",
    "待核实事项": "pending_verifications",
}

FIELD_LABELS = {
    "targets": {
        "roles": "目标岗位",
        "industries": "目标行业",
        "locations": "目标城市/工作方式",
        "expected_salary": "期望薪资（注明税前/税后）",
        "work_time": "可接受的工作时间/出差",
        "other_constraints": "其他明确约束",
    },
    "experience": {
        "education": "教育经历",
        "work": "工作经历",
        "projects": "项目经历",
        "achievements": "关键成果（注明证据与口径）",
    },
    "preferences": {
        "priorities": "优先考虑",
        "unacceptable": "明确不接受",
        "negotiable": "可协商条件",
    },
    "status": {
        "started_at": "求职开始时间",
        "applied_count": "已投递岗位数（可选）",
        "interview_progress": "当前面试进度",
        "near_term_goal": "近期目标",
    },
}

LABEL_TO_FIELD: dict[str, dict[str, str]] = {
    section: {label: field for field, label in fields.items()}
    for section, fields in FIELD_LABELS.items()
}
