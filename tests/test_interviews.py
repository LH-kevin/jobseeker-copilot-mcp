from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError


def _app(ws, company="示例科技", role="Agent 工程师"):
    return services.create_application(ws, company=company, role=role)["application_id"]


def test_save_and_get_session_with_questions(ws):
    app_id = _app(ws)
    saved = services.save_interview_session(
        ws,
        app_id,
        "一面",
        scheduled_date="2026-12-18",
        interview_format="视频",
        interviewer="张工",
        questions=[
            "介绍一下 RAG 项目",
            {"question": "召回怎么做的", "answer": "四路召回", "follow_up": "为什么", "improvement": "先讲口径"},
        ],
        prep_notes="准备评测数字",
    )
    assert saved["created"] is True and saved["status"] == "准备中"
    record = services.get_interview_session(ws, saved["session_id"])
    assert record["company"] == "示例科技" and record["role"] == "Agent 工程师"
    assert len(record["questions"]) == 2
    assert record["questions"][0] == {"question": "介绍一下 RAG 项目", "answer": "", "follow_up": "", "improvement": ""}
    assert record["questions"][1]["answer"] == "四路召回"
    assert record["review"] is None
    assert record["prep_notes"] == "准备评测数字"


def test_update_session_keeps_omitted_fields(ws):
    app_id = _app(ws)
    saved = services.save_interview_session(ws, app_id, "一面", interviewer="张工", questions=["Q1"], notes="初始")
    updated = services.save_interview_session(
        ws, app_id, status="已完成", outcome="进入下一轮", session_id=saved["session_id"]
    )
    assert updated["created"] is False
    record = services.get_interview_session(ws, saved["session_id"])
    assert record["round"] == "一面"
    assert record["interviewer"] == "张工"
    assert record["questions"][0]["question"] == "Q1"
    assert record["notes"] == "初始"
    assert record["status"] == "已完成" and record["outcome"] == "进入下一轮"


def test_session_validation_and_links(ws):
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, "app_missing", "一面")
    assert exc.value.code == "NOT_FOUND"
    app_id = _app(ws)
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, app_id)
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, app_id, "一面", status="乱写")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, app_id, "一面", outcome="乱写")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, app_id, "一面", questions=["  "])
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, app_id, "一面", questions="not-a-list")
    assert exc.value.code == "VALIDATION_ERROR"
    sid = services.save_interview_session(ws, app_id, "一面")["session_id"]
    other = _app(ws, "另一家", "别的岗位")
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, other, "一面", session_id=sid)
    assert exc.value.code == "VALIDATION_ERROR"

    with pytest.raises(McpToolError) as exc:
        services.get_interview_session(ws, "itv_missing")
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(McpToolError) as exc:
        services.save_interview_session(ws, app_id, "一面", session_id="itv_missing")
    assert exc.value.code == "NOT_FOUND"


def test_session_idempotency(ws):
    app_id = _app(ws)
    first = services.save_interview_session(ws, app_id, "一面", idempotency_key="itv-1")
    second = services.save_interview_session(ws, app_id, "一面", idempotency_key="itv-1")
    assert first["session_id"] == second["session_id"]
    assert second["idempotent_replay"] is True
    assert services.list_interview_sessions(ws)["count"] == 1


def test_review_upsert_and_list(ws):
    app_id = _app(ws)
    sid = services.save_interview_session(ws, app_id, "二面", scheduled_date="2026-12-20")["session_id"]
    first = services.save_interview_review(
        ws,
        sid,
        summary="整体不错",
        strengths=["讲清了指标口径"],
        knowledge_gaps=["缺灰度经验"],
        next_actions=["补系统设计"],
        follow_up_date="2026-12-22",
    )
    assert first["created"] is True
    second = services.save_interview_review(ws, sid, knowledge_gaps=["缺灰度经验", "缺压测"], practice_questions=["容量怎么估"])
    assert second["created"] is False and second["review_id"] == first["review_id"]

    record = services.get_interview_session(ws, sid)
    assert record["review"]["summary"] == "整体不错"
    assert record["review"]["knowledge_gaps"] == ["缺灰度经验", "缺压测"]
    assert record["review"]["strengths"] == ["讲清了指标口径"]
    assert record["review"]["practice_questions"] == ["容量怎么估"]
    assert record["review"]["follow_up_date"] == "2026-12-22"

    listed = services.list_interview_sessions(ws, application_id=app_id)
    assert listed["count"] == 1
    item = listed["items"][0]
    assert item["has_review"] == 1 and item["follow_up_date"] == "2026-12-22"
    assert item["question_count"] == 0 and "review" not in item

    assert services.list_interview_sessions(ws, query="二面")["count"] == 1
    assert services.list_interview_sessions(ws, status="已完成")["count"] == 0

    with pytest.raises(McpToolError) as exc:
        services.save_interview_review(ws, "itv_missing", summary="x")
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(McpToolError) as exc:
        services.save_interview_review(ws, sid, knowledge_gaps=[123])
    assert exc.value.code == "VALIDATION_ERROR"


def test_interview_status_filter(ws):
    app_id = _app(ws)
    sid = services.save_interview_session(ws, app_id, "一面", status="已完成", outcome="待反馈")["session_id"]
    services.save_interview_session(ws, app_id, "二面")
    assert services.list_interview_sessions(ws, status="已完成")["items"][0]["session_id"] == sid
    assert services.list_interview_sessions(ws, outcome="待反馈")["count"] == 1
    assert services.list_interview_sessions(ws, limit=1)["count"] == 1
