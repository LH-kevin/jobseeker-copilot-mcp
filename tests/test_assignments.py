from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError


def _app(ws):
    return services.create_application(ws, company="示例科技", role="Agent 工程师")["application_id"]


def test_save_and_get_assignment(ws):
    app_id = _app(ws)
    saved = services.save_assignment(
        ws,
        app_id,
        "RAG 检索小作业",
        requirements="给定 50 条问答，实现检索并报告指标",
        rules="允许使用开源组件，禁止 AI 生成最终答案",
        deadline="2026-12-20",
        estimated_hours="3h",
        deliverables=["notebook", "README"],
        ip_risks=["涉及真实客户数据"],
    )
    record = services.get_assignment(ws, saved["task_id"])
    assert record["company"] == "示例科技" and record["role"] == "Agent 工程师"
    assert record["deliverables"] == ["notebook", "README"]
    assert record["ip_risks"] == ["涉及真实客户数据"]
    assert record["status"] == "待评估"
    assert record["estimated_hours"] == "3h"


def test_update_assignment_partial_and_validation(ws):
    app_id = _app(ws)
    task_id = services.save_assignment(ws, app_id, "小作业", requirements="旧要求")["task_id"]
    updated = services.update_assignment(
        ws, task_id, {"status": "进行中", "deliverables": ["报告"], "notes": "先澄清是否允许 AI"}
    )["assignment"]
    assert updated["status"] == "进行中"
    assert updated["deliverables"] == ["报告"]
    assert updated["requirements"] == "旧要求"

    for bad, code in [
        ({"application_id": "hack"}, "VALIDATION_ERROR"),
        ({"title": "   "}, "VALIDATION_ERROR"),
        ({"status": "不存在的状态"}, "VALIDATION_ERROR"),
        ({"deliverables": "not-a-list"}, "VALIDATION_ERROR"),
        ({"deliverables": [1]}, "VALIDATION_ERROR"),
        ({"notes": 123}, "VALIDATION_ERROR"),
        ({}, "VALIDATION_ERROR"),
    ]:
        with pytest.raises(McpToolError) as exc:
            services.update_assignment(ws, task_id, bad)
        assert exc.value.code == code

    with pytest.raises(McpToolError) as exc:
        services.update_assignment(ws, "task_missing", {"status": "已提交"})
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(McpToolError) as exc:
        services.get_assignment(ws, "task_missing")
    assert exc.value.code == "NOT_FOUND"


def test_assignment_requires_existing_application(ws):
    with pytest.raises(McpToolError) as exc:
        services.save_assignment(ws, "app_missing", "小作业")
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(McpToolError) as exc:
        services.save_assignment(ws, _app(ws), "小作业", status="乱写")
    assert exc.value.code == "VALIDATION_ERROR"


def test_assignment_idempotency(ws):
    app_id = _app(ws)
    first = services.save_assignment(ws, app_id, "小作业", idempotency_key="task-1")
    second = services.save_assignment(ws, app_id, "小作业", idempotency_key="task-1")
    assert first["task_id"] == second["task_id"] and second["idempotent_replay"] is True
    with ws.reader() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM assignments").fetchone()["c"] == 1
