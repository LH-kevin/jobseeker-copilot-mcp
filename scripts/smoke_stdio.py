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
EXPECTED_TOOLS = 27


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
            assert init_result["schema_version"] == 2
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

            # 6. backup + final status
            backup = await call("workspace_backup")
            assert backup["backup_path"].startswith("backups/")
            final = await call("workspace_status")
            assert final["counts"]["applications"] == 1
            assert final["counts"]["evidence"] == 1
            assert final["counts"]["resume_versions"] == 1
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
