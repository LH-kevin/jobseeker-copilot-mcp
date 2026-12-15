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
本服务只保存用户确认过的档案、证据、岗位、匹配分析、简历版本、投递与事件、面试与复盘、
笔试作业、Offer 与风险记录，并提供本地检索、汇总与导入导出。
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

    # -- interviews & reviews ---------------------------------------------

    @server.tool(annotations=WRITE)
    def save_interview_session(
        application_id: str,
        round: str | None = None,
        scheduled_date: str | None = None,
        interview_format: str | None = None,
        interviewer: str | None = None,
        status: str | None = None,
        outcome: str | None = None,
        questions: list[Any] | None = None,
        prep_notes: str | None = None,
        notes: str | None = None,
        session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """新建或更新一次面试记录。新建时 round 必填；传 session_id 时按该 ID 更新，
        未传（None）的字段保持原值。
        status: 准备中/已完成/已取消；outcome: 待定/待反馈/进入下一轮/已通过/未通过；
        questions 为对象数组（question 必填，answer/follow_up/improvement 可选）或纯问题字符串。"""
        return call(
            lambda: services.save_interview_session(
                ws,
                application_id=application_id,
                round=round,
                scheduled_date=scheduled_date,
                interview_format=interview_format,
                interviewer=interviewer,
                status=status,
                outcome=outcome,
                questions=questions,
                prep_notes=prep_notes,
                notes=notes,
                session_id=session_id,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def get_interview_session(session_id: str) -> dict[str, Any]:
        """读取一次面试记录（含问题与回答）及其复盘（如有）。"""
        return call(lambda: services.get_interview_session(ws, session_id))

    @server.tool(annotations=WRITE)
    def save_interview_review(
        session_id: str,
        summary: str | None = None,
        strengths: list[str] | None = None,
        evidence_gaps: list[str] | None = None,
        knowledge_gaps: list[str] | None = None,
        structure_issues: list[str] | None = None,
        company_insights: list[str] | None = None,
        hr_followups: list[str] | None = None,
        next_actions: list[str] | None = None,
        practice_questions: list[str] | None = None,
        follow_up_date: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """为一次面试保存复盘（每个面试一份，重复保存按传入字段更新）。"""
        return call(
            lambda: services.save_interview_review(
                ws,
                session_id=session_id,
                summary=summary,
                strengths=strengths,
                evidence_gaps=evidence_gaps,
                knowledge_gaps=knowledge_gaps,
                structure_issues=structure_issues,
                company_insights=company_insights,
                hr_followups=hr_followups,
                next_actions=next_actions,
                practice_questions=practice_questions,
                follow_up_date=follow_up_date,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def list_interview_sessions(
        application_id: str = "",
        status: str = "",
        outcome: str = "",
        query: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """列出面试摘要（公司、岗位、轮次、日期、状态、是否有复盘），不含问题与复盘正文。"""
        return call(
            lambda: services.list_interview_sessions(
                ws,
                application_id=application_id,
                status=status,
                outcome=outcome,
                query=query,
                limit=limit,
            )
        )

    # -- take-home assignments --------------------------------------------

    @server.tool(annotations=WRITE)
    def save_assignment(
        application_id: str,
        title: str,
        requirements: str = "",
        rules: str = "",
        deadline: str = "",
        estimated_hours: str = "",
        deliverables: list[str] | None = None,
        ip_risks: list[str] | None = None,
        status: str = "待评估",
        notes: str = "",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """保存一条笔试/面试作业记录。status: 待评估/已接受/进行中/已提交/已放弃/已拒绝。"""
        return call(
            lambda: services.save_assignment(
                ws,
                application_id=application_id,
                title=title,
                requirements=requirements,
                rules=rules,
                deadline=deadline,
                estimated_hours=estimated_hours,
                deliverables=deliverables,
                ip_risks=ip_risks,
                status=status,
                notes=notes,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=WRITE)
    def update_assignment(
        task_id: str,
        patch: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """局部更新面试作业：title、requirements、rules、deadline、estimated_hours、
        deliverables、ip_risks、status、notes。"""
        return call(
            lambda: services.update_assignment(ws, task_id, patch, idempotency_key=idempotency_key)
        )

    @server.tool(annotations=READ_ONLY)
    def get_assignment(task_id: str) -> dict[str, Any]:
        """按 task_id 读取面试作业完整记录。"""
        return call(lambda: services.get_assignment(ws, task_id))

    # -- offers ------------------------------------------------------------

    @server.tool(annotations=WRITE)
    def save_offer(
        application_id: str,
        offer_id: str | None = None,
        contract_entity: str | None = None,
        source_type: str | None = None,
        base_monthly: float | None = None,
        fixed_months: float | None = None,
        probation_monthly: float | None = None,
        probation_months: float | None = None,
        bonus_conservative: float | None = None,
        bonus_neutral: float | None = None,
        bonus_optimistic: float | None = None,
        equity_text: str | None = None,
        social_insurance: str | None = None,
        location: str | None = None,
        work_hours: str | None = None,
        role_duties: str | None = None,
        reporting: str | None = None,
        growth: str | None = None,
        restrictive_clauses: str | None = None,
        risks: str | None = None,
        pending_confirmations: list[str] | None = None,
        received_date: str | None = None,
        reply_deadline: str | None = None,
        status: str | None = None,
        analysis_summary: str | None = None,
        notes: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """新建或更新 Offer 记录（传 offer_id 时更新，未传的字段保持原值）。
        金额为人民币元、税前；fixed_months 默认 12；bonus_* 为保守/中性/乐观年度浮动现金；
        equity_text 仅文字记录，不折算现金。source_type: 书面 Offer/口头承诺/JD 信息/待核实；
        status: 已收到/考虑中/已接受/已拒绝/已过期/已撤回。"""
        return call(
            lambda: services.save_offer(
                ws,
                application_id=application_id,
                offer_id=offer_id,
                contract_entity=contract_entity,
                source_type=source_type,
                base_monthly=base_monthly,
                fixed_months=fixed_months,
                probation_monthly=probation_monthly,
                probation_months=probation_months,
                bonus_conservative=bonus_conservative,
                bonus_neutral=bonus_neutral,
                bonus_optimistic=bonus_optimistic,
                equity_text=equity_text,
                social_insurance=social_insurance,
                location=location,
                work_hours=work_hours,
                role_duties=role_duties,
                reporting=reporting,
                growth=growth,
                restrictive_clauses=restrictive_clauses,
                risks=risks,
                pending_confirmations=pending_confirmations,
                received_date=received_date,
                reply_deadline=reply_deadline,
                status=status,
                analysis_summary=analysis_summary,
                notes=notes,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def get_offer(offer_id: str) -> dict[str, Any]:
        """按 offer_id 读取 Offer 完整记录。"""
        return call(lambda: services.get_offer(ws, offer_id))

    @server.tool(annotations=READ_ONLY)
    def compare_offers(
        offer_ids: list[str] | None = None,
        application_id: str = "",
        include_analysis: bool = True,
    ) -> dict[str, Any]:
        """并排比较已保存的 Offer（不传 offer_ids 时取该投递的全部 Offer，都不传时取最近 20 条）。
        只做确定性税前算术：固定年薪 = base_monthly × fixed_months，年度现金 = 固定年薪 + 情景浮动；
        不排名、不打分、不折算股权；分析结论读取 analysis_summary。"""
        return call(
            lambda: services.compare_offers(
                ws, offer_ids=offer_ids, application_id=application_id, include_analysis=include_analysis
            )
        )

    # -- risk records ------------------------------------------------------

    @server.tool(annotations=WRITE)
    def save_risk_record(
        target_type: str,
        signal: str,
        target_id: str = "",
        evidence: str = "",
        source_url: str = "",
        level: str = "未知",
        verification_status: str = "待核查",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """保存一条招聘风险信号（不直接定性为诈骗或违法，只记录信号、证据与核查状态）。
        target_type: job/application/offer/company/other（前三种必须带已存在的 target_id）；
        level: 未知/低/中/高；verification_status: 待核查/需要核实/已核实/无法核实。"""
        return call(
            lambda: services.save_risk_record(
                ws,
                target_type=target_type,
                target_id=target_id,
                signal=signal,
                evidence=evidence,
                source_url=source_url,
                level=level,
                verification_status=verification_status,
                idempotency_key=idempotency_key,
            )
        )

    @server.tool(annotations=READ_ONLY)
    def list_risk_records(
        target_type: str = "",
        target_id: str = "",
        level: str = "",
        verification_status: str = "",
        disposal_status: str = "",
        query: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """按对象、等级、核查状态、处置状态或关键词列出风险记录（含证据与处置内容）。"""
        return call(
            lambda: services.list_risk_records(
                ws,
                target_type=target_type,
                target_id=target_id,
                level=level,
                verification_status=verification_status,
                disposal_status=disposal_status,
                query=query,
                limit=limit,
            )
        )

    @server.tool(annotations=WRITE)
    def update_risk_resolution(
        risk_id: str,
        disposal_status: str | None = None,
        resolution: str | None = None,
        verification_status: str | None = None,
        resolved_at: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """更新风险记录的处置结果。disposal_status: 未处理/跟进中/已处置/已忽略；
        标记为已处置/已忽略且未传 resolved_at 时自动记当天日期，重新打开时清空。"""
        return call(
            lambda: services.update_risk_resolution(
                ws,
                risk_id,
                disposal_status=disposal_status,
                resolution=resolution,
                verification_status=verification_status,
                resolved_at=resolved_at,
                idempotency_key=idempotency_key,
            )
        )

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

    # -- local search & summary -------------------------------------------

    @server.tool(annotations=READ_ONLY)
    def search_workspace(
        query: str,
        object_types: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """在工作区全部记录中做关键词检索（返回短摘要片段，不返回全文）。
        object_types 可选：evidence, jobs, job_assessments, resume_versions, applications,
        interview_sessions, interview_reviews, assignments, offers, risk_records；不传则全部。"""
        return call(
            lambda: services.search_workspace(ws, query=query, object_types=object_types, limit=limit)
        )

    @server.tool(annotations=READ_ONLY)
    def get_workspace_summary(days: int = 7) -> dict[str, Any]:
        """汇总工作区：各类数量、投递状态分布、未来 days 天内到期的跟进/面试/面试作业、
        待决 Offer 与未处理风险信号。只读汇总，不做判断。"""
        return call(lambda: services.get_workspace_summary(ws, days=days))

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
