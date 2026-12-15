"""Domain services behind every MCP tool.

All functions take a Workspace. Reads open a short-lived connection; writes
wrap the mutation and its audit/idempotency records in one IMMEDIATE
transaction so a retried request cannot create duplicates and a failed
request leaves nothing behind.
"""

from __future__ import annotations

from datetime import date, timedelta
import hashlib
import json
import sqlite3
from typing import Any

from .errors import CONFLICT, NOT_FOUND, VALIDATION_ERROR, McpToolError
from .profile_md import diff_profiles, parse_profile_markdown, render_profile_markdown
from .schemas import (
    APPLICATION_FIELDS,
    APPLICATION_SUMMARY_FIELDS,
    MAX_TEXT,
    RISK_DISPOSAL_STATUSES,
    RISK_LEVELS,
    RISK_TARGET_TYPES,
    RISK_VERIFICATION_STATUSES,
    SEARCH_OBJECT_TYPES,
    AssignmentIn,
    CandidateProfile,
    EvidenceIn,
    InterviewReviewIn,
    InterviewSessionIn,
    JobAssessmentIn,
    JobIn,
    OfferIn,
    ResumeIn,
    RiskRecordIn,
    apply_profile_patch,
    validate_application_patch,
)
from .tracker_csv import TRACKER_COLUMNS, parse_tracker_csv, render_tracker_csv
from .util import new_id, one_line, today_utc, utc_now
from .workspace import Workspace

PROFILE_SECTIONS = ("targets", "experience", "skills", "preferences", "status", "pending_verifications")
RESUME_SUMMARY_COLUMNS = (
    "resume_id",
    "title",
    "version",
    "job_id",
    "content_format",
    "summary",
    "char_count",
    "sha256",
    "confirmed_at",
    "created_at",
)


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------


def _audit(conn: sqlite3.Connection, object_type: str, object_id: str, action: str, summary: str) -> None:
    conn.execute(
        "INSERT INTO audit_events(event_id, object_type, object_id, action, actor, occurred_at, change_summary) "
        "VALUES (?, ?, ?, ?, 'mcp', ?, ?)",
        (new_id("aud"), object_type, object_id, action, utc_now(), summary),
    )


def _get_idempotent(conn: sqlite3.Connection, tool_name: str, key: str | None) -> dict[str, Any] | None:
    if not key:
        return None
    row = conn.execute(
        "SELECT result_json FROM idempotency_keys WHERE tool_name = ? AND idempotency_key = ?",
        (tool_name, key),
    ).fetchone()
    if row is None:
        return None
    return json.loads(row["result_json"])


def _put_idempotent(conn: sqlite3.Connection, tool_name: str, key: str | None, result: dict[str, Any]) -> None:
    if not key:
        return
    conn.execute(
        "INSERT INTO idempotency_keys(tool_name, idempotency_key, result_json, created_at) VALUES (?, ?, ?, ?)",
        (tool_name, key, json.dumps(result, ensure_ascii=False), utc_now()),
    )


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _as_bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    raise McpToolError(VALIDATION_ERROR, f"{field} 必须是布尔值（true/false）。")


def _require_resume(conn: sqlite3.Connection, resume_id: str) -> None:
    row = conn.execute("SELECT resume_id FROM resume_versions WHERE resume_id = ?", (resume_id,)).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "关联的简历版本不存在。")


def _validate_model(model_cls: Any, message: str, **data: Any) -> Any:
    try:
        return model_cls(**data)
    except McpToolError:
        raise
    except Exception as exc:  # pydantic.ValidationError and friends
        raise McpToolError(VALIDATION_ERROR, message) from exc


def _check_filter(value: str, allowed: tuple[str, ...], field: str) -> str:
    if value and value not in allowed:
        raise McpToolError(VALIDATION_ERROR, f"字段 {field} 的值不在允许范围内：{', '.join(allowed)}")
    return value


def _require_application(conn: sqlite3.Connection, application_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT application_id, company, role FROM applications WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "关联的投递记录不存在。")
    return row


# ---------------------------------------------------------------------------
# candidate profile
# ---------------------------------------------------------------------------


def get_candidate_profile(ws: Workspace, sections: list[str] | None = None) -> dict[str, Any]:
    if sections:
        unknown = sorted(set(sections) - set(PROFILE_SECTIONS))
        if unknown:
            raise McpToolError(
                VALIDATION_ERROR,
                "未知的档案分区：" + ", ".join(unknown),
            )
    with ws.reader() as conn:
        row = conn.execute(
            "SELECT version, content_json, updated_at FROM candidate_profile WHERE profile_id = 1"
        ).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "尚未建立求职档案。")
    content = json.loads(row["content_json"])
    if sections:
        content = {key: content.get(key) for key in sections}
    return {"version": int(row["version"]), "updated_at": row["updated_at"], "profile": content}


