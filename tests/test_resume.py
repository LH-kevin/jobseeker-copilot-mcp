from __future__ import annotations

import hashlib

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError

RESUME_TEXT = "# 示例候选人\n\n## 项目经验\n- 工单知识库 RAG：300 题 Recall@5 0.91\n"


def _save(ws, **overrides):
    params = dict(
        title="A 版 · AI 应用与 Agent",
        content=RESUME_TEXT,
        summary="AI 应用与 Agent 定向版",
        linked_experiences=["工单知识库 RAG"],
        confirmed_by_user=True,
    )
    params.update(overrides)
    return services.save_resume_version(ws, **params)


def test_save_requires_user_confirmation(ws):
    with pytest.raises(McpToolError) as exc:
        _save(ws, confirmed_by_user=False)
    assert exc.value.code == "VALIDATION_ERROR"
    assert services.list_resume_versions(ws)["count"] == 0


def test_save_requires_real_boolean(ws):
    with pytest.raises(McpToolError) as exc:
        _save(ws, confirmed_by_user="true")
    assert exc.value.code == "VALIDATION_ERROR"


def test_save_writes_snapshot_and_hides_content_by_default(ws):
    saved = _save(ws, note="首版")
    assert saved["version"] == 1 and saved["idempotent_replay"] is False
    assert saved["sha256"] == hashlib.sha256(RESUME_TEXT.encode("utf-8")).hexdigest()
    artifact = ws.path / saved["artifact_path"]
    assert saved["artifact_path"].startswith("artifacts/resumes/")
    assert artifact.read_text(encoding="utf-8") == RESUME_TEXT
    assert "content" not in saved

    listed = services.list_resume_versions(ws)
    assert listed["count"] == 1
    item = listed["items"][0]
    assert item["resume_id"] == saved["resume_id"] and "content" not in item

    meta = services.get_resume_version(ws, saved["resume_id"])
    assert "content" not in meta and meta["has_content"] is True
    assert meta["linked_experiences"] == ["工单知识库 RAG"]

    full = services.get_resume_version(ws, saved["resume_id"], include_content=True)
    assert full["content"] == RESUME_TEXT


def test_versions_increment_per_title_and_job(ws):
    first = _save(ws)
    second = _save(ws, content=RESUME_TEXT + "补充一行\n")
    assert (first["version"], second["version"]) == (1, 2)
    assert first["resume_id"] != second["resume_id"]
    # Earlier snapshot is untouched (append-only).
    assert (ws.path / first["artifact_path"]).read_text(encoding="utf-8") == RESUME_TEXT
    assert services.get_resume_version(ws, first["resume_id"], include_content=True)["content"] == RESUME_TEXT

    job_id = services.save_job(ws, company="示例科技", title="Agent 工程师")["job_id"]
    for_job = _save(ws, title="A 版 · AI 应用与 Agent", job_id=job_id)
    assert for_job["version"] == 1
    assert _save(ws, title="B 版 · 文档自动化")["version"] == 1


def test_idempotent_replay(ws):
    first = _save(ws, idempotency_key="resume-1")
    second = _save(ws, idempotency_key="resume-1")
    assert second["idempotent_replay"] is True
    assert second["resume_id"] == first["resume_id"]
    assert services.list_resume_versions(ws)["count"] == 1


def test_links_validated_against_jobs_and_evidence(ws):
    with pytest.raises(McpToolError) as exc:
        _save(ws, job_id="job_missing")
    assert exc.value.code == "NOT_FOUND"

    with pytest.raises(McpToolError) as exc:
        _save(ws, linked_evidence_ids=["ev_missing"])
    assert exc.value.code == "VALIDATION_ERROR"

    ev = services.add_evidence(ws, title="300 题评测集 Recall@5 0.91")["evidence_id"]
    job_id = services.save_job(ws, company="示例科技", title="Agent 工程师")["job_id"]
    saved = _save(ws, job_id=job_id, linked_evidence_ids=[ev, ev])
    meta = services.get_resume_version(ws, saved["resume_id"])
    assert meta["job_id"] == job_id
    assert meta["linked_evidence_ids"] == [ev]
    by_job = services.list_resume_versions(ws, job_id=job_id)
    assert by_job["count"] == 1


def test_rejects_bad_fields(ws):
    with pytest.raises(McpToolError) as exc:
        _save(ws, title="   ")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        _save(ws, content="  \n ")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        _save(ws, content_format="pdf")
    assert exc.value.code == "VALIDATION_ERROR"


def test_export_resume_writes_stable_file(ws):
    saved = _save(ws)
    exported = services.export_resume(ws, saved["resume_id"])
    target = ws.path / exported["path"]
    assert exported["path"] == f"exports/resumes/{saved['resume_id']}.md"
    assert target.read_text(encoding="utf-8") == RESUME_TEXT
    assert exported["bytes"] == len(RESUME_TEXT.encode("utf-8"))
    assert exported["sha256"] == saved["sha256"]
    assert "content" not in exported

    with_content = services.export_resume(ws, saved["resume_id"], include_content=True)
    assert with_content["content"] == RESUME_TEXT

    with pytest.raises(McpToolError) as exc:
        services.export_resume(ws, "res_missing")
    assert exc.value.code == "NOT_FOUND"


def test_application_can_link_resume_version(ws):
    saved = _save(ws)
    created = services.create_application(ws, company="示例科技", role="Agent 工程师", resume_id=saved["resume_id"])
    apps = services.list_applications(ws)["items"]
    assert apps[0]["resume_id"] == saved["resume_id"]

    with pytest.raises(McpToolError) as exc:
        services.create_application(ws, company="A", role="B", resume_id="res_missing")
    assert exc.value.code == "NOT_FOUND"

    updated = services.update_application(ws, created["application_id"], {"resume_id": ""})
    assert updated["application"]["resume_id"] is None

    with pytest.raises(McpToolError) as exc:
        services.update_application(ws, created["application_id"], {"resume_id": "res_missing"})
    assert exc.value.code == "NOT_FOUND"


def test_resume_audit_and_status_count(ws):
    saved = _save(ws)
    status = ws.status()
    assert status["counts"]["resume_versions"] == 1
    with ws.reader() as conn:
        rows = conn.execute("SELECT * FROM audit_events WHERE object_id = ?", (saved["resume_id"],)).fetchall()
    assert len(rows) == 1 and rows[0]["object_type"] == "resume"


def test_v1_workspace_migrates_to_latest_in_place(tmp_path):
    from jobseeker_mcp import db
    from jobseeker_mcp.workspace import Workspace

    path = tmp_path / "legacy"
    (path / "database").mkdir(parents=True)
    conn = db.connect(path / "database" / "jobseeker.sqlite3")
    try:
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        for statement in db._split_statements(db.MIGRATIONS[0][1]):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (1, datetime('now'))")
        conn.execute(
            "INSERT INTO applications(application_id, company, role, last_update, created_at, updated_at) "
            "VALUES ('app_legacy', '旧公司', '旧岗位', '2026-12-01', '2026-12-01', '2026-12-01')"
        )
    finally:
        conn.close()

    ws = Workspace(path)
    status = ws.initialize()
    assert status["schema_version"] == 3 and status["created"] is False
    apps = services.list_applications(ws)["items"]
    assert len(apps) == 1
    assert apps[0]["company"] == "旧公司" and apps[0]["resume_id"] is None
    assert services.list_resume_versions(ws)["count"] == 0
