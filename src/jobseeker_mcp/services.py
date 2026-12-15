"""Domain services behind every MCP tool.

All functions take a Workspace. Reads open a short-lived connection; writes
wrap the mutation and its audit/idempotency records in one IMMEDIATE
transaction so a retried request cannot create duplicates and a failed
request leaves nothing behind.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .errors import CONFLICT, NOT_FOUND, VALIDATION_ERROR, McpToolError
from .profile_md import diff_profiles, parse_profile_markdown, render_profile_markdown
from .schemas import (
    APPLICATION_FIELDS,
    APPLICATION_SUMMARY_FIELDS,
    CandidateProfile,
    EvidenceIn,
    JobAssessmentIn,
    JobIn,
    apply_profile_patch,
    validate_application_patch,
)
from .tracker_csv import TRACKER_COLUMNS, parse_tracker_csv, render_tracker_csv
from .util import new_id, one_line, today_utc, utc_now
from .workspace import Workspace

PROFILE_SECTIONS = ("targets", "experience", "skills", "preferences", "status", "pending_verifications")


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
        application_id = new_id("app")
        now = utc_now()
        conn.execute(
            "INSERT INTO applications(application_id, job_id, company, role, location, source_url, posted_date, "
            "salary_range, salary_basis, match_level, risk_level, applied_date, status, contact, interview_round, "
            "last_update, next_action, next_follow_up_date, notes, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                application_id,
                job_id or None,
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