def update_candidate_profile(
    ws: Workspace,
    patch: dict[str, Any],
    note: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "update_candidate_profile"
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        row = conn.execute(
            "SELECT version, content_json FROM candidate_profile WHERE profile_id = 1"
        ).fetchone()
        if row is None:
            raise McpToolError(NOT_FOUND, "尚未建立求职档案。")
        current = json.loads(row["content_json"])
        profile = apply_profile_patch(current, patch)
        new_version = int(row["version"]) + 1
        now = utc_now()
        content = json.dumps(profile.model_dump(), ensure_ascii=False)
        conn.execute(
            "UPDATE candidate_profile SET version = ?, content_json = ?, updated_at = ? WHERE profile_id = 1",
            (new_version, content, now),
        )
        conn.execute(
            "INSERT INTO profile_versions(version, content_json, created_at, note) VALUES (?, ?, ?, ?)",
            (new_version, content, now, note[:200]),
        )
        changed_sections = sorted(patch.keys())
        _audit(conn, "candidate_profile", "1", "update", "version %d; sections: %s" % (new_version, ", ".join(changed_sections)))
        result: dict[str, Any] = {
            "version": new_version,
            "updated_at": now,
            "changed_sections": changed_sections,
            "profile": profile.model_dump(),
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def list_profile_versions(ws: Workspace, limit: int = 20) -> dict[str, Any]:
    limit = _clamp_limit(limit, default=20, maximum=100)
    with ws.reader() as conn:
        rows = conn.execute(
            "SELECT version, created_at, note FROM profile_versions ORDER BY version DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return {
        "versions": [
            {"version": int(r["version"]), "created_at": r["created_at"], "note": r["note"]}
            for r in rows
        ]
    }


# ---------------------------------------------------------------------------
# evidence
# ---------------------------------------------------------------------------


def add_evidence(
    ws: Workspace,
    title: str,
    source_type: str = "user_statement",
    verified_status: str = "已确认",
    observed_at: str = "",
    source_url: str = "",
    related_type: str = "",
    related_id: str = "",
    detail: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "add_evidence"
    model = EvidenceIn(
        title=title,
        source_type=source_type,
        verified_status=verified_status,
        observed_at=observed_at,
        source_url=source_url,
        related_type=related_type,
        related_id=related_id,
        detail=detail,
    )
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        evidence_id = new_id("ev")
        now = utc_now()
        observed = model.observed_at or today_utc()
        conn.execute(
            "INSERT INTO evidence(evidence_id, title, source_type, source_url, observed_at, verified_status, "
            "related_type, related_id, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                evidence_id,
                model.title,
                model.source_type,
                model.source_url,
                observed,
                model.verified_status,
                model.related_type,
                model.related_id,
                model.detail,
                now,
            ),
        )
        _audit(conn, "evidence", evidence_id, "create", "evidence added: " + one_line(model.title, 60))
        result: dict[str, Any] = {
            "evidence_id": evidence_id,
            "observed_at": observed,
            "verified_status": model.verified_status,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def get_evidence(ws: Workspace, evidence_id: str) -> dict[str, Any]:
    with ws.reader() as conn:
        row = conn.execute("SELECT * FROM evidence WHERE evidence_id = ?", (evidence_id,)).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "未找到该证据记录。")
    return _row_dict(row) or {}


def search_evidence(
    ws: Workspace,
    query: str = "",
    related_type: str = "",
    related_id: str = "",
    verified_status: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    limit = _clamp_limit(limit, default=20, maximum=100)
    sql = "SELECT evidence_id, title, source_type, source_url, observed_at, verified_status, related_type, related_id FROM evidence WHERE 1=1"
    params: list[Any] = []
    if query:
        sql += " AND (title LIKE ? OR detail LIKE ?)"
        like = "%" + query + "%"
        params.extend([like, like])
    if related_type:
        sql += " AND related_type = ?"
        params.append(related_type)
    if related_id:
        sql += " AND related_id = ?"
        params.append(related_id)
    if verified_status:
        sql += " AND verified_status = ?"
        params.append(verified_status)
    sql += " ORDER BY observed_at DESC, created_at DESC LIMIT ?"
    params.append(limit)
    with ws.reader() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"items": [dict(r) for r in rows], "count": len(rows)}


# ---------------------------------------------------------------------------
# jobs & assessments
# ---------------------------------------------------------------------------


def save_job(
    ws: Workspace,
    company: str,
    title: str,
    location: str | None = None,
    source_url: str | None = None,
    posted_date: str | None = None,
    salary_text: str | None = None,
    jd_text: str | None = None,
    verification_status: str | None = None,
    verified_at: str | None = None,
    risk_level: str | None = None,
    notes: str | None = None,
    job_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Create a job record or update an existing one.

    Omitted (None) fields keep their stored value on update, so saving a
    verification result never wipes the JD snapshot captured earlier.
    """
    tool = "save_job"
    provided = {
        "location": location,
        "source_url": source_url,
        "posted_date": posted_date,
        "salary_text": salary_text,
        "jd_text": jd_text,
        "verification_status": verification_status,
        "verified_at": verified_at,
        "risk_level": risk_level,
        "notes": notes,
    }
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        now = utc_now()
        existing = None
        if job_id:
            existing = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()

        if existing is None:
            defaults = {
                "location": "",
                "source_url": "",
                "posted_date": "",
                "salary_text": "",
                "jd_text": "",
                "verification_status": "待核验",
                "verified_at": "",
                "risk_level": "未知",
                "notes": "",
            }
            merged = {key: (defaults[key] if provided[key] is None else provided[key]) for key in provided}
            try:
                model = JobIn(
                    company=company,
                    title=title,
                    location=merged["location"],
                    source_url=merged["source_url"],
                    posted_date=merged["posted_date"],
                    salary_text=merged["salary_text"],
                    jd_text=merged["jd_text"],
                    verification_status=merged["verification_status"],
                    verified_at=merged["verified_at"],
                    risk_level=merged["risk_level"],
                    notes=merged["notes"],
                )
            except Exception as exc:
                raise McpToolError(VALIDATION_ERROR, "岗位字段校验失败：请检查风险等级、核验状态与必填项。") from exc
            resolved_id = job_id or new_id("job")
            created = True
            conn.execute(
                "INSERT INTO jobs(job_id, company, title, location, source_url, posted_date, salary_text, "
                "jd_snapshot, verification_status, verified_at, risk_level, notes, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    resolved_id,
                    model.company,
                    model.title,
                    model.location,
                    model.source_url,
                    model.posted_date,
                    model.salary_text,
                    model.jd_text,
                    model.verification_status,
                    model.verified_at,
                    model.risk_level,
                    model.notes,
                    now,
                    now,
                ),
            )
            action = "create"
            audit_label = "%s | %s" % (one_line(model.company, 40), one_line(model.title, 60))
        else:
            assert job_id is not None
            current = dict(existing)
            fields = {
                "company": company,
                "title": title,
                "location": current["location"] if provided["location"] is None else provided["location"],
                "source_url": current["source_url"] if provided["source_url"] is None else provided["source_url"],
                "posted_date": current["posted_date"] if provided["posted_date"] is None else provided["posted_date"],
                "salary_text": current["salary_text"] if provided["salary_text"] is None else provided["salary_text"],
                "jd_snapshot": current["jd_snapshot"] if provided["jd_text"] is None else provided["jd_text"],
                "verification_status": current["verification_status"]
                if provided["verification_status"] is None
                else provided["verification_status"],
                "verified_at": current["verified_at"] if provided["verified_at"] is None else provided["verified_at"],
                "risk_level": current["risk_level"] if provided["risk_level"] is None else provided["risk_level"],
                "notes": current["notes"] if provided["notes"] is None else provided["notes"],
            }
            try:
                model = JobIn(
                    company=fields["company"],
                    title=fields["title"],
                    location=fields["location"],
                    source_url=fields["source_url"],
                    posted_date=fields["posted_date"],
                    salary_text=fields["salary_text"],
                    jd_text=fields["jd_snapshot"],
                    verification_status=fields["verification_status"],
                    verified_at=fields["verified_at"],
                    risk_level=fields["risk_level"],
                    notes=fields["notes"],
                )
            except Exception as exc:
                raise McpToolError(VALIDATION_ERROR, "岗位字段校验失败：请检查风险等级、核验状态与必填项。") from exc
            conn.execute(
                "UPDATE jobs SET company = ?, title = ?, location = ?, source_url = ?, posted_date = ?, "
                "salary_text = ?, jd_snapshot = ?, verification_status = ?, verified_at = ?, risk_level = ?, "
                "notes = ?, updated_at = ? WHERE job_id = ?",
                (
                    model.company,
                    model.title,
                    model.location,
                    model.source_url,
                    model.posted_date,
                    model.salary_text,
                    model.jd_text,
                    model.verification_status,
                    model.verified_at,
                    model.risk_level,
                    model.notes,
                    now,
                    job_id,
                ),
            )
            resolved_id = job_id
            created = False
            action = "update"
            audit_label = "%s | %s" % (one_line(model.company, 40), one_line(model.title, 60))

        _audit(conn, "job", resolved_id, action, audit_label)
        result: dict[str, Any] = {
            "job_id": resolved_id,
            "created": created,
            "updated_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def get_job(ws: Workspace, job_id: str) -> dict[str, Any]:
    with ws.reader() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "未找到该岗位记录。")
    return _row_dict(row) or {}


def search_saved_jobs(
    ws: Workspace,
    query: str = "",
    company: str = "",
    risk_level: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    limit = _clamp_limit(limit, default=20, maximum=100)
    sql = (
        "SELECT job_id, company, title, location, source_url, salary_text, verification_status, risk_level, updated_at "
        "FROM jobs WHERE 1=1"
    )
    params: list[Any] = []
    if query:
        sql += " AND (title LIKE ? OR company LIKE ? OR jd_snapshot LIKE ?)"
        like = "%" + query + "%"
        params.extend([like, like, like])
    if company:
        sql += " AND company LIKE ?"
        params.append("%" + company + "%")
    if risk_level:
        sql += " AND risk_level = ?"
        params.append(risk_level)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    with ws.reader() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"items": [dict(r) for r in rows], "count": len(rows)}


def save_job_assessment(
    ws: Workspace,
    job_id: str,
    verdict: str,
    summary: str,
    matched_evidence: list[str] | None = None,
    gaps: list[str] | None = None,
    risks: list[str] | None = None,
    next_steps: list[str] | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "save_job_assessment"
    model = JobAssessmentIn(
        job_id=job_id,
        verdict=verdict,
        summary=summary,
        matched_evidence=matched_evidence or [],
        gaps=gaps or [],
        risks=risks or [],
        next_steps=next_steps or [],
    )
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        job = conn.execute("SELECT job_id FROM jobs WHERE job_id = ?", (model.job_id,)).fetchone()
        if job is None:
            raise McpToolError(NOT_FOUND, "关联岗位不存在，无法保存匹配分析。")
        assessment_id = new_id("as")
        now = utc_now()
        conn.execute(
            "INSERT INTO job_assessments(assessment_id, job_id, verdict, summary, matched_evidence_json, "
            "gaps_json, risks_json, next_steps_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                assessment_id,
                model.job_id,
                model.verdict,
                model.summary,
                json.dumps(model.matched_evidence, ensure_ascii=False),
                json.dumps(model.gaps, ensure_ascii=False),
                json.dumps(model.risks, ensure_ascii=False),
                json.dumps(model.next_steps, ensure_ascii=False),
                now,
            ),
        )
        _audit(conn, "job_assessment", assessment_id, "create", "verdict: " + model.verdict)
        result: dict[str, Any] = {
            "assessment_id": assessment_id,
            "job_id": model.job_id,
            "created_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def get_job_assessment(ws: Workspace, assessment_id: str) -> dict[str, Any]:
    with ws.reader() as conn:
        row = conn.execute("SELECT * FROM job_assessments WHERE assessment_id = ?", (assessment_id,)).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "未找到该匹配分析记录。")
    record = dict(row)
    record["matched_evidence"] = json.loads(record.pop("matched_evidence_json"))
    record["gaps"] = json.loads(record.pop("gaps_json"))
    record["risks"] = json.loads(record.pop("risks_json"))
    record["next_steps"] = json.loads(record.pop("next_steps_json"))
    return record


# ---------------------------------------------------------------------------
# resume versions (append-only, user-confirmed snapshots)
# ---------------------------------------------------------------------------


def _resume_artifact_rel(resume_id: str, content_format: str) -> str:
    suffix = ".md" if content_format == "markdown" else ".txt"
    return f"artifacts/resumes/{resume_id}{suffix}"


def _resume_suffix(content_format: str) -> str:
    return ".md" if content_format == "markdown" else ".txt"


def save_resume_version(
    ws: Workspace,
    title: str,
    content: str,
    content_format: str = "markdown",
    job_id: str = "",
    summary: str = "",
    linked_experiences: list[str] | None = None,
    linked_evidence_ids: list[str] | None = None,
    confirmed_by_user: bool = False,
    note: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Append a user-confirmed resume version; never overwrites prior versions.

    The server does not generate resume content: the caller must pass
    ``confirmed_by_user=True`` after showing the exact text to the user.
    Version numbers increment per (title, job_id) lineage.
    """
    tool = "save_resume_version"
    if not _as_bool(confirmed_by_user, "confirmed_by_user"):
        raise McpToolError(
            VALIDATION_ERROR,
            "简历内容须经用户确认后才能保存：请先向用户展示完整内容并获得确认，再传 confirmed_by_user=true。",
        )
    try:
        model = ResumeIn(
            title=title,
            content=content,
            content_format=content_format,
            job_id=job_id or "",
            summary=summary,
            linked_experiences=linked_experiences or [],
            linked_evidence_ids=linked_evidence_ids or [],
            note=note,
        )
    except McpToolError:
        raise
    except Exception as exc:  # pydantic.ValidationError and friends
        raise McpToolError(VALIDATION_ERROR, "简历字段校验失败：请检查 title、content 与 content_format。") from exc

    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        if model.job_id:
            job = conn.execute("SELECT job_id FROM jobs WHERE job_id = ?", (model.job_id,)).fetchone()
            if job is None:
                raise McpToolError(NOT_FOUND, "关联岗位不存在。如为通用版简历，可不传 job_id。")
        evidence_ids = list(dict.fromkeys(model.linked_evidence_ids))
        if evidence_ids:
            placeholders = ", ".join("?" for _ in evidence_ids)
            rows = conn.execute(
                f"SELECT evidence_id FROM evidence WHERE evidence_id IN ({placeholders})",
                evidence_ids,
            ).fetchall()
            known = {r["evidence_id"] for r in rows}
            missing = [eid for eid in evidence_ids if eid not in known]
            if missing:
                raise McpToolError(
                    VALIDATION_ERROR,
                    "关联证据不存在：" + ", ".join(missing[:10]) + "。请先保存证据或移除无效引用。",
                )
        lineage = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM resume_versions "
            "WHERE title = ? AND COALESCE(job_id, '') = ?",
            (model.title, model.job_id),
        ).fetchone()
        version = int(lineage["v"]) + 1
        resume_id = new_id("res")
        now = utc_now()
        digest = hashlib.sha256(model.content.encode("utf-8")).hexdigest()
        artifact_rel = _resume_artifact_rel(resume_id, model.content_format)
        artifact_abs = ws.path / artifact_rel
        artifact_abs.parent.mkdir(parents=True, exist_ok=True)
        try:
            artifact_abs.write_text(model.content, encoding="utf-8")
        except OSError as exc:
            raise McpToolError(VALIDATION_ERROR, "无法写入简历快照文件，本次保存未生效。") from exc
        try:
            conn.execute(
                "INSERT INTO resume_versions(resume_id, job_id, title, version, content_format, content, summary, "
                "linked_experiences_json, linked_evidence_json, artifact_path, sha256, char_count, note, "
                "confirmed_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    resume_id,
                    model.job_id or None,
                    model.title,
                    version,
                    model.content_format,
                    model.content,
                    model.summary,
                    json.dumps(model.linked_experiences, ensure_ascii=False),
                    json.dumps(evidence_ids, ensure_ascii=False),
                    artifact_rel,
                    digest,
                    len(model.content),
                    model.note,
                    now,
                    now,
                ),
            )
        except Exception:
            artifact_abs.unlink(missing_ok=True)
            raise
        _audit(conn, "resume", resume_id, "create", "%s v%d" % (one_line(model.title, 60), version))
        result: dict[str, Any] = {
            "resume_id": resume_id,
            "title": model.title,
            "version": version,
            "job_id": model.job_id,
            "content_format": model.content_format,
            "summary": model.summary,
            "linked_experiences": model.linked_experiences,
            "linked_evidence_ids": evidence_ids,
            "artifact_path": artifact_rel,
            "sha256": digest,
            "char_count": len(model.content),
            "confirmed_at": now,
            "created_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def get_resume_version(ws: Workspace, resume_id: str, include_content: bool = False) -> dict[str, Any]:
    """Read one resume version's metadata; full text only when explicitly requested."""
    include_content = _as_bool(include_content, "include_content")
    with ws.reader() as conn:
        row = conn.execute("SELECT * FROM resume_versions WHERE resume_id = ?", (resume_id,)).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "未找到该简历版本。")
    record = dict(row)
    record["version"] = int(record["version"])
    record["linked_experiences"] = json.loads(record.pop("linked_experiences_json"))
    record["linked_evidence_ids"] = json.loads(record.pop("linked_evidence_json"))
    record["has_content"] = True
    if not include_content:
        record.pop("content", None)
    return record


def list_resume_versions(
    ws: Workspace,
    title: str = "",
    job_id: str = "",
    query: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """List resume versions as summaries (never full text)."""
    limit = _clamp_limit(limit, default=20, maximum=100)
    sql = "SELECT %s FROM resume_versions WHERE 1=1" % ", ".join(RESUME_SUMMARY_COLUMNS)
    params: list[Any] = []
    if title:
        sql += " AND title LIKE ?"
        params.append("%" + title + "%")
    if job_id:
        sql += " AND job_id = ?"
        params.append(job_id)
    if query:
        sql += " AND (title LIKE ? OR summary LIKE ?)"
        like = "%" + query + "%"
        params.extend([like, like])
    sql += " ORDER BY created_at DESC, version DESC LIMIT ?"
    params.append(limit)
    with ws.reader() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"items": [dict(r) for r in rows], "count": len(rows)}


def export_resume(ws: Workspace, resume_id: str, include_content: bool = False) -> dict[str, Any]:
    """Export a saved resume version unchanged to exports/resumes/<resume_id>.<ext>.

    The exported bytes are exactly the stored snapshot (sha256 matches); the
    full text is returned only when include_content=True.
    """
    include_content = _as_bool(include_content, "include_content")
    with ws.reader() as conn:
        row = conn.execute("SELECT * FROM resume_versions WHERE resume_id = ?", (resume_id,)).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "未找到该简历版本。")
    content = row["content"]
    rel_path = "exports/resumes/%s%s" % (row["resume_id"], _resume_suffix(row["content_format"]))
    target = ws.path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    result: dict[str, Any] = {
        "resume_id": row["resume_id"],
        "title": row["title"],
        "version": int(row["version"]),
        "content_format": row["content_format"],
        "path": rel_path,
        "bytes": len(content.encode("utf-8")),
        "sha256": row["sha256"],
    }
    if include_content:
        result["content"] = content
    return result


