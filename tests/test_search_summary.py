from __future__ import annotations

from datetime import date, timedelta

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError
from jobseeker_mcp.util import today_utc


def _d(offset: int) -> str:
    return (date.fromisoformat(today_utc()) + timedelta(days=offset)).isoformat()


def _seed(ws):
    ev = services.add_evidence(
        ws, title="工单知识库 RAG 评测集 300 题", detail="Recall@5 0.91，覆盖率 100% 通过"
    )
    job = services.save_job(ws, company="示例科技", title="Agent 工程师", jd_text="负责 RAG 与 Agent 工具层")
    services.save_job_assessment(ws, job["job_id"], "强匹配", "检索与评测证据充分")
    services.save_resume_version(
        ws,
        "A 版 · Agent",
        "简历正文：负责 RAG 检索链路",
        confirmed_by_user=True,
        linked_evidence_ids=[ev["evidence_id"]],
    )
    app_due = services.create_application(
        ws,
        company="示例科技",
        role="Agent 工程师",
        job_id=job["job_id"],
        status="已投递",
        next_action="问 HR 进度",
        next_follow_up_date=_d(-1),
    )["application_id"]
    app_far = services.create_application(
        ws, company="远公司", role="外包", status="已投递", next_follow_up_date=_d(30)
    )["application_id"]
    services.create_application(
        ws, company="关闭公司", role="岗位", status="已拒绝", next_follow_up_date=_d(0)
    )
    sid_up = services.save_interview_session(
        ws, app_due, "一面", scheduled_date=_d(2), interviewer="张工"
    )["session_id"]
    sid_done = services.save_interview_session(
        ws, app_due, "二面", scheduled_date=_d(-2), status="已完成"
    )["session_id"]
    services.save_interview_review(ws, sid_up, summary="一面复盘", knowledge_gaps=["缺灰度"])
    task_due = services.save_assignment(ws, app_due, "RAG 小作业", deadline=_d(1), status="进行中")["task_id"]
    services.save_assignment(ws, app_due, "已放弃的作业", deadline=_d(1), status="已放弃")
    offer_id = services.save_offer(ws, app_due, base_monthly=30000, reply_deadline=_d(-1), status="考虑中")["offer_id"]
    services.save_offer(ws, app_far, base_monthly=20000, status="已拒绝", reply_deadline=_d(-1))
    risk_high = services.save_risk_record(ws, "job", job["job_id"], "高风险的收费信号", level="高")["risk_id"]
    risk_low = services.save_risk_record(ws, "company", "某公司", "低风险的匿名差评", level="低")["risk_id"]
    services.update_risk_resolution(ws, risk_low, disposal_status="已处置", resolution="已核实为不实")
    return {
        "job": job["job_id"],
        "app_due": app_due,
        "sid_up": sid_up,
        "sid_done": sid_done,
        "task_due": task_due,
        "offer_id": offer_id,
        "risk_high": risk_high,
    }


def test_workspace_summary_aggregates_and_windows(ws):
    ids = _seed(ws)
    summary = services.get_workspace_summary(ws, days=7)
    assert summary["window_days"] == 7 and summary["today"] == today_utc()
    assert summary["counts"] == {
        "evidence": 1,
        "jobs": 1,
        "job_assessments": 1,
        "resume_versions": 1,
        "applications": 3,
        "interview_sessions": 2,
        "interview_reviews": 1,
        "assignments": 2,
        "offers": 2,
        "risk_records": 2,
    }
    assert {s["status"]: s["count"] for s in summary["applications_by_status"]} == {"已投递": 2, "已拒绝": 1}

    follow = summary["follow_ups_due"]
    assert len(follow) == 1
    assert follow[0]["application_id"] == ids["app_due"] and follow[0]["overdue"] is True

    upcoming = summary["upcoming_interviews"]
    assert [i["session_id"] for i in upcoming] == [ids["sid_up"]]
    assert upcoming[0]["has_review"] == 1 and upcoming[0]["company"] == "示例科技"

    awaiting = summary["interviews_awaiting_review"]
    assert [i["session_id"] for i in awaiting] == [ids["sid_done"]]

    due = summary["assignments_due"]
    assert [t["task_id"] for t in due] == [ids["task_due"]]

    offers = summary["offers_pending"]
    assert [o["offer_id"] for o in offers] == [ids["offer_id"]]
    assert offers[0]["reply_overdue"] is True and offers[0]["base_monthly"] == 30000

    assert [r["risk_id"] for r in summary["open_risks"]] == [ids["risk_high"]]
    assert summary["open_risk_count"] == 1

    # A zero-day window still shows today's items but excludes +1/+2 day items.
    tight = services.get_workspace_summary(ws, days=1)
    assert [t["task_id"] for t in tight["assignments_due"]] == [ids["task_due"]]
    assert tight["upcoming_interviews"] == []


def test_summary_validates_days(ws):
    for bad in (0, 91, -1, "7", True, 1.5):
        with pytest.raises(McpToolError) as exc:
            services.get_workspace_summary(ws, days=bad)
        assert exc.value.code == "VALIDATION_ERROR"


def test_search_workspace_across_types_and_filters(ws):
    ids = _seed(ws)
    result = services.search_workspace(ws, "RAG")
    assert result["query"] == "RAG"
    types = {item["object_type"] for item in result["items"]}
    assert {"evidence", "jobs", "resume_versions", "assignments"} <= types
    for item in result["items"]:
        assert item["snippet"] and len(item["snippet"]) <= 102
        assert "object_id" in item and item["title"]

    only_evidence = services.search_workspace(ws, "RAG", object_types=["evidence"])
    assert only_evidence["count"] == 1
    assert only_evidence["items"][0]["object_type"] == "evidence"
    assert only_evidence["object_types"] == ["evidence"]

    # Title matches rank ahead of body matches.
    titled = services.search_workspace(ws, "工单知识库 RAG", object_types=["evidence", "applications"])
    assert titled["items"][0]["object_type"] == "evidence"

    # Structured records are searchable too.
    assert any(
        i["object_type"] == "risk_records"
        for i in services.search_workspace(ws, "收费信号")["items"]
    )
    assert any(
        i["object_type"] == "interview_sessions"
        for i in services.search_workspace(ws, "张工")["items"]
    )
    assert services.search_workspace(ws, "不存在的关键词xyz")["count"] == 0
    assert services.search_workspace(ws, "RAG", limit=2)["count"] == 2


def test_search_escapes_like_wildcards(ws):
    services.add_evidence(ws, title="覆盖率 100% 通过")
    services.add_evidence(ws, title="另一个普通证据")
    pct = services.search_workspace(ws, "%")
    assert pct["count"] == 1 and "100%" in pct["items"][0]["title"]
    assert services.search_workspace(ws, "100%")["count"] == 1
    assert services.search_workspace(ws, "_")["count"] == 0


def test_search_validates_inputs(ws):
    with pytest.raises(McpToolError) as exc:
        services.search_workspace(ws, "   ")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.search_workspace(ws, "x" * 101)
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.search_workspace(ws, "RAG", object_types=["not_a_type"])
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.search_workspace(ws, "RAG", object_types="evidence")
    assert exc.value.code == "VALIDATION_ERROR"
    # Empty type list means "all types", matching the default.
    assert services.search_workspace(ws, "RAG", object_types=[])["object_types"] == list(
        services.SEARCH_OBJECT_TYPES
    )
