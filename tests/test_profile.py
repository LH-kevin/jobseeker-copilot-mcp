from __future__ import annotations

import pytest

from jobseeker_mcp import services
from jobseeker_mcp.errors import McpToolError
from jobseeker_mcp.profile_md import parse_profile_markdown, render_profile_markdown
from jobseeker_mcp.schemas import CandidateProfile
from jobseeker_mcp.tracker_csv import TRACKER_COLUMNS


def test_default_profile_and_patch_versioning(ws):
    initial = services.get_candidate_profile(ws)
    assert initial["version"] == 1
    assert initial["profile"]["targets"]["roles"] == ""

    updated = services.update_candidate_profile(
        ws,
        {"targets": {"roles": "AI 应用工程师", "locations": "上海"}, "pending_verifications": ["雇主主体"]},
        note="first fill",
    )
    assert updated["version"] == 2
    assert updated["profile"]["targets"]["roles"] == "AI 应用工程师"
    assert updated["profile"]["pending_verifications"] == ["雇主主体"]

    versions = services.list_profile_versions(ws)["versions"]
    assert [v["version"] for v in versions] == [2, 1]
    assert versions[0]["note"] == "first fill"


def test_partial_patch_keeps_other_fields(ws):
    services.update_candidate_profile(ws, {"targets": {"roles": "AI 应用", "industries": "制造"}})
    services.update_candidate_profile(ws, {"targets": {"industries": "企业服务"}})
    profile = services.get_candidate_profile(ws)["profile"]
    assert profile["targets"]["roles"] == "AI 应用"
    assert profile["targets"]["industries"] == "企业服务"


def test_unknown_field_is_rejected(ws):
    with pytest.raises(McpToolError) as exc:
        services.update_candidate_profile(ws, {"targets": {"password": "x"}})
    assert exc.value.code == "VALIDATION_ERROR"
    assert services.get_candidate_profile(ws)["version"] == 1


def test_skills_roundtrip_markdown():
    profile = CandidateProfile.model_validate(
        {
            "targets": {"roles": "Agent 工程师"},
            "experience": {"education": "本科", "achievements": "Recall@5 0.993"},
            "skills": [{"skill": "RAG", "level": "熟练", "scenario": "企业知识库", "evidence": "457 题评测"}],
            "preferences": {"priorities": "技术成长"},
            "status": {"near_term_goal": "两周内投递"},
            "pending_verifications": ["薪资口径"],
        }
    )
    markdown = render_profile_markdown(profile)
    assert "| RAG | 熟练 | 企业知识库 | 457 题评测 |" in markdown
    parsed = parse_profile_markdown(markdown)
    assert parsed.model_dump() == profile.model_dump()


def test_export_import_dry_run_and_apply(ws):
    exported = services.export_candidate_profile(ws)
    assert exported["path"] == "exports/candidate-profile.md"
    assert "# 求职者档案（由用户控制）" in exported["content"]

    markdown = "# 求职者档案（由用户控制）\n\n## 求职目标\n- 目标岗位：AI 应用工程师\n- 目标城市/工作方式：上海\n\n## 待核实事项\n- 发布时间\n"
    dry = services.import_candidate_profile(ws, content=markdown, dry_run=True)
    assert dry["dry_run"] is True and dry["would_change"] is True
    assert "targets.roles" in dry["diff"]["added_fields"]
    assert services.get_candidate_profile(ws)["version"] == 1

    applied = services.import_candidate_profile(ws, content=markdown, dry_run=False, note="import")
    assert applied["changed"] is True
    assert applied["version"] == 2
    profile = services.get_candidate_profile(ws)["profile"]
    assert profile["targets"]["roles"] == "AI 应用工程师"
    assert profile["pending_verifications"] == ["发布时间"]


def test_import_rejects_non_template_text(ws):
    with pytest.raises(McpToolError) as exc:
        services.import_candidate_profile(ws, content="随便一段话，没有章节标题", dry_run=True)
    assert exc.value.code == "VALIDATION_ERROR"


def test_tracker_columns_match_skill_template():
    # Contract copied from templates/application-tracker.csv in jobseeker-copilot.
    expected = (
        "company", "role", "location", "source_url", "posted_date", "salary_range", "salary_basis",
        "match_level", "risk_level", "applied_date", "status", "contact", "interview_round",
        "last_update", "next_action", "next_follow_up_date", "notes",
    )
    assert TRACKER_COLUMNS == expected