# ---------------------------------------------------------------------------
# applications & events
# ---------------------------------------------------------------------------


def _application_short_fields(values: dict[str, Any]) -> dict[str, Any]:
    """Validate the free-form application fields set by callers."""
    cleaned: dict[str, Any] = {}
    for key in APPLICATION_FIELDS:
        value = values.get(key, "")
        if not isinstance(value, str):
            raise McpToolError(VALIDATION_ERROR, f"字段 {key} 必须是字符串。")
        limit = 20000 if key == "notes" else 200
        if len(value) > limit:
            raise McpToolError(VALIDATION_ERROR, f"字段 {key} 超过长度上限。")
        cleaned[key] = value
    if not cleaned["company"].strip() or not cleaned["role"].strip():
        raise McpToolError(VALIDATION_ERROR, "company 与 role 为必填。")
    if not cleaned["status"].strip():
        cleaned["status"] = "待投递"
    if len(cleaned["status"]) > 30:
        raise McpToolError(VALIDATION_ERROR, "status 过长（最多 30 字符）。")
    return cleaned


def create_application(
    ws: Workspace,
    company: str,
    role: str,
    job_id: str | None = None,
    resume_id: str = "",
    location: str = "",
    source_url: str = "",
    posted_date: str = "",
    salary_range: str = "",
    salary_basis: str = "",
    match_level: str = "",
    risk_level: str = "",
    applied_date: str = "",
    status: str = "待投递",
    contact: str = "",
    interview_round: str = "",
    next_action: str = "",
    next_follow_up_date: str = "",
    notes: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "create_application"
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        fields = _application_short_fields(
            {
                "company": company,
                "role": role,
                "resume_id": resume_id,
                "location": location,
                "source_url": source_url,
                "posted_date": posted_date,
                "salary_range": salary_range,
                "salary_basis": salary_basis,
                "match_level": match_level,
                "risk_level": risk_level,
                "applied_date": applied_date,
                "status": status,
                "contact": contact,
                "interview_round": interview_round,
                "next_action": next_action,
                "next_follow_up_date": next_follow_up_date,
                "notes": notes,
            }
        )
        if job_id:
            job = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if job is None:
                raise McpToolError(NOT_FOUND, "关联岗位不存在。如仅记录投递，可不传 job_id。")
            # Fill only fields the caller left empty, from the saved job.
            if not fields["location"]:
                fields["location"] = job["location"]
            if not fields["source_url"]:
                fields["source_url"] = job["source_url"]
            if not fields["posted_date"]:
                fields["posted_date"] = job["posted_date"]
            if not fields["salary_range"]:
                fields["salary_range"] = job["salary_text"]
            if not fields["risk_level"]:
                fields["risk_level"] = job["risk_level"]
        if fields["resume_id"]:
            _require_resume(conn, fields["resume_id"])
        application_id = new_id("app")
        now = utc_now()
        conn.execute(
            "INSERT INTO applications(application_id, job_id, resume_id, company, role, location, source_url, posted_date, "
            "salary_range, salary_basis, match_level, risk_level, applied_date, status, contact, interview_round, "
            "last_update, next_action, next_follow_up_date, notes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                application_id,
                job_id or None,
                fields["resume_id"] or None,
                fields["company"],
                fields["role"],
                fields["location"],
                fields["source_url"],
                fields["posted_date"],
                fields["salary_range"],
                fields["salary_basis"],
                fields["match_level"],
                fields["risk_level"],
                fields["applied_date"],
                fields["status"],
                fields["contact"],
                fields["interview_round"],
                now,
                fields["next_action"],
                fields["next_follow_up_date"],
                fields["notes"],
                now,
                now,
            ),
        )
        conn.execute(
            "INSERT INTO application_events(event_id, application_id, event_type, occurred_at, note, source, created_at) "
            "VALUES (?, ?, 'created', ?, ?, 'mcp', ?)",
            (new_id("evt"), application_id, now, "application record created", now),
        )
        _audit(conn, "application", application_id, "create", one_line(fields["company"], 40) + " | " + one_line(fields["role"], 60))
        result: dict[str, Any] = {
            "application_id": application_id,
            "status": fields["status"],
            "created_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def update_application(
    ws: Workspace,
    application_id: str,
    patch: dict[str, Any],
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "update_application"
    cleaned = validate_application_patch(patch)
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        existing = conn.execute("SELECT * FROM applications WHERE application_id = ?", (application_id,)).fetchone()
        if existing is None:
            raise McpToolError(NOT_FOUND, "未找到该投递记录。")
        if "company" in cleaned and not cleaned["company"].strip():
            raise McpToolError(VALIDATION_ERROR, "company 不能为空。")
        if "role" in cleaned and not cleaned["role"].strip():
            raise McpToolError(VALIDATION_ERROR, "role 不能为空。")
        if "status" in cleaned and not cleaned["status"].strip():
            raise McpToolError(VALIDATION_ERROR, "status 不能为空。")
        if "resume_id" in cleaned:
            cleaned["resume_id"] = cleaned["resume_id"].strip()
            if cleaned["resume_id"]:
                _require_resume(conn, cleaned["resume_id"])
            else:
                cleaned["resume_id"] = None
        assignments = ", ".join(f"{key} = ?" for key in cleaned)
        now = utc_now()
        params = list(cleaned.values()) + [now, now, application_id]
        conn.execute(
            f"UPDATE applications SET {assignments}, last_update = ?, updated_at = ? WHERE application_id = ?",
            params,
        )
        conn.execute(
            "INSERT INTO application_events(event_id, application_id, event_type, occurred_at, note, source, created_at) "
            "VALUES (?, ?, 'updated', ?, ?, 'mcp', ?)",
            (new_id("evt"), application_id, now, "fields: " + ", ".join(sorted(cleaned)), now),
        )
        _audit(conn, "application", application_id, "update", "fields: " + ", ".join(sorted(cleaned)))
        row = conn.execute("SELECT * FROM applications WHERE application_id = ?", (application_id,)).fetchone()
        result: dict[str, Any] = {"application": dict(row), "idempotent_replay": False}
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def list_applications(
    ws: Workspace,
    status: str = "",
    company: str = "",
    query: str = "",
    limit: int = 50,
) -> dict[str, Any]:
    limit = _clamp_limit(limit, default=50, maximum=200)
    sql = "SELECT %s FROM applications WHERE 1=1" % ", ".join(APPLICATION_SUMMARY_FIELDS)
    params: list[Any] = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if company:
        sql += " AND company LIKE ?"
        params.append("%" + company + "%")
    if query:
        sql += " AND (company LIKE ? OR role LIKE ?)"
        like = "%" + query + "%"
        params.extend([like, like])
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    with ws.reader() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"items": [dict(r) for r in rows], "count": len(rows)}


