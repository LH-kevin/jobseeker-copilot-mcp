#!/usr/bin/env python
"""End-to-end STDIO smoke test using the official MCP Python client.

Spawns ``python -m jobseeker_mcp`` as a real subprocess, initializes the
session, lists tools and drives a representative workflow.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = 42


async def main() -> int:
    workspace = Path(tempfile.mkdtemp(prefix="jsc-mcp-smoke-"))
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "jobseeker_mcp", "--workspace", str(workspace)],
        env=env,
        cwd=str(ROOT),
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            print(f"server: {init.server_info.name} {init.server_info.version}")
            print(f"tools ({len(names)}): {', '.join(names)}")
            assert len(names) == EXPECTED_TOOLS, f"expected {EXPECTED_TOOLS} tools, got {len(names)}"

            async def call(name: str, **args):
                result = await session.call_tool(name, args)
                if result.is_error:
                    raise AssertionError(f"{name} returned is_error: {result.content}")
                data = result.structured_content
                if data is None:
                    data = json.loads(result.content[0].text)
                assert "error" not in data, f"{name} error: {data}"
                return data

            # 1. workspace
            status = await call("workspace_status")
            assert status["initialized"] is False
            init_result = await call("workspace_initialize")
            assert init_result["created"] is True
            assert init_result["schema_version"] == 3
            print("PASS workspace_initialize")

            # 2. candidate profile
            updated = await call(
                "update_candidate_profile",
                patch={"targets": {"roles": "Agent 工程师", "locations": "上海"}},
                note="smoke",
                idempotency_key="smoke-profile-1",
            )
            assert updated["version"] == 2
            replay = await call(
                "update_candidate_profile",
                patch={"targets": {"roles": "Agent 工程师", "locations": "上海"}},
                idempotency_key="smoke-profile-1",
            )
            assert replay["idempotent_replay"] is True and replay["version"] == 2
            profile = await call("get_candidate_profile", sections=["targets"])
            assert profile["profile"]["targets"]["roles"] == "Agent 工程师"
            exported = await call("export_candidate_profile")
            assert "Agent 工程师" in exported["content"]
            dry = await call(
                "import_candidate_profile",
                content="# 求职者档案（由用户控制）\n\n## 求职目标\n- 目标岗位：AI 应用工程师\n",
                dry_run=True,
            )
            assert dry["would_change"] is True
            print("PASS candidate profile + markdown dry-run")

            # 3. evidence + job + assessment
            evidence = await call(
                "add_evidence",
                title="工单知识库 RAG 通过试点验收",
                verified_status="已确认",
                related_type="candidate",
                related_id="1",
            )
            found = await call("search_evidence", query="试点")
            assert found["count"] == 1 and found["items"][0]["evidence_id"] == evidence["evidence_id"]
            job = await call(
                "save_job",
                company="示例科技",
                title="Agent 工程师",
                location="上海",
                source_url="https://example.com/job/1",
                salary_text="25-35K · 14 薪",
                jd_text="负责 RAG 与 Agent 工具层",
            )
            patched_job = await call("save_job", company="示例科技", title="Agent 工程师", job_id=job["job_id"], risk_level="低")
            assert patched_job["created"] is False
            full_job = await call("get_job", job_id=job["job_id"])
            assert full_job["jd_snapshot"] == "负责 RAG 与 Agent 工具层"
            assessment = await call(
                "save_job_assessment",
                job_id=job["job_id"],
                verdict="强匹配",
                summary="检索与评测证据充分",
                matched_evidence=["300 题评测"],
                gaps=["无灰度经验"],
                next_steps=["确认 HC"],
            )
            loaded = await call("get_job_assessment", assessment_id=assessment["assessment_id"])
            assert loaded["verdict"] == "强匹配"
            print("PASS evidence + job + assessment")

            # 4. resume version (user-confirmed snapshot) + export
            resume = await call(
                "save_resume_version",
                title="A 版 · Agent 工程师",
                content="# 示例候选人\n\n- 工单知识库 RAG：300 题 Recall@5 0.91\n",
                summary="Agent 方向定向版",
                job_id=job["job_id"],
                linked_evidence_ids=[evidence["evidence_id"]],
                confirmed_by_user=True,
            )
            assert resume["version"] == 1 and "content" not in resume
            listed_resumes = await call("list_resume_versions", job_id=job["job_id"])
            assert listed_resumes["count"] == 1 and "content" not in listed_resumes["items"][0]
            exported_resume = await call("export_resume", resume_id=resume["resume_id"])
            assert exported_resume["path"].startswith("exports/resumes/")
            assert "content" not in exported_resume
            print("PASS resume version + export")

            # 5. application + events + csv export
            app = await call(
                "create_application",
                company="示例科技",
                role="Agent 工程师",
                job_id=job["job_id"],
                resume_id=resume["resume_id"],
                status="已投递",
                applied_date="2026-12-15",
            )
            updated_app = await call(
                "update_application",
                application_id=app["application_id"],
                patch={"next_action": "等 HR 回复"},
            )
            assert updated_app["application"]["location"] == "上海"
            assert updated_app["application"]["resume_id"] == resume["resume_id"]
            await call("record_application_event", application_id=app["application_id"], event_type="hr_reply", note="约面")
            events = await call("list_application_events", application_id=app["application_id"])
            assert "hr_reply" in [e["event_type"] for e in events["items"]]
            tracker = await call("export_application_tracker")
            assert tracker["row_count"] == 1 and "示例科技" in tracker["content"]
            csv_dry = await call("import_application_tracker", content=tracker["content"], dry_run=True)
            assert csv_dry["conflict_count"] == 0 and csv_dry["unchanged_count"] == 1
            print("PASS applications + events + csv export/dry-run")

            # 6. interviews + review
            interview = await call(
                "save_interview_session",
                application_id=app["application_id"],
                round="一面",
                scheduled_date="2026-12-18",
                interview_format="视频",
                interviewer="张工",
                questions=[{"question": "召回怎么做的", "answer": "四路召回", "improvement": "先讲口径"}],
            )
            reviewed = await call(
                "save_interview_review",
                session_id=interview["session_id"],
                summary="RAG 链路讲清楚了，整体不错",
                strengths=["指标口径讲清楚了"],
                knowledge_gaps=["缺灰度经验"],
                next_actions=["补系统设计"],
            )
            loaded_session = await call("get_interview_session", session_id=interview["session_id"])
            assert loaded_session["review"]["review_id"] == reviewed["review_id"]
            assert loaded_session["questions"][0]["answer"] == "四路召回"
            interview_list = await call("list_interview_sessions", application_id=app["application_id"])
            assert interview_list["count"] == 1 and interview_list["items"][0]["has_review"] == 1
            print("PASS interview session + review")

            # 7. take-home assignment
            assignment = await call(
                "save_assignment",
                application_id=app["application_id"],
                title="RAG 检索小作业",
                deadline="2026-12-20",
                estimated_hours="3h",
                deliverables=["notebook", "README"],
                rules="允许开源组件，禁止 AI 代写",
            )
            patched_assignment = await call(
                "update_assignment",
                task_id=assignment["task_id"],
                patch={"status": "进行中", "ip_risks": ["涉及真实客户数据"]},
            )
            assert patched_assignment["assignment"]["status"] == "进行中"
            loaded_assignment = await call("get_assignment", task_id=assignment["task_id"])
            assert loaded_assignment["deliverables"] == ["notebook", "README"]
            assert loaded_assignment["requirements"] == ""
            print("PASS assignment + update + get")

            # 8. offer + compare
            offer = await call(
                "save_offer",
                application_id=app["application_id"],
                contract_entity="示例科技（上海）有限公司",
                source_type="书面 Offer",
                base_monthly=30000,
                fixed_months=13,
                bonus_neutral=30000,
                reply_deadline="2026-12-25",
                pending_confirmations=["年终奖写入合同"],
                analysis_summary="方向匹配；需确认年终奖条件",
            )
            patched_offer = await call(
                "save_offer",
                application_id=app["application_id"],
                offer_id=offer["offer_id"],
                status="考虑中",
            )
            assert patched_offer["created"] is False
            loaded_offer = await call("get_offer", offer_id=offer["offer_id"])
            assert loaded_offer["base_monthly"] == 30000 and loaded_offer["status"] == "考虑中"
            compared = await call("compare_offers", application_id=app["application_id"])
            assert compared["count"] == 1
            assert compared["items"][0]["fixed_annual"] == 390000
            assert compared["items"][0]["annual_cash"]["neutral"] == 420000
            print("PASS offer + update + compare")

            # 9. risk record + resolution
            risk = await call(
                "save_risk_record",
                target_type="application",
                target_id=app["application_id"],
                signal="HR 口头承诺年终奖，但合同未写明",
                evidence="沟通记录",
                level="中",
                verification_status="需要核实",
            )
            resolved = await call(
                "update_risk_resolution",
                risk_id=risk["risk_id"],
                disposal_status="已处置",
                resolution="已要求 HR 补充书面说明",
            )
            assert resolved["risk"]["disposal_status"] == "已处置"
            assert resolved["risk"]["resolved_at"]
            risks = await call("list_risk_records", disposal_status="已处置")
            assert risks["count"] == 1
            print("PASS risk record + resolution")

            # 10. local search + workspace summary
            found = await call("search_workspace", query="RAG")
            assert found["count"] > 0
            found_types = {item["object_type"] for item in found["items"]}
            assert "resume_versions" in found_types and "interview_reviews" in found_types
            narrow = await call("search_workspace", query="RAG", object_types=["jobs"])
            assert narrow["count"] == 1 and narrow["items"][0]["object_type"] == "jobs"
            summary = await call("get_workspace_summary", days=7)
            assert summary["counts"]["offers"] == 1
            assert summary["counts"]["risk_records"] == 1
            assert summary["upcoming_interviews"][0]["session_id"] == interview["session_id"]
            assert summary["assignments_due"][0]["task_id"] == assignment["task_id"]
            assert summary["offers_pending"][0]["offer_id"] == offer["offer_id"]
            assert summary["open_risk_count"] == 0
            assert summary["interviews_awaiting_review"] == []
            print("PASS search + workspace summary")

            # 11. backup + final status
            backup = await call("workspace_backup")
            assert backup["backup_path"].startswith("backups/")
            final = await call("workspace_status")
            assert final["counts"]["applications"] == 1
            assert final["counts"]["evidence"] == 1
            assert final["counts"]["resume_versions"] == 1
            assert final["counts"]["interview_sessions"] == 1
            assert final["counts"]["assignments"] == 1
            assert final["counts"]["offers"] == 1
            assert final["counts"]["risk_records"] == 1
            assert final["candidate_profile_version"] == 2
            print("PASS backup + final status")
            print(f"workspace: {workspace}")
            print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except AssertionError as exc:
        print(f"SMOKE TEST FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
