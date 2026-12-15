from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError


def _sample_job(ws):
    return services.save_job(
        ws,
        company="示例科技",
        title="Agent 工程师",
        location="上海",
        source_url="https://example.com/job/1",
        posted_date="2026-12-10",
        salary_text="25-35K · 14 薪",
        risk_level="低",
    )["job_id"]


def test_create_application_fills_from_job(ws):
    job_id = _sample_job(ws)
    created = services.create_application(ws, company="示例科技", role="Agent 工程师", job_id=job_id)
    apps = services.list_applications(ws)["items"]
    assert len(apps) == 1
    assert apps[0]["application_id"] == created["application_id"]

    from jobseeker_mcp.services import get_job  # noqa: F401  (import check only)

    # Create fills empty fields from the linked job.
    with ws.reader() as conn:
        row = conn.execute("SELECT * FROM applications WHERE application_id = ?", (created["application_id"],)).fetchone()
    assert row["location"] == "上海"
    assert row["salary_range"] == "25-35K · 14 薪"
    assert row["source_url"] == "https://example.com/job/1"


def test_create_application_requires_existing_job(ws):
    with pytest.raises(McpToolError) as exc:
        services.create_application(ws, company="A", role="B", job_id="job_missing")
    assert exc.value.code == "NOT_FOUND"


def test_create_application_idempotency(ws):
    first = services.create_application(ws, company="A", role="B", idempotency_key="app-1")
    second = services.create_application(ws, company="A", role="B", idempotency_key="app-1")
    assert first["application_id"] == second["application_id"]
    assert second["idempotent_replay"] is True
    assert len(services.list_applications(ws)["items"]) == 1


def test_update_application_and_events(ws):
    app_id = services.create_application(ws, company="A", role="B")["application_id"]
    updated = services.update_application(
        ws,
        app_id,
        {"status": "已投递", "applied_date": "2026-12-15", "next_action": "等 HR 回复"},
    )
    assert updated["application"]["status"] == "已投递"
    assert updated["application"]["applied_date"] == "2026-12-15"

    services.record_application_event(ws, app_id, "hr_reply", note="约面", source="boss")
    events = services.list_application_events(ws, app_id)["items"]
    types = [e["event_type"] for e in events]
    assert "created" in types and "updated" in types and "hr_reply" in types

    found = services.list_applications(ws, status="已投递")
    assert found["count"] == 1


def test_update_application_rejects_unknown_fields(ws):
    app_id = services.create_application(ws, company="A", role="B")["application_id"]
    with pytest.raises(McpToolError) as exc:
        services.update_application(ws, app_id, {"application_id": "hack"})
    assert exc.value.code == "VALIDATION_ERROR"


def test_audit_events_written(ws):
    app_id = services.create_application(ws, company="A", role="B")["application_id"]
    with ws.reader() as conn:
        rows = conn.execute("SELECT * FROM audit_events WHERE object_id = ?", (app_id,)).fetchall()
    assert len(rows) >= 1
    assert rows[0]["action"] == "create"
