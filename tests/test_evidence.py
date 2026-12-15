from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError


def test_add_get_search_evidence(ws):
    added = services.add_evidence(
        ws,
        title="工单知识库 RAG 通过试点验收",
        source_type="user_statement",
        verified_status="已确认",
        observed_at="2026-03-01",
        related_type="candidate",
        related_id="1",
        detail="团队内部调试查询与新人培训",
    )
    evidence_id = added["evidence_id"]
    assert added["observed_at"] == "2026-03-01"

    full = services.get_evidence(ws, evidence_id)
    assert full["title"].startswith("工单知识库")
    assert full["verified_status"] == "已确认"

    found = services.search_evidence(ws, query="试点")
    assert found["count"] == 1
    assert found["items"][0]["evidence_id"] == evidence_id


def test_evidence_status_is_restricted(ws):
    with pytest.raises(McpToolError) as exc:
        services.add_evidence(ws, title="x", verified_status="已证实")
    assert exc.value.code == "VALIDATION_ERROR"


def test_evidence_idempotency(ws):
    first = services.add_evidence(ws, title="重复提交", idempotency_key="k1")
    second = services.add_evidence(ws, title="重复提交", idempotency_key="k1")
    assert first["evidence_id"] == second["evidence_id"]
    assert second["idempotent_replay"] is True
    assert services.search_evidence(ws)["count"] == 1
