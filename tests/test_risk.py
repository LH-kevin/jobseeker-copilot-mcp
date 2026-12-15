from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError
from jobseeker_mcp.util import today_utc


def test_save_and_list_risk_records(ws):
    job_id = services.save_job(ws, company="示例科技", title="Agent 工程师")["job_id"]
    saved = services.save_risk_record(
        ws,
        "job",
        job_id,
        "JD 写 25-35K 但 HR 说底薪只有 12K，其余靠提成",
        evidence="HR 微信原话截图",
        source_url="https://example.com/job/1",
        level="中",
        verification_status="需要核实",
    )
    assert saved["disposal_status"] == "未处理"
    items = services.list_risk_records(ws, target_type="job", target_id=job_id)
    assert items["count"] == 1
    record = items["items"][0]
    assert record["signal"].startswith("JD 写 25-35K")
    assert record["level"] == "中" and record["verification_status"] == "需要核实"
    assert record["evidence"] == "HR 微信原话截图"


def test_risk_target_must_exist_for_linked_types(ws):
    for target_type in ("job", "application", "offer"):
        with pytest.raises(McpToolError) as exc:
            services.save_risk_record(ws, target_type, "missing_id", "信号")
        assert exc.value.code == "NOT_FOUND"
        with pytest.raises(McpToolError) as exc:
            services.save_risk_record(ws, target_type, "", "信号")
        assert exc.value.code == "VALIDATION_ERROR"
    # company / other do not require a linked record
    ok = services.save_risk_record(ws, "company", "某某公司", "要求先交培训费 1.2 万")
    assert ok["risk_id"]
    with pytest.raises(McpToolError) as exc:
        services.save_risk_record(ws, "not-a-target", "x", "信号")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.save_risk_record(ws, "company", "", "   ")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.save_risk_record(ws, "company", "", "信号", level="极端")
    assert exc.value.code == "VALIDATION_ERROR"


def test_update_resolution_auto_dates_and_reopen(ws):
    risk_id = services.save_risk_record(ws, "company", "某公司", "疑似收费内推", level="高")["risk_id"]
    resolved = services.update_risk_resolution(ws, risk_id, disposal_status="已处置", resolution="已向官方渠道核实，无此岗位")["risk"]
    assert resolved["disposal_status"] == "已处置"
    assert resolved["resolution"] == "已向官方渠道核实，无此岗位"
    assert resolved["resolved_at"] == today_utc()

    reopened = services.update_risk_resolution(ws, risk_id, disposal_status="跟进中")["risk"]
    assert reopened["resolved_at"] == "" and reopened["disposal_status"] == "跟进中"

    verified = services.update_risk_resolution(ws, risk_id, verification_status="已核实")["risk"]
    assert verified["verification_status"] == "已核实" and verified["disposal_status"] == "跟进中"

    assert services.list_risk_records(ws, disposal_status="跟进中")["count"] == 1
    assert services.list_risk_records(ws, level="高")["count"] == 1
    assert services.list_risk_records(ws, query="官方渠道")["count"] == 1

    with pytest.raises(McpToolError) as exc:
        services.update_risk_resolution(ws, risk_id)
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.update_risk_resolution(ws, risk_id, disposal_status="乱写")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.update_risk_resolution(ws, "risk_missing", resolution="x")
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(McpToolError) as exc:
        services.list_risk_records(ws, level="极端")
    assert exc.value.code == "VALIDATION_ERROR"


def test_risk_idempotency_and_audit(ws):
    first = services.save_risk_record(ws, "company", "某公司", "信号一", idempotency_key="risk-1")
    second = services.save_risk_record(ws, "company", "某公司", "信号一", idempotency_key="risk-1")
    assert first["risk_id"] == second["risk_id"] and second["idempotent_replay"] is True
    with ws.reader() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM risk_records").fetchone()["c"] == 1
        audits = conn.execute("SELECT * FROM audit_events WHERE object_id = ?", (first["risk_id"],)).fetchall()
    assert len(audits) == 1 and audits[0]["action"] == "create"
