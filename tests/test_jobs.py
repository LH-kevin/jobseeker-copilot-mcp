from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError


def test_save_update_and_search_job(ws):
    created = services.save_job(
        ws,
        company="示例科技",
        title="Agent 工程师",
        location="上海",
        source_url="https://example.com/jobs/1",
        salary_text="25-35K · 14 薪",
        jd_text="负责 RAG 与 Agent 工具层",
        verification_status="待核验",
    )
    job_id = created["job_id"]
    assert created["created"] is True

    updated = services.save_job(ws, company="示例科技", title="Agent 工程师", location="上海", risk_level="低", job_id=job_id)
    assert updated["created"] is False
    job = services.get_job(ws, job_id)
    assert job["risk_level"] == "低"
    assert job["jd_snapshot"] == "负责 RAG 与 Agent 工具层"
    assert job["salary_text"] == "25-35K · 14 薪"

    found = services.search_saved_jobs(ws, query="示例")
    assert found["count"] == 1
    assert "jd_snapshot" not in found["items"][0]

    by_risk = services.search_saved_jobs(ws, risk_level="低")
    assert by_risk["count"] == 1


def test_save_job_validation(ws):
    with pytest.raises(McpToolError) as exc:
        services.save_job(ws, company="A", title="B", risk_level="极高")
    assert exc.value.code == "VALIDATION_ERROR"


def test_job_assessment_roundtrip(ws):
    job_id = services.save_job(ws, company="示例科技", title="AI 应用工程师")["job_id"]
    saved = services.save_job_assessment(
        ws,
        job_id=job_id,
        verdict="强匹配",
        summary="RAG 评测与投递链路高度对应",
        matched_evidence=["457 题评测", "2200 用例"],
        gaps=["无灰度发布经验"],
        risks=["公司主体较新"],
        next_steps=["先问 HC 与资金来源"],
    )
    assessment = services.get_job_assessment(ws, saved["assessment_id"])
    assert assessment["verdict"] == "强匹配"
    assert assessment["gaps"] == ["无灰度发布经验"]
    assert assessment["matched_evidence"][0] == "457 题评测"


def test_assessment_requires_existing_job(ws):
    with pytest.raises(McpToolError) as exc:
        services.save_job_assessment(ws, job_id="job_missing", verdict="信息不足", summary="x")
    assert exc.value.code == "NOT_FOUND"