def record_application_event(
    ws: Workspace,
    application_id: str,
    event_type: str,
    occurred_at: str = "",
    note: str = "",
    source: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "record_application_event"
    if not isinstance(event_type, str) or not event_type.strip() or len(event_type) > 40:
        raise McpToolError(VALIDATION_ERROR, "event_type 必填，且不超过 40 字符。")
    if len(note) > 20000:
        raise McpToolError(VALIDATION_ERROR, "note 过长。")
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        existing = conn.execute(
            "SELECT application_id FROM applications WHERE application_id = ?", (application_id,)
        ).fetchone()
        if existing is None:
            raise McpToolError(NOT_FOUND, "未找到该投递记录。")
        event_id = new_id("evt")
        now = utc_now()
        occurred = occurred_at or now
        conn.execute(
            "INSERT INTO application_events(event_id, application_id, event_type, occurred_at, note, source, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event_id, application_id, event_type.strip(), occurred, note, source, now),
        )
        conn.execute(
            "UPDATE applications SET last_update = ?, updated_at = ? WHERE application_id = ?",
            (now, now, application_id),
        )
        _audit(conn, "application", application_id, "event", "event: " + event_type.strip())
        result: dict[str, Any] = {
            "event_id": event_id,
            "application_id": application_id,
            "occurred_at": occurred,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def list_application_events(ws: Workspace, application_id: str, limit: int = 50) -> dict[str, Any]:
    limit = _clamp_limit(limit, default=50, maximum=200)
    with ws.reader() as conn:
        app = conn.execute("SELECT application_id FROM applications WHERE application_id = ?", (application_id,)).fetchone()
        if app is None:
            raise McpToolError(NOT_FOUND, "未找到该投递记录。")
        rows = conn.execute(
            "SELECT event_id, application_id, event_type, occurred_at, note, source, created_at "
            "FROM application_events WHERE application_id = ? ORDER BY occurred_at DESC, created_at DESC LIMIT ?",
            (application_id, limit),
        ).fetchall()
    return {"items": [dict(r) for r in rows], "count": len(rows)}


# ---------------------------------------------------------------------------
# interviews & reviews
# ---------------------------------------------------------------------------

_REVIEW_LIST_FIELDS: tuple[str, ...] = (
    "strengths",
    "evidence_gaps",
    "knowledge_gaps",
    "structure_issues",
    "company_insights",
    "hr_followups",
    "next_actions",
    "practice_questions",
)


def _review_from_row(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    for name in _REVIEW_LIST_FIELDS:
        record[name] = json.loads(record.pop(name + "_json"))
    return record


def _session_from_row(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    record["questions"] = json.loads(record.pop("questions_json"))
    return record


def _normalize_questions(raw: Any) -> list[Any]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise McpToolError(VALIDATION_ERROR, "questions 必须是数组，元素为对象或字符串。")
    normalized: list[Any] = []
    for item in raw:
        if isinstance(item, str):
            normalized.append({"question": item})
        else:
            normalized.append(item)
    return normalized


def save_interview_session(
    ws: Workspace,
    application_id: str,
    round: str | None = None,
    scheduled_date: str | None = None,
    interview_format: str | None = None,
    interviewer: str | None = None,
    status: str | None = None,
    outcome: str | None = None,
    questions: list[Any] | None = None,
    prep_notes: str | None = None,
    notes: str | None = None,
    session_id: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Create or update an interview session.

    Omitted (None) fields keep their stored value on update. ``round`` is
    required when creating a session. ``questions`` accepts objects
    ``{question, answer, follow_up, improvement}`` or plain question strings.
    """
    tool = "save_interview_session"
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        existing = None
        if session_id:
            existing = conn.execute("SELECT * FROM interview_sessions WHERE session_id = ?", (session_id,)).fetchone()
            if existing is None:
                raise McpToolError(NOT_FOUND, "未找到该面试记录。")
            if existing["application_id"] != application_id:
                raise McpToolError(VALIDATION_ERROR, "更新面试记录时不能更换关联的投递记录。")
        _require_application(conn, application_id)
        base: dict[str, Any] = {}
        if existing is not None:
            base = {
                "round": existing["round"],
                "scheduled_date": existing["scheduled_date"],
                "interview_format": existing["interview_format"],
                "interviewer": existing["interviewer"],
                "status": existing["status"],
                "outcome": existing["outcome"],
                "questions": json.loads(existing["questions_json"]),
                "prep_notes": existing["prep_notes"],
                "notes": existing["notes"],
            }
        defaults: dict[str, Any] = {
            "scheduled_date": "",
            "interview_format": "",
            "interviewer": "",
            "status": "准备中",
            "outcome": "待定",
            "questions": [],
            "prep_notes": "",
            "notes": "",
        }
        provided = {
            "scheduled_date": scheduled_date,
            "interview_format": interview_format,
            "interviewer": interviewer,
            "status": status,
            "outcome": outcome,
            "prep_notes": prep_notes,
            "notes": notes,
        }
        fields: dict[str, Any] = {}
        for key in defaults:
            if key == "questions":
                fields[key] = _normalize_questions(questions) if questions is not None else base.get(key, [])
            elif provided[key] is not None:
                fields[key] = provided[key]
            else:
                fields[key] = base.get(key, defaults[key])
        round_value = round if round is not None else base.get("round", "")
        model = _validate_model(
            InterviewSessionIn,
            "面试记录字段校验失败：请检查 round（新建时必填）、status、outcome、questions 的取值与长度。",
            application_id=application_id,
            round=round_value,
            **fields,
        )
        now = utc_now()
        created = existing is None
        if created:
            resolved_id = session_id or new_id("itv")
            conn.execute(
                "INSERT INTO interview_sessions(session_id, application_id, round, scheduled_date, interview_format, "
                "interviewer, status, outcome, questions_json, prep_notes, notes, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    resolved_id,
                    model.application_id,
                    model.round,
                    model.scheduled_date,
                    model.interview_format,
                    model.interviewer,
                    model.status,
                    model.outcome,
                    json.dumps([q.model_dump() for q in model.questions], ensure_ascii=False),
                    model.prep_notes,
                    model.notes,
                    now,
                    now,
                ),
            )
        else:
            resolved_id = session_id or ""
            conn.execute(
                "UPDATE interview_sessions SET round = ?, scheduled_date = ?, interview_format = ?, interviewer = ?, "
                "status = ?, outcome = ?, questions_json = ?, prep_notes = ?, notes = ?, updated_at = ? "
                "WHERE session_id = ?",
                (
                    model.round,
                    model.scheduled_date,
                    model.interview_format,
                    model.interviewer,
                    model.status,
                    model.outcome,
                    json.dumps([q.model_dump() for q in model.questions], ensure_ascii=False),
                    model.prep_notes,
                    model.notes,
                    now,
                    resolved_id,
                ),
            )
        _audit(conn, "interview_session", resolved_id, "create" if created else "update", "%s | %s" % (one_line(model.round, 40), model.status))
        result: dict[str, Any] = {
            "session_id": resolved_id,
            "application_id": model.application_id,
            "round": model.round,
            "status": model.status,
            "outcome": model.outcome,
            "created": created,
            "updated_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def get_interview_session(ws: Workspace, session_id: str) -> dict[str, Any]:
    with ws.reader() as conn:
        row = conn.execute(
            "SELECT s.*, a.company, a.role FROM interview_sessions s "
            "JOIN applications a ON a.application_id = s.application_id WHERE s.session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise McpToolError(NOT_FOUND, "未找到该面试记录。")
        review = conn.execute("SELECT * FROM interview_reviews WHERE session_id = ?", (session_id,)).fetchone()
    record = _session_from_row(row)
    record["review"] = _review_from_row(review) if review is not None else None
    return record


def save_interview_review(
    ws: Workspace,
    session_id: str,
    summary: str | None = None,
    strengths: list[str] | None = None,
    evidence_gaps: list[str] | None = None,
    knowledge_gaps: list[str] | None = None,
    structure_issues: list[str] | None = None,
    company_insights: list[str] | None = None,
    hr_followups: list[str] | None = None,
    next_actions: list[str] | None = None,
    practice_questions: list[str] | None = None,
    follow_up_date: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Save or replace the single review attached to an interview session."""
    tool = "save_interview_review"
    provided_lists = {
        "strengths": strengths,
        "evidence_gaps": evidence_gaps,
        "knowledge_gaps": knowledge_gaps,
        "structure_issues": structure_issues,
        "company_insights": company_insights,
        "hr_followups": hr_followups,
        "next_actions": next_actions,
        "practice_questions": practice_questions,
    }
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        session = conn.execute(
            "SELECT session_id FROM interview_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if session is None:
            raise McpToolError(NOT_FOUND, "未找到该面试记录。")
        existing = conn.execute("SELECT * FROM interview_reviews WHERE session_id = ?", (session_id,)).fetchone()
        base = _review_from_row(existing) if existing is not None else {}
        data: dict[str, Any] = {
            "summary": summary if summary is not None else base.get("summary", ""),
            "follow_up_date": follow_up_date if follow_up_date is not None else base.get("follow_up_date", ""),
        }
        for name in _REVIEW_LIST_FIELDS:
            data[name] = provided_lists[name] if provided_lists[name] is not None else base.get(name, [])
        model = _validate_model(
            InterviewReviewIn,
            "面试复盘字段校验失败：请检查各复盘列表的格式、项数与长度。",
            **data,
        )
        now = utc_now()
        list_json = {name: json.dumps(getattr(model, name), ensure_ascii=False) for name in _REVIEW_LIST_FIELDS}
        created = existing is None
        if created:
            review_id = new_id("rev")
            conn.execute(
                "INSERT INTO interview_reviews(review_id, session_id, summary, strengths_json, evidence_gaps_json, "
                "knowledge_gaps_json, structure_issues_json, company_insights_json, hr_followups_json, "
                "next_actions_json, practice_questions_json, follow_up_date, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    review_id,
                    session_id,
                    model.summary,
                    list_json["strengths"],
                    list_json["evidence_gaps"],
                    list_json["knowledge_gaps"],
                    list_json["structure_issues"],
                    list_json["company_insights"],
                    list_json["hr_followups"],
                    list_json["next_actions"],
                    list_json["practice_questions"],
                    model.follow_up_date,
                    now,
                    now,
                ),
            )
        else:
            review_id = existing["review_id"]
            conn.execute(
                "UPDATE interview_reviews SET summary = ?, strengths_json = ?, evidence_gaps_json = ?, "
                "knowledge_gaps_json = ?, structure_issues_json = ?, company_insights_json = ?, hr_followups_json = ?, "
                "next_actions_json = ?, practice_questions_json = ?, follow_up_date = ?, updated_at = ? "
                "WHERE review_id = ?",
                (
                    model.summary,
                    list_json["strengths"],
                    list_json["evidence_gaps"],
                    list_json["knowledge_gaps"],
                    list_json["structure_issues"],
                    list_json["company_insights"],
                    list_json["hr_followups"],
                    list_json["next_actions"],
                    list_json["practice_questions"],
                    model.follow_up_date,
                    now,
                    review_id,
                ),
            )
        _audit(conn, "interview_review", review_id, "create" if created else "update", "session: " + session_id)
        result: dict[str, Any] = {
            "review_id": review_id,
            "session_id": session_id,
            "created": created,
            "follow_up_date": model.follow_up_date,
            "updated_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def list_interview_sessions(
    ws: Workspace,
    application_id: str = "",
    status: str = "",
    outcome: str = "",
    query: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    limit = _clamp_limit(limit, default=20, maximum=100)
    sql = (
        "SELECT s.session_id, s.application_id, a.company, a.role, s.round, s.scheduled_date, s.interview_format, "
        "s.interviewer, s.status, s.outcome, s.questions_json, "
        "CASE WHEN r.review_id IS NULL THEN 0 ELSE 1 END AS has_review, "
        "COALESCE(r.follow_up_date, '') AS follow_up_date, s.updated_at "
        "FROM interview_sessions s "
        "JOIN applications a ON a.application_id = s.application_id "
        "LEFT JOIN interview_reviews r ON r.session_id = s.session_id WHERE 1=1"
    )
    params: list[Any] = []
    if application_id:
        sql += " AND s.application_id = ?"
        params.append(application_id)
    if status:
        sql += " AND s.status = ?"
        params.append(status)
    if outcome:
        sql += " AND s.outcome = ?"
        params.append(outcome)
    if query:
        sql += " AND (s.round LIKE ? OR s.interviewer LIKE ? OR s.notes LIKE ?)"
        like = "%" + query + "%"
        params.extend([like, like, like])
    sql += " ORDER BY s.scheduled_date DESC, s.created_at DESC LIMIT ?"
    params.append(limit)
    with ws.reader() as conn:
        rows = conn.execute(sql, params).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["question_count"] = len(json.loads(item.pop("questions_json") or "[]"))
        items.append(item)
    return {"items": items, "count": len(items)}


# ---------------------------------------------------------------------------
# take-home assignments
# ---------------------------------------------------------------------------

_ASSIGNMENT_STRING_FIELDS: tuple[str, ...] = (
    "title",
    "requirements",
    "rules",
    "deadline",
    "estimated_hours",
    "status",
    "notes",
)
_ASSIGNMENT_LIST_FIELDS: tuple[str, ...] = ("deliverables", "ip_risks")
_ASSIGNMENT_PATCH_FIELDS: tuple[str, ...] = _ASSIGNMENT_STRING_FIELDS + _ASSIGNMENT_LIST_FIELDS


def _assignment_from_row(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    record["deliverables"] = json.loads(record.pop("deliverables_json") or "[]")
    record["ip_risks"] = json.loads(record.pop("ip_risks_json") or "[]")
    return record


def save_assignment(
    ws: Workspace,
    application_id: str,
    title: str,
    requirements: str = "",
    rules: str = "",
    deadline: str = "",
    estimated_hours: str = "",
    deliverables: list[str] | None = None,
    ip_risks: list[str] | None = None,
    status: str = "待评估",
    notes: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "save_assignment"
    model = _validate_model(
        AssignmentIn,
        "面试作业字段校验失败：请检查 status、deliverables、ip_risks 与必填项。",
        application_id=application_id,
        title=title,
        requirements=requirements,
        rules=rules,
        deadline=deadline,
        estimated_hours=estimated_hours,
        deliverables=deliverables or [],
        ip_risks=ip_risks or [],
        status=status,
        notes=notes,
    )
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        _require_application(conn, model.application_id)
        task_id = new_id("task")
        now = utc_now()
        conn.execute(
            "INSERT INTO assignments(task_id, application_id, title, requirements, rules, deadline, estimated_hours, "
            "deliverables_json, ip_risks_json, status, notes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                model.application_id,
                model.title,
                model.requirements,
                model.rules,
                model.deadline,
                model.estimated_hours,
                json.dumps(model.deliverables, ensure_ascii=False),
                json.dumps(model.ip_risks, ensure_ascii=False),
                model.status,
                model.notes,
                now,
                now,
            ),
        )
        _audit(conn, "assignment", task_id, "create", one_line(model.title, 60) + " | " + model.status)
        result: dict[str, Any] = {
            "task_id": task_id,
            "application_id": model.application_id,
            "title": model.title,
            "status": model.status,
            "created_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def update_assignment(
    ws: Workspace,
    task_id: str,
    patch: dict[str, Any],
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "update_assignment"
    if not isinstance(patch, dict) or not patch:
        raise McpToolError(VALIDATION_ERROR, "patch 必须是非空对象。")
    unknown = sorted(set(patch) - set(_ASSIGNMENT_PATCH_FIELDS))
    if unknown:
        raise McpToolError(VALIDATION_ERROR, "不允许修改的字段：" + ", ".join(unknown))
    for key, value in patch.items():
        if key in _ASSIGNMENT_LIST_FIELDS:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise McpToolError(VALIDATION_ERROR, f"字段 {key} 必须是字符串数组。")
        elif not isinstance(value, str):
            raise McpToolError(VALIDATION_ERROR, f"字段 {key} 必须是字符串。")
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        existing = conn.execute("SELECT * FROM assignments WHERE task_id = ?", (task_id,)).fetchone()
        if existing is None:
            raise McpToolError(NOT_FOUND, "未找到该面试作业记录。")
        current = _assignment_from_row(existing)
        merged = {key: current.get(key, "") for key in _ASSIGNMENT_STRING_FIELDS}
        merged["deliverables"] = current["deliverables"]
        merged["ip_risks"] = current["ip_risks"]
        merged["application_id"] = current["application_id"]
        merged.update(patch)
        model = _validate_model(
            AssignmentIn,
            "面试作业字段校验失败：请检查 status、deliverables、ip_risks 与必填项。",
            **merged,
        )
        now = utc_now()
        conn.execute(
            "UPDATE assignments SET title = ?, requirements = ?, rules = ?, deadline = ?, estimated_hours = ?, "
            "deliverables_json = ?, ip_risks_json = ?, status = ?, notes = ?, updated_at = ? WHERE task_id = ?",
            (
                model.title,
                model.requirements,
                model.rules,
                model.deadline,
                model.estimated_hours,
                json.dumps(model.deliverables, ensure_ascii=False),
                json.dumps(model.ip_risks, ensure_ascii=False),
                model.status,
                model.notes,
                now,
                task_id,
            ),
        )
        _audit(conn, "assignment", task_id, "update", "fields: " + ", ".join(sorted(patch)))
        row = conn.execute("SELECT * FROM assignments WHERE task_id = ?", (task_id,)).fetchone()
        result: dict[str, Any] = {"assignment": _assignment_from_row(row), "idempotent_replay": False}
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def get_assignment(ws: Workspace, task_id: str) -> dict[str, Any]:
    with ws.reader() as conn:
        row = conn.execute(
            "SELECT t.*, a.company, a.role FROM assignments t "
            "JOIN applications a ON a.application_id = t.application_id WHERE t.task_id = ?",
            (task_id,),
        ).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "未找到该面试作业记录。")
    return _assignment_from_row(row)


# ---------------------------------------------------------------------------
# offers & compensation
# ---------------------------------------------------------------------------


def _offer_from_row(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    record["pending_confirmations"] = json.loads(record.pop("pending_confirmations_json") or "[]")
    return record


def save_offer(
    ws: Workspace,
    application_id: str,
    offer_id: str | None = None,
    contract_entity: str | None = None,
    source_type: str | None = None,
    base_monthly: float | None = None,
    fixed_months: float | None = None,
    probation_monthly: float | None = None,
    probation_months: float | None = None,
    bonus_conservative: float | None = None,
    bonus_neutral: float | None = None,
    bonus_optimistic: float | None = None,
    equity_text: str | None = None,
    social_insurance: str | None = None,
    location: str | None = None,
    work_hours: str | None = None,
    role_duties: str | None = None,
    reporting: str | None = None,
    growth: str | None = None,
    restrictive_clauses: str | None = None,
    risks: str | None = None,
    pending_confirmations: list[str] | None = None,
    received_date: str | None = None,
    reply_deadline: str | None = None,
    status: str | None = None,
    analysis_summary: str | None = None,
    notes: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Create an offer record, or update one when ``offer_id`` is given.

    Omitted (None) fields keep their stored value on update. Amounts are in
    CNY and pre-tax; equity is recorded as text and never converted to cash.
    """
    tool = "save_offer"
    provided = {
        "contract_entity": contract_entity,
        "source_type": source_type,
        "base_monthly": base_monthly,
        "fixed_months": fixed_months,
        "probation_monthly": probation_monthly,
        "probation_months": probation_months,
        "bonus_conservative": bonus_conservative,
        "bonus_neutral": bonus_neutral,
        "bonus_optimistic": bonus_optimistic,
        "equity_text": equity_text,
        "social_insurance": social_insurance,
        "location": location,
        "work_hours": work_hours,
        "role_duties": role_duties,
        "reporting": reporting,
        "growth": growth,
        "restrictive_clauses": restrictive_clauses,
        "risks": risks,
        "received_date": received_date,
        "reply_deadline": reply_deadline,
        "status": status,
        "analysis_summary": analysis_summary,
        "notes": notes,
    }
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        existing = None
        if offer_id:
            existing = conn.execute("SELECT * FROM offers WHERE offer_id = ?", (offer_id,)).fetchone()
            if existing is None:
                raise McpToolError(NOT_FOUND, "未找到该 Offer 记录。")
            if existing["application_id"] != application_id:
                raise McpToolError(VALIDATION_ERROR, "更新 Offer 时不能更换关联的投递记录。")
        _require_application(conn, application_id)
        defaults: dict[str, Any] = {
            "contract_entity": "",
            "source_type": "待核实",
            "base_monthly": None,
            "fixed_months": 12,
            "probation_monthly": None,
            "probation_months": 0,
            "bonus_conservative": 0,
            "bonus_neutral": 0,
            "bonus_optimistic": 0,
            "equity_text": "",
            "social_insurance": "",
            "location": "",
            "work_hours": "",
            "role_duties": "",
            "reporting": "",
            "growth": "",
            "restrictive_clauses": "",
            "risks": "",
            "received_date": "",
            "reply_deadline": "",
            "status": "已收到",
            "analysis_summary": "",
            "notes": "",
        }
        data: dict[str, Any] = {}
        for key, value in provided.items():
            if value is not None:
                data[key] = value
            elif existing is not None:
                data[key] = existing[key]
            else:
                data[key] = defaults[key]
        if pending_confirmations is not None:
            data["pending_confirmations"] = pending_confirmations
        elif existing is not None:
            data["pending_confirmations"] = json.loads(existing["pending_confirmations_json"] or "[]")
        else:
            data["pending_confirmations"] = []
        model = _validate_model(
            OfferIn,
            "Offer 字段校验失败：请检查 status、source_type、金额与月数的取值范围。",
            application_id=application_id,
            **data,
        )
        now = utc_now()
        created = existing is None
        if created:
            resolved_id = offer_id or new_id("offer")
            conn.execute(
                "INSERT INTO offers(offer_id, application_id, contract_entity, source_type, base_monthly, fixed_months, "
                "probation_monthly, probation_months, bonus_conservative, bonus_neutral, bonus_optimistic, equity_text, "
                "social_insurance, location, work_hours, role_duties, reporting, growth, restrictive_clauses, risks, "
                "pending_confirmations_json, received_date, reply_deadline, status, analysis_summary, notes, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    resolved_id,
                    model.application_id,
                    model.contract_entity,
                    model.source_type,
                    model.base_monthly,
                    model.fixed_months,
                    model.probation_monthly,
                    model.probation_months,
                    model.bonus_conservative,
                    model.bonus_neutral,
                    model.bonus_optimistic,
                    model.equity_text,
                    model.social_insurance,
                    model.location,
                    model.work_hours,
                    model.role_duties,
                    model.reporting,
                    model.growth,
                    model.restrictive_clauses,
                    model.risks,
                    json.dumps(model.pending_confirmations, ensure_ascii=False),
                    model.received_date,
                    model.reply_deadline,
                    model.status,
                    model.analysis_summary,
                    model.notes,
                    now,
                    now,
                ),
            )
        else:
            resolved_id = offer_id or ""
            conn.execute(
                "UPDATE offers SET contract_entity = ?, source_type = ?, base_monthly = ?, fixed_months = ?, "
                "probation_monthly = ?, probation_months = ?, bonus_conservative = ?, bonus_neutral = ?, "
                "bonus_optimistic = ?, equity_text = ?, social_insurance = ?, location = ?, work_hours = ?, "
                "role_duties = ?, reporting = ?, growth = ?, restrictive_clauses = ?, risks = ?, "
                "pending_confirmations_json = ?, received_date = ?, reply_deadline = ?, status = ?, "
                "analysis_summary = ?, notes = ?, updated_at = ? WHERE offer_id = ?",
                (
                    model.contract_entity,
                    model.source_type,
                    model.base_monthly,
                    model.fixed_months,
                    model.probation_monthly,
                    model.probation_months,
                    model.bonus_conservative,
                    model.bonus_neutral,
                    model.bonus_optimistic,
                    model.equity_text,
                    model.social_insurance,
                    model.location,
                    model.work_hours,
                    model.role_duties,
                    model.reporting,
                    model.growth,
                    model.restrictive_clauses,
                    model.risks,
                    json.dumps(model.pending_confirmations, ensure_ascii=False),
                    model.received_date,
                    model.reply_deadline,
                    model.status,
                    model.analysis_summary,
                    model.notes,
                    now,
                    resolved_id,
                ),
            )
        _audit(conn, "offer", resolved_id, "create" if created else "update", "status: " + model.status)
        result: dict[str, Any] = {
            "offer_id": resolved_id,
            "application_id": model.application_id,
            "status": model.status,
            "created": created,
            "updated_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def get_offer(ws: Workspace, offer_id: str) -> dict[str, Any]:
    with ws.reader() as conn:
        row = conn.execute(
            "SELECT o.*, a.company, a.role FROM offers o "
            "JOIN applications a ON a.application_id = o.application_id WHERE o.offer_id = ?",
            (offer_id,),
        ).fetchone()
    if row is None:
        raise McpToolError(NOT_FOUND, "未找到该 Offer 记录。")
    return _offer_from_row(row)


def compare_offers(
    ws: Workspace,
    offer_ids: list[str] | None = None,
    application_id: str = "",
    include_analysis: bool = True,
) -> dict[str, Any]:
    """Side-by-side view of saved offers plus deterministic pre-tax arithmetic.

    No ranking, scoring or recommendation is produced: annual cash is simply
    ``base_monthly * fixed_months + bonus_<scenario>``; equity is never
    converted. Decision reasoning stays in each offer's ``analysis_summary``.
    """
    include_analysis = _as_bool(include_analysis, "include_analysis")
    base_sql = (
        "SELECT o.*, a.company, a.role FROM offers o "
        "JOIN applications a ON a.application_id = o.application_id "
    )
    with ws.reader() as conn:
        if offer_ids is not None:
            if not isinstance(offer_ids, list) or not all(isinstance(x, str) and x for x in offer_ids):
                raise McpToolError(VALIDATION_ERROR, "offer_ids 必须是非空的 offer_id 字符串数组。")
            ids = list(dict.fromkeys(offer_ids))
            if not ids:
                rows = []
            else:
                placeholders = ", ".join("?" for _ in ids)
                fetched = conn.execute(base_sql + f"WHERE o.offer_id IN ({placeholders})", ids).fetchall()
                by_id = {r["offer_id"]: r for r in fetched}
                missing = [i for i in ids if i not in by_id]
                if missing:
                    raise McpToolError(NOT_FOUND, "未找到以下 Offer 记录：" + ", ".join(missing[:10]))
                rows = [by_id[i] for i in ids]
        elif application_id:
            _require_application(conn, application_id)
            rows = conn.execute(base_sql + "WHERE o.application_id = ? ORDER BY o.created_at", (application_id,)).fetchall()
        else:
            rows = conn.execute(base_sql + "ORDER BY o.created_at DESC LIMIT 20").fetchall()
    entries: list[dict[str, Any]] = []
    keys = (
        "offer_id",
        "application_id",
        "company",
        "role",
        "contract_entity",
        "source_type",
        "status",
        "base_monthly",
        "fixed_months",
        "probation_monthly",
        "probation_months",
        "bonus_conservative",
        "bonus_neutral",
        "bonus_optimistic",
        "equity_text",
        "social_insurance",
        "location",
        "work_hours",
        "role_duties",
        "reporting",
        "growth",
        "restrictive_clauses",
        "risks",
        "pending_confirmations",
        "received_date",
        "reply_deadline",
        "updated_at",
        "analysis_summary",
    )
    for row in rows:
        record = _offer_from_row(row)
        base_monthly = record["base_monthly"]
        fixed_months = record["fixed_months"]
        fixed_annual = round(base_monthly * fixed_months, 2) if base_monthly is not None else None
        annual_cash = None
        if fixed_annual is not None:
            annual_cash = {
                "conservative": round(fixed_annual + record["bonus_conservative"], 2),
                "neutral": round(fixed_annual + record["bonus_neutral"], 2),
                "optimistic": round(fixed_annual + record["bonus_optimistic"], 2),
            }
        entry = {key: record.get(key) for key in keys}
        if not include_analysis:
            entry.pop("analysis_summary", None)
        entry["fixed_annual"] = fixed_annual
        entry["annual_cash"] = annual_cash
        missing: list[str] = []
        if base_monthly is None:
            missing.append("base_monthly")
        if not record["contract_entity"]:
            missing.append("contract_entity")
        if not record["reply_deadline"]:
            missing.append("reply_deadline")
        entry["missing_fields"] = missing
        entries.append(entry)
    return {
        "items": entries,
        "count": len(entries),
        "currency": "CNY",
        "tax_basis": "税前；固定年薪 = base_monthly × fixed_months，年度现金 = 固定年薪 + 对应情景浮动；未计税、未折算股权/期权",
        "disclaimer": "仅为确定性算术汇总，不构成决策建议；是否接受由用户决定，分析结论由 Skill/Host 写入 analysis_summary。",
    }


# ---------------------------------------------------------------------------
# risk records
# ---------------------------------------------------------------------------


def _risk_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def save_risk_record(
    ws: Workspace,
    target_type: str,
    target_id: str = "",
    signal: str = "",
    evidence: str = "",
    source_url: str = "",
    level: str = "未知",
    verification_status: str = "待核查",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    tool = "save_risk_record"
    model = _validate_model(
        RiskRecordIn,
        "风险记录字段校验失败：请检查 target_type、level、verification_status 与 signal。",
        target_type=target_type,
        target_id=target_id,
        signal=signal,
        evidence=evidence,
        source_url=source_url,
        level=level,
        verification_status=verification_status,
    )
    targets = {"job": ("jobs", "job_id"), "application": ("applications", "application_id"), "offer": ("offers", "offer_id")}
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        if model.target_type in targets:
            if not model.target_id:
                raise McpToolError(VALIDATION_ERROR, f"target_type={model.target_type} 时 target_id 必填。")
            table, column = targets[model.target_type]
            exists = conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (model.target_id,)).fetchone()
            if exists is None:
                raise McpToolError(NOT_FOUND, "关联对象不存在，无法记录风险信号。")
        risk_id = new_id("risk")
        now = utc_now()
        conn.execute(
            "INSERT INTO risk_records(risk_id, target_type, target_id, signal, evidence, source_url, level, "
            "verification_status, disposal_status, resolution, resolved_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, '未处理', '', '', ?, ?)",
            (
                risk_id,
                model.target_type,
                model.target_id,
                model.signal,
                model.evidence,
                model.source_url,
                model.level,
                model.verification_status,
                now,
                now,
            ),
        )
        _audit(conn, "risk_record", risk_id, "create", "%s | %s" % (model.target_type, one_line(model.signal, 60)))
        result: dict[str, Any] = {
            "risk_id": risk_id,
            "target_type": model.target_type,
            "target_id": model.target_id,
            "level": model.level,
            "verification_status": model.verification_status,
            "disposal_status": "未处理",
            "created_at": now,
            "idempotent_replay": False,
        }
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


def list_risk_records(
    ws: Workspace,
    target_type: str = "",
    target_id: str = "",
    level: str = "",
    verification_status: str = "",
    disposal_status: str = "",
    query: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    _check_filter(target_type, RISK_TARGET_TYPES, "target_type")
    _check_filter(level, RISK_LEVELS, "level")
    _check_filter(verification_status, RISK_VERIFICATION_STATUSES, "verification_status")
    _check_filter(disposal_status, RISK_DISPOSAL_STATUSES, "disposal_status")
    limit = _clamp_limit(limit, default=20, maximum=100)
    sql = "SELECT * FROM risk_records WHERE 1=1"
    params: list[Any] = []
    if target_type:
        sql += " AND target_type = ?"
        params.append(target_type)
    if target_id:
        sql += " AND target_id = ?"
        params.append(target_id)
    if level:
        sql += " AND level = ?"
        params.append(level)
    if verification_status:
        sql += " AND verification_status = ?"
        params.append(verification_status)
    if disposal_status:
        sql += " AND disposal_status = ?"
        params.append(disposal_status)
    if query:
        sql += " AND (signal LIKE ? OR evidence LIKE ? OR resolution LIKE ?)"
        like = "%" + query + "%"
        params.extend([like, like, like])
    sql += " ORDER BY created_at DESC, risk_id LIMIT ?"
    params.append(limit)
    with ws.reader() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"items": [_risk_from_row(r) for r in rows], "count": len(rows)}


def update_risk_resolution(
    ws: Workspace,
    risk_id: str,
    disposal_status: str | None = None,
    resolution: str | None = None,
    verification_status: str | None = None,
    resolved_at: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Record how the user handles a risk signal (never auto-labels fraud)."""
    tool = "update_risk_resolution"
    if disposal_status is None and resolution is None and verification_status is None and resolved_at is None:
        raise McpToolError(VALIDATION_ERROR, "至少提供 disposal_status、resolution、verification_status 或 resolved_at 之一。")
    if disposal_status is not None:
        _check_filter(disposal_status, RISK_DISPOSAL_STATUSES, "disposal_status")
    if verification_status is not None:
        _check_filter(verification_status, RISK_VERIFICATION_STATUSES, "verification_status")
    if resolution is not None and len(resolution) > MAX_TEXT:
        raise McpToolError(VALIDATION_ERROR, "resolution 超过长度上限。")
    if resolved_at is not None and len(resolved_at) > 40:
        raise McpToolError(VALIDATION_ERROR, "resolved_at 过长。")
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        existing = conn.execute("SELECT * FROM risk_records WHERE risk_id = ?", (risk_id,)).fetchone()
        if existing is None:
            raise McpToolError(NOT_FOUND, "未找到该风险记录。")
        new_disposal = existing["disposal_status"] if disposal_status is None else disposal_status
        new_verification = existing["verification_status"] if verification_status is None else verification_status
        new_resolution = existing["resolution"] if resolution is None else resolution
        new_resolved_at = existing["resolved_at"] if resolved_at is None else resolved_at
        if resolved_at is None:
            if new_disposal in ("已处置", "已忽略") and not existing["resolved_at"]:
                new_resolved_at = today_utc()
            elif new_disposal in ("未处理", "跟进中"):
                new_resolved_at = ""
        now = utc_now()
        conn.execute(
            "UPDATE risk_records SET disposal_status = ?, resolution = ?, verification_status = ?, resolved_at = ?, "
            "updated_at = ? WHERE risk_id = ?",
            (new_disposal, new_resolution, new_verification, new_resolved_at, now, risk_id),
        )
        _audit(conn, "risk_record", risk_id, "update_resolution", "disposal: %s, verification: %s" % (new_disposal, new_verification))
        row = conn.execute("SELECT * FROM risk_records WHERE risk_id = ?", (risk_id,)).fetchone()
        result: dict[str, Any] = {"risk": _risk_from_row(row), "idempotent_replay": False}
        _put_idempotent(conn, tool, idempotency_key, result)
        return result


# ---------------------------------------------------------------------------
# local search & workspace summary
# ---------------------------------------------------------------------------

_ESCAPE = " ESCAPE '\\'"

_SEARCH_SPECS: dict[str, dict[str, Any]] = {
    "evidence": {
        "select": "evidence_id AS id, title AS title, observed_at AS ts, title AS c1, detail AS c2, related_id AS c3, source_url AS c4",
        "from": "evidence",
        "where": "(title LIKE ?" + _ESCAPE + " OR detail LIKE ?" + _ESCAPE + " OR related_id LIKE ?" + _ESCAPE + " OR source_url LIKE ?" + _ESCAPE + ")",
        "order": "observed_at DESC, created_at DESC",
    },
    "jobs": {
        "select": "job_id AS id, company || ' · ' || title AS title, updated_at AS ts, company AS c1, title AS c2, jd_snapshot AS c3, notes AS c4",
        "from": "jobs",
        "where": "(company LIKE ?" + _ESCAPE + " OR title LIKE ?" + _ESCAPE + " OR jd_snapshot LIKE ?" + _ESCAPE + " OR notes LIKE ?" + _ESCAPE + ")",
        "order": "updated_at DESC",
    },
    "job_assessments": {
        "select": "assessment_id AS id, '匹配分析 · ' || verdict AS title, created_at AS ts, verdict AS c1, summary AS c2, gaps_json AS c3, matched_evidence_json AS c4",
        "from": "job_assessments",
        "where": "(verdict LIKE ?" + _ESCAPE + " OR summary LIKE ?" + _ESCAPE + " OR gaps_json LIKE ?" + _ESCAPE + " OR matched_evidence_json LIKE ?" + _ESCAPE + ")",
        "order": "created_at DESC",
    },
    "resume_versions": {
        "select": "resume_id AS id, title || ' v' || version AS title, created_at AS ts, title AS c1, summary AS c2, content AS c3, '' AS c4",
        "from": "resume_versions",
        "where": "(title LIKE ?" + _ESCAPE + " OR summary LIKE ?" + _ESCAPE + " OR content LIKE ?" + _ESCAPE + " OR '' LIKE ?" + _ESCAPE + ")",
        "order": "created_at DESC",
    },
    "applications": {
        "select": "application_id AS id, company || ' · ' || role AS title, updated_at AS ts, company AS c1, role AS c2, notes AS c3, next_action AS c4",
        "from": "applications",
        "where": "(company LIKE ?" + _ESCAPE + " OR role LIKE ?" + _ESCAPE + " OR notes LIKE ?" + _ESCAPE + " OR next_action LIKE ?" + _ESCAPE + ")",
        "order": "updated_at DESC",
    },
    "interview_sessions": {
        "select": "session_id AS id, round AS title, updated_at AS ts, round AS c1, interviewer AS c2, notes AS c3, questions_json AS c4",
        "from": "interview_sessions",
        "where": "(round LIKE ?" + _ESCAPE + " OR interviewer LIKE ?" + _ESCAPE + " OR notes LIKE ?" + _ESCAPE + " OR questions_json LIKE ?" + _ESCAPE + ")",
        "order": "updated_at DESC",
    },
    "interview_reviews": {
        "select": "review_id AS id, '面试复盘' AS title, updated_at AS ts, summary AS c1, strengths_json AS c2, knowledge_gaps_json AS c3, next_actions_json AS c4",
        "from": "interview_reviews",
        "where": "(summary LIKE ?" + _ESCAPE + " OR strengths_json LIKE ?" + _ESCAPE + " OR knowledge_gaps_json LIKE ?" + _ESCAPE + " OR next_actions_json LIKE ?" + _ESCAPE + ")",
        "order": "updated_at DESC",
    },
    "assignments": {
        "select": "task_id AS id, title AS title, updated_at AS ts, title AS c1, requirements AS c2, rules AS c3, notes AS c4",
        "from": "assignments",
        "where": "(title LIKE ?" + _ESCAPE + " OR requirements LIKE ?" + _ESCAPE + " OR rules LIKE ?" + _ESCAPE + " OR notes LIKE ?" + _ESCAPE + ")",
        "order": "updated_at DESC",
    },
    "offers": {
        "select": "offer_id AS id, 'Offer · ' || COALESCE(NULLIF(contract_entity, ''), offer_id) AS title, updated_at AS ts, contract_entity AS c1, analysis_summary AS c2, risks AS c3, notes AS c4",
        "from": "offers",
        "where": "(contract_entity LIKE ?" + _ESCAPE + " OR analysis_summary LIKE ?" + _ESCAPE + " OR risks LIKE ?" + _ESCAPE + " OR notes LIKE ?" + _ESCAPE + ")",
        "order": "updated_at DESC",
    },
    "risk_records": {
        "select": "risk_id AS id, '风险 · ' || substr(signal, 1, 40) AS title, updated_at AS ts, signal AS c1, evidence AS c2, resolution AS c3, target_id AS c4",
        "from": "risk_records",
        "where": "(signal LIKE ?" + _ESCAPE + " OR evidence LIKE ?" + _ESCAPE + " OR resolution LIKE ?" + _ESCAPE + " OR target_id LIKE ?" + _ESCAPE + ")",
        "order": "updated_at DESC",
    },
}


def _like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + escaped + "%"


def _snippet(text: str, term: str, limit: int = 100) -> str:
    collapsed = " ".join(str(text or "").split())
    if not collapsed:
        return ""
    idx = collapsed.lower().find(term.lower())
    if idx < 0:
        return collapsed[:limit] + ("…" if len(collapsed) > limit else "")
    start = max(0, idx - 30)
    piece = collapsed[start : start + limit]
    prefix = "…" if start > 0 else ""
    suffix = "…" if start + limit < len(collapsed) else ""
    return prefix + piece + suffix


def search_workspace(
    ws: Workspace,
    query: str,
    object_types: list[str] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Keyword search across local records; returns short snippets, never full text."""
    if not isinstance(query, str) or not query.strip():
        raise McpToolError(VALIDATION_ERROR, "query 不能为空。")
    term = query.strip()
    if len(term) > 100:
        raise McpToolError(VALIDATION_ERROR, "query 过长（最多 100 字符）。")
    if object_types is None or (isinstance(object_types, list) and not object_types):
        types: list[str] = list(SEARCH_OBJECT_TYPES)
    elif isinstance(object_types, list) and all(isinstance(t, str) for t in object_types):
        unknown = [t for t in object_types if t not in SEARCH_OBJECT_TYPES]
        if unknown:
            raise McpToolError(VALIDATION_ERROR, "未知的检索类型：" + ", ".join(unknown))
        types = list(dict.fromkeys(object_types))
    else:
        raise McpToolError(VALIDATION_ERROR, "object_types 必须是字符串数组。")
    limit = _clamp_limit(limit, default=20, maximum=100)
    pattern = _like_pattern(term)
    term_lower = term.lower()
    entries: list[tuple[int, str, dict[str, Any]]] = []
    with ws.reader() as conn:
        for otype in types:
            spec = _SEARCH_SPECS[otype]
            sql = "SELECT %s FROM %s WHERE %s ORDER BY %s LIMIT ?" % (spec["select"], spec["from"], spec["where"], spec["order"])
            rows = conn.execute(sql, [pattern, pattern, pattern, pattern, limit]).fetchall()
            for row in rows:
                cols = [row["c1"], row["c2"], row["c3"], row["c4"]]
                source = next((c for c in cols if c and term_lower in str(c).lower()), "")
                if not source:
                    source = next((c for c in cols if c), "")
                title = row["title"] or row["id"]
                rank = 0 if term_lower in str(title).lower() else 1
                entries.append(
                    (
                        rank,
                        row["ts"] or "",
                        {
                            "object_type": otype,
                            "object_id": row["id"],
                            "title": title,
                            "snippet": _snippet(source, term, 100),
                        },
                    )
                )
    entries.sort(key=lambda e: e[1], reverse=True)
    entries.sort(key=lambda e: e[0])
    items = [e[2] for e in entries[:limit]]
    return {"query": term, "object_types": types, "items": items, "count": len(items)}


def get_workspace_summary(ws: Workspace, days: int = 7) -> dict[str, Any]:
    """Aggregate counts plus due follow-ups, interviews, assignments, offers and open risks."""
    if isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > 90:
        raise McpToolError(VALIDATION_ERROR, "days 必须是 1-90 的整数。")
    today = today_utc()
    horizon = (date.fromisoformat(today) + timedelta(days=days)).isoformat()
    tables = (
        "evidence",
        "jobs",
        "job_assessments",
        "resume_versions",
        "applications",
        "interview_sessions",
        "interview_reviews",
        "assignments",
        "offers",
        "risk_records",
    )
    with ws.reader() as conn:
        counts = {
            table: int(conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])
            for table in tables
        }
        by_status = [
            {"status": r["status"], "count": int(r["c"])}
            for r in conn.execute(
                "SELECT status, COUNT(*) AS c FROM applications GROUP BY status ORDER BY c DESC, status"
            ).fetchall()
        ]
        follow_rows = conn.execute(
            "SELECT application_id, company, role, status, next_follow_up_date, next_action FROM applications "
            "WHERE next_follow_up_date != '' AND next_follow_up_date <= ? "
            "AND status NOT IN ('已拒绝', '已关闭', '用户放弃') ORDER BY next_follow_up_date LIMIT 20",
            (horizon,),
        ).fetchall()
        follow_ups = [dict(r, overdue=(r["next_follow_up_date"] < today)) for r in follow_rows]

        upcoming_rows = conn.execute(
            "SELECT s.session_id, s.application_id, a.company, a.role, s.round, s.scheduled_date, "
            "s.interview_format, s.status, CASE WHEN r.review_id IS NULL THEN 0 ELSE 1 END AS has_review "
            "FROM interview_sessions s JOIN applications a ON a.application_id = s.application_id "
            "LEFT JOIN interview_reviews r ON r.session_id = s.session_id "
            "WHERE s.status = '准备中' AND s.scheduled_date != '' AND s.scheduled_date <= ? "
            "ORDER BY s.scheduled_date LIMIT 20",
            (horizon,),
        ).fetchall()
        upcoming_interviews = [dict(r) for r in upcoming_rows]

        awaiting_rows = conn.execute(
            "SELECT s.session_id, s.application_id, a.company, a.role, s.round, s.scheduled_date "
            "FROM interview_sessions s JOIN applications a ON a.application_id = s.application_id "
            "LEFT JOIN interview_reviews r ON r.session_id = s.session_id "
            "WHERE s.status = '已完成' AND r.review_id IS NULL "
            "ORDER BY s.scheduled_date DESC, s.updated_at DESC LIMIT 10"
        ).fetchall()
        awaiting_review = [dict(r) for r in awaiting_rows]

        assignment_rows = conn.execute(
            "SELECT t.task_id, t.application_id, a.company, a.role, t.title, t.status, t.deadline "
            "FROM assignments t JOIN applications a ON a.application_id = t.application_id "
            "WHERE t.status IN ('已接受', '进行中') AND t.deadline != '' AND t.deadline <= ? "
            "ORDER BY t.deadline LIMIT 20",
            (horizon,),
        ).fetchall()
        assignments_due = [dict(r) for r in assignment_rows]

        offer_rows = conn.execute(
            "SELECT o.offer_id, o.application_id, a.company, a.role, o.status, o.reply_deadline, "
            "o.base_monthly, o.fixed_months FROM offers o JOIN applications a ON a.application_id = o.application_id "
            "WHERE o.status IN ('已收到', '考虑中') "
            "ORDER BY (o.reply_deadline = ''), o.reply_deadline, o.updated_at DESC LIMIT 20"
        ).fetchall()
        offers_pending = [
            dict(r, reply_overdue=bool(r["reply_deadline"] and r["reply_deadline"] < today))
            for r in offer_rows
        ]

        risk_rows = conn.execute(
            "SELECT risk_id, target_type, target_id, level, verification_status, disposal_status, signal, created_at "
            "FROM risk_records WHERE disposal_status IN ('未处理', '跟进中') "
            "ORDER BY CASE level WHEN '高' THEN 0 WHEN '中' THEN 1 WHEN '低' THEN 2 ELSE 3 END, created_at DESC LIMIT 10"
        ).fetchall()
        open_risks = [dict(r) for r in risk_rows]
        open_risk_count = int(
            conn.execute(
                "SELECT COUNT(*) AS c FROM risk_records WHERE disposal_status IN ('未处理', '跟进中')"
            ).fetchone()["c"]
        )
    return {
        "generated_at": utc_now(),
        "today": today,
        "window_days": days,
        "counts": counts,
        "applications_by_status": by_status,
        "follow_ups_due": follow_ups,
        "upcoming_interviews": upcoming_interviews,
        "interviews_awaiting_review": awaiting_review,
        "assignments_due": assignments_due,
        "offers_pending": offers_pending,
        "open_risks": open_risks,
        "open_risk_count": open_risk_count,
    }


# ---------------------------------------------------------------------------
# import / export (Markdown profile + CSV tracker)
# ---------------------------------------------------------------------------


def export_candidate_profile(ws: Workspace) -> dict[str, Any]:
    data = get_candidate_profile(ws)["profile"]
    profile = CandidateProfile.model_validate(data)
    markdown = render_profile_markdown(profile)
    ws.exports_dir.mkdir(parents=True, exist_ok=True)
    target = ws.exports_dir / "candidate-profile.md"
    target.write_text(markdown, encoding="utf-8")
    return {
        "path": "exports/candidate-profile.md",
        "bytes": len(markdown.encode("utf-8")),
        "content": markdown,
    }


def import_candidate_profile(
    ws: Workspace,
    content: str = "",
    path: str = "",
    dry_run: bool = True,
    note: str = "",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    ws.require_initialized()
    if not content:
        rel = path or "imports/candidate-profile.md"
        source = ws.resolve_workspace_file(rel)
        content = source.read_text(encoding="utf-8-sig")
    parsed = parse_profile_markdown(content)
    current_data = get_candidate_profile(ws)["profile"]
    current = CandidateProfile.model_validate(current_data)
    diff = diff_profiles(current, parsed)
    would_change = bool(diff["added_fields"] or diff["changed_fields"])
    if dry_run:
        return {
            "dry_run": True,
            "parse_ok": True,
            "would_change": would_change,
            "diff": diff,
            "current_version": get_candidate_profile(ws)["version"],
        }
    if not would_change:
        return {
            "dry_run": False,
            "changed": False,
            "version": get_candidate_profile(ws)["version"],
            "diff": diff,
        }
    result = update_candidate_profile(
        ws,
        parsed.model_dump(),
        note=note or "imported from candidate-profile.md",
        idempotency_key=idempotency_key,
    )
    return {
        "dry_run": False,
        "changed": True,
        "version": result["version"],
        "diff": diff,
    }


def export_application_tracker(ws: Workspace) -> dict[str, Any]:
    with ws.reader() as conn:
        rows = conn.execute(
            "SELECT %s FROM applications ORDER BY created_at, application_id" % ", ".join(TRACKER_COLUMNS)
        ).fetchall()
    csv_text = render_tracker_csv([dict(r) for r in rows])
    ws.exports_dir.mkdir(parents=True, exist_ok=True)
    target = ws.exports_dir / "application-tracker.csv"
    target.write_text(csv_text, encoding="utf-8")
    return {
        "path": "exports/application-tracker.csv",
        "row_count": len(rows),
        "bytes": len(csv_text.encode("utf-8")),
        "content": csv_text,
    }


def _row_key(company: str, role: str) -> tuple[str, str]:
    return (company.strip().lower(), role.strip().lower())


def import_application_tracker(
    ws: Workspace,
    content: str = "",
    path: str = "",
    dry_run: bool = True,
    on_conflict: str = "skip",
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    ws.require_initialized()
    if on_conflict not in ("skip", "update"):
        raise McpToolError(VALIDATION_ERROR, "on_conflict 只支持 skip 或 update。")
    if not content:
        rel = path or "imports/application-tracker.csv"
        source = ws.resolve_workspace_file(rel)
        content = source.read_text(encoding="utf-8-sig")
    rows = parse_tracker_csv(content)

    tool = "import_application_tracker"
    with ws.writer() as conn:
        cached = _get_idempotent(conn, tool, idempotency_key)
        if cached is not None:
            cached["idempotent_replay"] = True
            return cached
        existing_rows = conn.execute(
            "SELECT application_id, %s FROM applications" % ", ".join(TRACKER_COLUMNS)
        ).fetchall()
        index: dict[tuple[str, str], dict[str, Any]] = {}
        for r in existing_rows:
            d = dict(r)
            index.setdefault(_row_key(d["company"], d["role"]), d)

        new_rows: list[dict[str, str]] = []
        unchanged = 0
        conflicts: list[dict[str, Any]] = []
        updates: list[tuple[dict[str, str], dict[str, Any]]] = []
        for row in rows:
            key = _row_key(row["company"], row["role"])
            if key not in index:
                new_rows.append(row)
                continue
            old = index[key]
            diff_cols = [c for c in TRACKER_COLUMNS if str(old.get(c, "") or "") != str(row.get(c, "") or "")]
            # last_update/status timestamps are not meaningful differences on their own.
            meaningful = [c for c in diff_cols if c != "last_update"]
            if not meaningful:
                unchanged += 1
            else:
                conflicts.append({"company": row["company"], "role": row["role"], "diff_fields": diff_cols})
                if on_conflict == "update":
                    updates.append((row, old))

        summary: dict[str, Any] = {
            "total_rows": len(rows),
            "new_count": len(new_rows),
            "unchanged_count": unchanged,
            "conflict_count": len(conflicts),
            "conflicts": conflicts[:20],
        }
        if dry_run:
            summary["dry_run"] = True
            summary["sample_new"] = [{"company": r["company"], "role": r["role"]} for r in new_rows[:20]]
            return summary

        now = utc_now()
        created_ids: list[str] = []
        for row in new_rows:
            app_id = new_id("app")
            values = {c: row.get(c, "") for c in TRACKER_COLUMNS}
            if not values["status"]:
                values["status"] = "待投递"
            values["last_update"] = now
            conn.execute(
                "INSERT INTO applications(application_id, company, role, location, source_url, posted_date, "
                "salary_range, salary_basis, match_level, risk_level, applied_date, status, contact, interview_round, "
                "last_update, next_action, next_follow_up_date, notes, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    app_id,
                    values["company"],
                    values["role"],
                    values["location"],
                    values["source_url"],
                    values["posted_date"],
                    values["salary_range"],
                    values["salary_basis"],
                    values["match_level"],
                    values["risk_level"],
                    values["applied_date"],
                    values["status"],
                    values["contact"],
                    values["interview_round"],
                    values["last_update"],
                    values["next_action"],
                    values["next_follow_up_date"],
                    values["notes"],
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO application_events(event_id, application_id, event_type, occurred_at, note, source, created_at) "
                "VALUES (?, ?, 'created', ?, 'imported from application-tracker.csv', 'import', ?)",
                (new_id("evt"), app_id, now, now),
            )
            created_ids.append(app_id)

        updated_count = 0
        for row, old in updates:
            assignments = ", ".join(f"{c} = ?" for c in TRACKER_COLUMNS if c != "last_update")
            params = [row.get(c, "") for c in TRACKER_COLUMNS if c != "last_update"] + [now, now, old["application_id"]]
            conn.execute(
                f"UPDATE applications SET {assignments}, last_update = ?, updated_at = ? WHERE application_id = ?",
                params,
            )
            conn.execute(
                "INSERT INTO application_events(event_id, application_id, event_type, occurred_at, note, source, created_at) "
                "VALUES (?, ?, 'updated', ?, 'updated from application-tracker.csv', 'import', ?)",
                (new_id("evt"), old["application_id"], now, now),
            )
            updated_count += 1

        _audit(
            conn,
            "application_tracker",
            "import",
            "import",
            "new=%d updated=%d conflicts=%d unchanged=%d" % (len(new_rows), updated_count, len(conflicts), unchanged),
        )
        summary.update(
            {
                "dry_run": False,
                "created_count": len(created_ids),
                "created_application_ids": created_ids,
                "updated_count": updated_count,
                "skipped_conflicts": len(conflicts) if on_conflict == "skip" else 0,
            }
        )
        _put_idempotent(conn, tool, idempotency_key, summary)
        return summary


def _clamp_limit(value: int, default: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise McpToolError(VALIDATION_ERROR, "limit 必须是整数。") from exc
    if number <= 0:
        return default
    return min(number, maximum)
