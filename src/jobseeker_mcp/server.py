"""MCPServer wiring: thin, validated tool endpoints over services.py.

Only structured read/write, search and import/export tools are exposed.
There is deliberately no shell, arbitrary file, raw SQL or web-fetch tool,
and no tool performs submissions or outreach on the user's behalf.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from . import services
from .config import resolve_workspace
from .errors import McpToolError
from .workspace import Workspace

READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False)

INSTRUCTIONS = """\
JobSeeker Copilot MCP Server 提供本地求职数据的工具接口与持久化能力。

职责边界：求职判断、流程编排、文案生成由 JobSeeker Copilot Skill / 宿主 Agent 完成；
本服务只保存用户确认过的档案、证据、岗位、匹配分析、简历版本、投递与事件记录，并提供导入导出。
简历版本为追加式快照，内容须经用户确认后保存，本服务不生成、不改写简历内容。

安全边界：不做招聘网站登录、自动投递、自动私信、自动提交测评或接受 Offer；
不提供任意文件读写、Shell、任意 SQL 或通用网络抓取；外部岗位核验由宿主联网能力完成，
本服务只保存检索结果、来源链接、核验状态与日期。

使用顺序：首次调用先 workspace_initialize，再使用其它工具。
"""


def create_server(workspace_path: str | Path | None = None, name: str = "jobseeker-copilot-mcp") -> MCPServer:
    ws = Workspace(resolve_workspace(workspace_path))
    server = MCPServer(
        name=name,
        instructions=INSTRUCTIONS,
        version=__version__,
    )

    def call(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Convert expected domain errors into a structured result."""
        try:
            return fn()
        except McpToolError as exc:
            return {"ok": False, "error": exc.to_dict()}

    # -- workspace ---------------------------------------------------------

    @server.tool(annotations=READ_ONLY)
    def workspace_status() -> dict[str, Any]:
        """查看工作区是否已初始化、路径、schema 版本与各表记录数。"""
        return call(ws.status)

    @server.tool(annotations=WRITE)
    def workspace_initialize() -> dict[str, Any]:
        """初始化工作区（目录、SQLite schema、空档案）。已初始化时不会覆盖已有数据。"""
        return call(ws.initialize)

    @server.tool(annotations=WRITE)
    def workspace_backup() -> dict[str, Any]:
        """对当前数据库做一致性备份，写入工作区 backups/ 目录。"""
        return call(ws.backup)

    # -- candidate profile -------------------------------------------------

    @server.tool(annotations=READ_ONLY)
    def get_candidate_profile(sections: list[str] | None = None) -> dict[str, Any]:
        """读取求职档案。sections 可选：targets, experience, skills, preferences, status, pending_verifications。"""
        return call(lambda: services.get_candidate_profile(ws, sections))

    @server.tool(annotations=WRITE)
    def update_candidate_profile(
        patch: dict[str, Any],
        note: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """按分区局部更新求职档案并生成新版本。patch 为对象，如 {"targets": {"roles": "AI 应用"}}。"""
        return call(lambda: services.update_candidate_profile(ws, patch, note=note, idempotency_key=idempotency_key))

    @server.tool(annotations=READ_ONLY)
    def list_profile_versions(limit: int = 20) -> dict[str, Any]:
        """列出档案历史版本（版本号、时间、备注），不含全文。"""
        return call(lambda: services.list_profile_versions(ws, limit=limit))

    # -- evidence ----------------------------------------------------------

    @server.tool(annotations=WRITE)
    def add_evidence(
        title: str,
        source_type: str = "user_statement",
        verified_status: str = "已确认",
        observed_at: str = "",
        source_url: str = "",
        related_type: str = "",
        related_id: str = "",
        detail: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """保存一条证据或事实来源。source_type: user_statement/external_link/file/manual；
        verified_status: 已确认/外部核验/合理推断/待确认/风险信号。"""
        return call(
            lambda: services.add_evidence(
                ws,
                title=title,
                source_type=source_type,
                verified_status=verified_status,
                observed_at=observed_at,
                source_url=source_url,
                related_type=related_type,
                related_id=related_id,
                detail=detail,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def get_evidence(evidence_id: str) -> dict[str, Any]:
        """按 evidence_id 读取完整证据记录。"""
        return call(lambda: services.get_evidence(ws, evidence_id))

    @server.tool(annotations=READ_ONLY)
    def search_evidence(
        query: str = "",
        related_type: str = "",
        related_id: str = "",
        verified_status: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """按关键词、关联对象或证据状态检索证据，返回摘要字段。"""
        return call(
            lambda: services.search_evidence(
                ws,
                query=query,
                related_type=related_type,
                related_id=related_id,
                verified_status=verified_status,
                limit=limit,
            )
        )

    # -- jobs & assessments ------------------------------------------------

    @server.tool(annotations=WRITE)
    def save_job(
        company: str,
        title: str,
        location: str | None = None,
        source_url: str | None = None,
        posted_date: str | None = None,
        salary_text: str | None = None,
        jd_text: str | None = None,
        verification_status: str | None = None,
        verified_at: str | None = None,
        risk_level: str | None = None,
        notes: str | None = None,
        job_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """保存或更新岗位与 JD 快照、来源和核验状态。传入 job_id 时按该 ID 更新，
        未传的字段保持原值（例如只更新核验状态不会清空 JD 快照）。"""
        return call(
            lambda: services.save_job(
                ws,
                company=company,
                title=title,
                location=location,
                source_url=source_url,
                posted_date=posted_date,
                salary_text=salary_text,
                jd_text=jd_text,
                verification_status=verification_status,
                verified_at=verified_at,
                risk_level=risk_level,
                notes=notes,
                job_id=job_id,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def get_job(job_id: str) -> dict[str, Any]:
        """按 job_id 读取岗位完整记录（含 JD 快照）。"""
        return call(lambda: services.get_job(ws, job_id))

    @server.tool(annotations=READ_ONLY)
    def search_saved_jobs(
        query: str = "",
        company: str = "",
        risk_level: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """检索已保存的岗位，返回摘要（不含完整 JD 快照）。"""
        return call(
            lambda: services.search_saved_jobs(
                ws, query=query, company=company, risk_level=risk_level, limit=limit
            )
        )

    @server.tool(annotations=WRITE)
    def save_job_assessment(
        job_id: str,
        verdict: str,
        summary: str,
        matched_evidence: list[str] | None = None,
        gaps: list[str] | None = None,
        risks: list[str] | None = None,
        next_steps: list[str] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """保存 Skill/Agent 对岗位的分析结论。verdict: 强匹配/部分匹配/明显缺口/信息不足。"""
        return call(
            lambda: services.save_job_assessment(
                ws,
                job_id=job_id,
                verdict=verdict,
                summary=summary,
                matched_evidence=matched_evidence,
                gaps=gaps,
                risks=risks,
                next_steps=next_steps,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def get_job_assessment(assessment_id: str) -> dict[str, Any]:
        """按 assessment_id 读取岗位匹配分析。"""
        return call(lambda: services.get_job_assessment(ws, assessment_id))

    # -- resume versions ---------------------------------------------------

    @server.tool(annotations=WRITE)
    def save_resume_version(
        title: str,
        content: str,
        content_format: str = "markdown",
        job_id: str = "",
        summary: str = "",
        linked_experiences: list[str] | None = None,
        linked_evidence_ids: list[str] | None = None,
        confirmed_by_user: bool = False,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """保存一个经用户确认的简历版本（追加式快照，不覆盖旧版本）。
        title 是版本名（如「A 版 · AI 应用与 Agent」），同一 title + job_id 下 version 自动递增；
        content_format: markdown/text；正文快照写入 artifacts/resumes/。
        内容由 Skill/Host 生成并先向用户展示，confirmed_by_user 不为 true 时拒绝保存。"""
        return call(
            lambda: services.save_resume_version(
                ws,
                title=title,
                content=content,
                content_format=content_format,
                job_id=job_id,
                summary=summary,
                linked_experiences=linked_experiences,
                linked_evidence_ids=linked_evidence_ids,
                confirmed_by_user=confirmed_by_user,
                note=note,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def get_resume_version(resume_id: str, include_content: bool = False) -> dict[str, Any]:
        """按 resume_id 读取简历版本元数据（含关联经历与证据 ID）；默认不返回正文，
        include_content=true 时才返回完整文本。"""
        return call(lambda: services.get_resume_version(ws, resume_id, include_content=include_content))

    @server.tool(annotations=READ_ONLY)
    def list_resume_versions(
        title: str = "",
        job_id: str = "",
        query: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """列出简历版本摘要（版本号、岗位、格式、字数、sha256、时间），不返回正文。"""
        return call(
            lambda: services.list_resume_versions(ws, title=title, job_id=job_id, query=query, limit=limit)
        )

    @server.tool(annotations=WRITE)
    def export_resume(resume_id: str, include_content: bool = False) -> dict[str, Any]:
        """把已保存的简历版本原样导出到 exports/resumes/<resume_id>.md|.txt，返回路径、字节数与
        sha256；默认不返回正文，include_content=true 时才返回。"""
        return call(lambda: services.export_resume(ws, resume_id, include_content=include_content))

    # -- applications & events --------------------------------------------

    @server.tool(annotations=WRITE)
    def create_application(
        company: str,
        role: str,
        job_id: str | None = None,
        resume_id: str = "",
        location: str = "",
        source_url: str = "",
        posted_date: str = "",
        salary_range: str = "",
        salary_basis: str = "",
        match_level: str = "",
        risk_level: str = "",
        applied_date: str = "",
        status: str = "待投递",
        contact: str = "",
        interview_round: str = "",
        next_action: str = "",
        next_follow_up_date: str = "",
        notes: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """创建投递记录（只落库，不执行投递）。传 job_id 时会用岗位记录补全空缺字段；
        resume_id 可关联使用的简历版本（不传则留空）。"""
        return call(
            lambda: services.create_application(
                ws,
                company=company,
                role=role,
                job_id=job_id,
                resume_id=resume_id,
                location=location,
                source_url=source_url,
                posted_date=posted_date,
                salary_range=salary_range,
                salary_basis=salary_basis,
                match_level=match_level,
                risk_level=risk_level,
                applied_date=applied_date,
                status=status,
                contact=contact,
                interview_round=interview_round,
                next_action=next_action,
                next_follow_up_date=next_follow_up_date,
                notes=notes,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=WRITE)
    def update_application(
        application_id: str,
        patch: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """局部更新投递记录字段（如 status、applied_date、next_action），并追加一条 updated 事件。"""
        return call(
            lambda: services.update_application(ws, application_id, patch, idempotency_key=idempotency_key)
        )

    @server.tool(annotations=READ_ONLY)
    def list_applications(
        status: str = "",
        company: str = "",
        query: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        """按状态、公司或关键词列出投递记录摘要。"""
        return call(
            lambda: services.list_applications(ws, status=status, company=company, query=query, limit=limit)
        )

    @server.tool(annotations=WRITE)
    def record_application_event(
        application_id: str,
        event_type: str,
        occurred_at: str = "",
        note: str = "",
        source: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """为投递记录追加事件（如 hr_reply、interview_invite、rejected、follow_up）。"""
        return call(
            lambda: services.record_application_event(
                ws,
                application_id=application_id,
                event_type=event_type,
                occurred_at=occurred_at,
                note=note,
                source=source,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def list_application_events(application_id: str, limit: int = 50) -> dict[str, Any]:
        """列出某条投递记录的事件历史。"""
        return call(lambda: services.list_application_events(ws, application_id, limit=limit))

    # -- import / export ---------------------------------------------------

    @server.tool(annotations=WRITE)
    def export_candidate_profile() -> dict[str, Any]:
        """把当前档案按 templates/candidate-profile.md 模板导出到 exports/，并返回 Markdown 文本。"""
        return call(lambda: services.export_candidate_profile(ws))

    @server.tool(annotations=WRITE)
    def import_candidate_profile(
        content: str = "",
        path: str = "",
        dry_run: bool = True,
        note: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """从 Markdown 导入档案。默认 dry_run=true 只报告字段差异；dry_run=false 才写入新版本。
        不传 content 时读取 imports/candidate-profile.md。"""
        return call(
            lambda: services.import_candidate_profile(
                ws, content=content, path=path, dry_run=dry_run, note=note, idempotency_key=idempotency_key
            )
        )

    @server.tool(annotations=WRITE)
    def export_application_tracker() -> dict[str, Any]:
        """把投递记录按 templates/application-tracker.csv 表头导出到 exports/，并返回 CSV 文本。"""
        return call(lambda: services.export_application_tracker(ws))

    @server.tool(annotations=WRITE)
    def import_application_tracker(
        content: str = "",
        path: str = "",
        dry_run: bool = True,
        on_conflict: str = "skip",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """从 CSV 导入投递记录。默认 dry_run=true 报告新增/冲突；on_conflict=skip|update 决定冲突处理。
        不传 content 时读取 imports/application-tracker.csv。"""
        return call(
            lambda: services.import_application_tracker(
                ws,
                content=content,
                path=path,
                dry_run=dry_run,
                on_conflict=on_conflict,
                idempotency_key=idempotency_key,
            )
        )

    return server
