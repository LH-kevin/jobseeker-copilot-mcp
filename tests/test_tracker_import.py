from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError
from jobseeker_mcp.tracker_csv import TRACKER_COLUMNS, parse_tracker_csv, render_tracker_csv


def test_export_writes_template_header(ws):
    services.create_application(ws, company="示例科技", role="Agent 工程师", status="已投递")
    exported = services.export_application_tracker(ws)
    assert exported["path"] == "exports/application-tracker.csv"
    assert exported["row_count"] == 1
    first_line = exported["content"].splitlines()[0]
    assert first_line == ",".join(TRACKER_COLUMNS)
    path = ws.path / "exports" / "application-tracker.csv"
    assert path.exists()


def test_import_dry_run_then_create(ws):
    csv_text = (
        "company,role,location,source_url,posted_date,salary_range,salary_basis,match_level,risk_level,"
        "applied_date,status,contact,interview_round,last_update,next_action,next_follow_up_date,notes\n"
        "甲科技,AI 应用工程师,上海,https://example.com/1,2026-12-01,25-35K,14薪,强匹配,低,,待投递,,,2026-12-01,,,,备选\n"
    )
    dry = services.import_application_tracker(ws, content=csv_text, dry_run=True)
    assert dry["new_count"] == 1 and dry["conflict_count"] == 0
    assert services.list_applications(ws)["count"] == 0

    applied = services.import_application_tracker(ws, content=csv_text, dry_run=False)
    assert applied["created_count"] == 1
    items = services.list_applications(ws)["items"]
    assert items[0]["company"] == "甲科技"
    assert items[0]["status"] == "待投递"


def test_import_conflict_skip_and_update(ws):
    services.create_application(ws, company="甲科技", role="AI 应用工程师", status="待投递")
    exported = services.export_application_tracker(ws)["content"]
    changed = exported.replace(",待投递,", ",已投递,")
    assert changed != exported

    dry = services.import_application_tracker(ws, content=changed, dry_run=True)
    assert dry["conflict_count"] == 1
    assert dry["conflicts"][0]["diff_fields"] == ["status"]

    skipped = services.import_application_tracker(ws, content=changed, dry_run=False, on_conflict="skip")
    assert skipped["updated_count"] == 0 and skipped["skipped_conflicts"] == 1
    assert services.list_applications(ws)["items"][0]["status"] == "待投递"

    updated = services.import_application_tracker(ws, content=changed, dry_run=False, on_conflict="update")
    assert updated["updated_count"] == 1
    assert services.list_applications(ws)["items"][0]["status"] == "已投递"


def test_import_rejects_bad_header(ws):
    with pytest.raises(McpToolError) as exc:
        parse_tracker_csv("company,role\nA,B\n")
    assert exc.value.code == "VALIDATION_ERROR"


def test_import_from_workspace_imports_file(ws):
    imports_file = ws.imports_dir / "application-tracker.csv"
    imports_file.write_text(
        ",".join(TRACKER_COLUMNS) + "\n乙公司,后端工程师,杭州,,,,,,,,,,,2026-12-02,,,,\n",
        encoding="utf-8",
    )
    dry = services.import_application_tracker(ws, dry_run=True)
    assert dry["total_rows"] == 1
    assert dry["new_count"] == 1


def test_render_tracker_roundtrip():
    row = {c: "" for c in TRACKER_COLUMNS}
    row.update({"company": "甲", "role": "乙", "notes": "含,逗号"})
    parsed = parse_tracker_csv(render_tracker_csv([row]))
    assert parsed[0]["notes"] == "含,逗号"
