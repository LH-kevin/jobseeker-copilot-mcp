from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError


def _app(ws, company="示例科技", role="Agent 工程师"):
    return services.create_application(ws, company=company, role=role)["application_id"]


def test_save_and_get_offer(ws):
    app_id = _app(ws)
    saved = services.save_offer(
        ws,
        app_id,
        contract_entity="示例科技（上海）有限公司",
        source_type="书面 Offer",
        base_monthly=30000,
        fixed_months=13,
        probation_monthly=24000,
        probation_months=3,
        bonus_conservative=0,
        bonus_neutral=30000,
        bonus_optimistic=60000,
        equity_text="期权 1 万股，4 年归属",
        pending_confirmations=["年终奖写入合同"],
        reply_deadline="2026-12-25",
    )
    offer = services.get_offer(ws, saved["offer_id"])
    assert offer["company"] == "示例科技" and offer["role"] == "Agent 工程师"
    assert offer["base_monthly"] == 30000 and offer["fixed_months"] == 13
    assert offer["pending_confirmations"] == ["年终奖写入合同"]
    assert saved["created"] is True
    assert offer["status"] == "已收到"


def test_update_offer_keeps_omitted_fields(ws):
    app_id = _app(ws)
    saved = services.save_offer(ws, app_id, base_monthly=25000, fixed_months=12, notes="初版")
    updated = services.save_offer(ws, app_id, offer_id=saved["offer_id"], status="考虑中", base_monthly=28000)
    assert updated["created"] is False
    offer = services.get_offer(ws, saved["offer_id"])
    assert offer["base_monthly"] == 28000 and offer["fixed_months"] == 12 and offer["notes"] == "初版"
    assert offer["status"] == "考虑中"


def test_offer_validation_and_links(ws):
    with pytest.raises(McpToolError) as exc:
        services.save_offer(ws, "app_missing", base_monthly=10000)
    assert exc.value.code == "NOT_FOUND"
    app_id = _app(ws)
    for bad in (
        {"base_monthly": -1},
        {"fixed_months": 0},
        {"status": "随便"},
        {"source_type": "随便"},
        {"pending_confirmations": "not-a-list"},
    ):
        with pytest.raises(McpToolError) as exc:
            services.save_offer(ws, app_id, **bad)
        assert exc.value.code == "VALIDATION_ERROR"

    other = _app(ws, "另一家", "别的岗位")
    oid = services.save_offer(ws, app_id, base_monthly=10000)["offer_id"]
    with pytest.raises(McpToolError) as exc:
        services.save_offer(ws, other, offer_id=oid, base_monthly=20000)
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.save_offer(ws, app_id, offer_id="offer_missing", base_monthly=20000)
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(McpToolError) as exc:
        services.get_offer(ws, "offer_missing")
    assert exc.value.code == "NOT_FOUND"


def test_compare_offers_arithmetic_and_scope(ws):
    app_a = _app(ws, "A 公司")
    app_b = _app(ws, "B 公司")
    a = services.save_offer(
        ws,
        app_a,
        contract_entity="A 主体",
        base_monthly=30000,
        fixed_months=12,
        bonus_conservative=0,
        bonus_neutral=30000,
        bonus_optimistic=60000,
        analysis_summary="倾向 A：方向匹配，但需确认年终奖",
        reply_deadline="2026-12-20",
    )
    b = services.save_offer(ws, app_b, base_monthly=28000, fixed_months=13, bonus_neutral=0)

    result = services.compare_offers(ws, offer_ids=[b["offer_id"], a["offer_id"]])
    assert result["count"] == 2 and result["currency"] == "CNY"
    assert [item["offer_id"] for item in result["items"]] == [b["offer_id"], a["offer_id"]]
    item_a = result["items"][1]
    assert item_a["fixed_annual"] == 360000
    assert item_a["annual_cash"] == {"conservative": 360000, "neutral": 390000, "optimistic": 420000}
    assert item_a["missing_fields"] == []
    item_b = result["items"][0]
    assert item_b["fixed_annual"] == 364000
    assert item_b["missing_fields"] == ["contract_entity", "reply_deadline"]
    assert item_b["equity_text"] == ""

    no_analysis = services.compare_offers(ws, offer_ids=[a["offer_id"]], include_analysis=False)
    assert "analysis_summary" not in no_analysis["items"][0]

    by_app = services.compare_offers(ws, application_id=app_b)
    assert by_app["count"] == 1 and by_app["items"][0]["company"] == "B 公司"
    assert services.compare_offers(ws)["count"] == 2
    assert services.compare_offers(ws, offer_ids=[])["count"] == 0

    with pytest.raises(McpToolError) as exc:
        services.compare_offers(ws, offer_ids=["offer_missing"])
    assert exc.value.code == "NOT_FOUND"
    with pytest.raises(McpToolError) as exc:
        services.compare_offers(ws, offer_ids="not-a-list")
    assert exc.value.code == "VALIDATION_ERROR"
    with pytest.raises(McpToolError) as exc:
        services.compare_offers(ws, application_id="app_missing")
    assert exc.value.code == "NOT_FOUND"

    # No monthly salary saved: no arithmetic, no guessing.
    c = services.save_offer(ws, app_b, status="考虑中")
    empty = services.compare_offers(ws, offer_ids=[c["offer_id"]])["items"][0]
    assert empty["fixed_annual"] is None and empty["annual_cash"] is None
    assert "base_monthly" in empty["missing_fields"]
    # compare never changes stored data
    assert services.get_offer(ws, c["offer_id"])["analysis_summary"] == ""
