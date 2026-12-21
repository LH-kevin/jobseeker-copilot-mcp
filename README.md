# JobSeeker Copilot MCP Server

[JobSeeker Copilot](./skills/jobseeker-copilot/SKILL.md)（本仓库内置 v0.3.3）的本地工具层与持久化组件：把「候选人档案 / 证据 / 岗位 / 匹配分析 / 简历版本 / 投递记录 / 面试与复盘 / 笔试作业 / Offer / 风险记录」暴露为标准 MCP 工具，让 Codex、Claude Code、WorkBuddy、DeepSeek Harness 等支持 MCP 的宿主读写**同一份由用户控制的本地数据**。

- **本地优先**：数据只存在用户指定的工作区（SQLite + 私有文件），不依赖云端账号，不含任何自动上传。
- **只做工具，不做判断**：意图识别、工作流编排、求职判断仍由 Skill 完成；本服务只负责校验、读写、导入导出。
- **不代替用户行动**：没有登录招聘网站、自动投递、自动私信、自动提交测评或接受 Offer 的工具。
- **不提供通用能力**：没有任意文件读写、Shell、任意 SQL、通用网络抓取工具。

> 实现状态：P1 + P2 + P3 已全部实现（42 个工具，schema v3，服务版本 0.3.0），配套 Skill 为 v0.3.3（`skills/jobseeker-copilot/`）。已通过 66 个单元测试与官方 MCP 客户端的 STDIO 端到端冒烟测试；P4 四宿主实测进度 1/4（WorkBuddy 已实测通过），其余见「Roadmap」。

## 仓库内容

```text
jobseeker-copilot-mcp/
├─ src/jobseeker_mcp/        # MCP 服务：STDIO + SQLite，42 个工具
├─ scripts/                  # STDIO 与宿主配置级冒烟脚本
├─ tests/                    # 66 个单元测试
└─ skills/jobseeker-copilot/ # 配套 Skill v0.3.3（Agent Skills 标准，纯 Markdown，无脚本）
```

分工：Skill 负责意图识别、工作流编排和求职判断；本 MCP 只负责校验、读写、导入导出。Skill 的 §6.1 约定了两者的联动方式——当宿主挂载了本服务的工具时，用户一句「投了 XX」「HR 回了」或一张岗位截图即可自动落库，不再让用户按字段填表。

## 快速开始

要求 Python 3.11+。

```bash
# 1. 创建环境并安装（开发模式）
uv venv .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"   # Windows
# uv pip install --python .venv/bin/python -e ".[dev]"          # macOS / Linux

# 2. 运行（STDIO，stdout 仅用于 MCP 协议）
.venv/Scripts/python.exe -m jobseeker_mcp --workspace "D:/JobSeekerCopilotData"
```

工作区路径也可以用环境变量 `JOBSEEKER_MCP_WORKSPACE` 指定；都不传时使用默认的本地目录（Windows 为 `%LOCALAPPDATA%\JobSeekerCopilot\JobSeekerCopilotData`）。不建议放在网络盘或云同步目录。

首次调用任意工具前，先让客户端调用 `workspace_initialize`（幂等，不会覆盖已有数据）。

### 宿主配置示例

通用 `mcpServers` JSON（WorkBuddy / Claude Code / 多数客户端）：

```json
{
  "mcpServers": {
    "jobseeker-copilot": {
      "command": "E:/path/to/jobseeker-copilot-mcp/.venv/Scripts/python.exe",
      "args": ["-m", "jobseeker_mcp", "--workspace", "D:/JobSeekerCopilotData"],
      "env": { "PYTHONPATH": "E:/path/to/jobseeker-copilot-mcp/src" }
    }
  }
}
```

若已 `pip install -e .`，可省略 `PYTHONPATH`，直接用控制台脚本：

```json
{
  "mcpServers": {
    "jobseeker-copilot": {
      "command": "E:/path/to/jobseeker-copilot-mcp/.venv/Scripts/jobseeker-copilot-mcp.exe",
      "args": ["--workspace", "D:/JobSeekerCopilotData"]
    }
  }
}
```

Codex (`~/.codex/config.toml`)：

```toml
[mcp_servers.jobseeker-copilot]
command = "E:/path/to/jobseeker-copilot-mcp/.venv/Scripts/python.exe"
args = ["-m", "jobseeker_mcp", "--workspace", "D:/JobSeekerCopilotData"]
env = { PYTHONPATH = "E:/path/to/jobseeker-copilot-mcp/src" }
```

> 不同宿主的配置字段与工具注解支持程度不完全一致；请以各宿主实测为准（文档 P4）。

### 安装配套 Skill

把 `skills/jobseeker-copilot/` 整个目录复制到宿主的 Skill 目录（WorkBuddy：`~/.workbuddy/skills/`；Claude Code：`~/.claude/skills/`；Codex：`~/.agents/skills/`），确认 `SKILL.md` 是 `jobseeker-copilot/` 的直接子文件；再按上面的示例配置 MCP。两者都启用后，在对话里说「投了 XX」「HR 回了」即可自动落库。

## 工具清单（42 个）

| 分组 | 工具 | 说明 |
|---|---|---|
| Workspace | `workspace_status` / `workspace_initialize` / `workspace_backup` | 状态、初始化（幂等）、一致性备份 |
| Candidate | `get_candidate_profile` / `update_candidate_profile` / `list_profile_versions` | 档案读写、局部更新、版本历史（不返回全文） |
| Evidence | `add_evidence` / `get_evidence` / `search_evidence` | 证据与来源，五类状态：已确认 / 外部核验 / 合理推断 / 待确认 / 风险信号 |
| Jobs | `save_job` / `get_job` / `search_saved_jobs` / `save_job_assessment` / `get_job_assessment` | 岗位与 JD 快照、核验状态、风险等级、匹配分析 |
| Resume | `save_resume_version` / `get_resume_version` / `list_resume_versions` / `export_resume` | 经用户确认的简历版本（追加式快照、自动版本号、可关联岗位与证据），默认不返回正文 |
| Applications | `create_application` / `update_application` / `list_applications` / `record_application_event` / `list_application_events` | 投递记录与追加式事件历史，可经 `resume_id` 关联所用简历版本 |
| Interviews | `save_interview_session` / `get_interview_session` / `save_interview_review` / `list_interview_sessions` | 面试轮次、准备材料、问题与回答（按 session 新建或更新），每场面试一份复盘（优势 / 证据缺口 / 知识缺口 / 结构问题 / 追问 / 下一步） |
| Assignments | `save_assignment` / `update_assignment` / `get_assignment` | 笔试与面试作业：要求、规则、截止时间、预计工时、交付物、IP / 保密风险 |
| Offers | `save_offer` / `get_offer` / `compare_offers` | 结构化 Offer 条件（合同主体、固定与浮动薪酬、试用期、条款）+ 只做确定性税前算术的并排比较 |
| Risk | `save_risk_record` / `list_risk_records` / `update_risk_resolution` | 招聘风险信号、证据、等级、核查状态与处置记录（不直接定性） |
| Search / Summary | `search_workspace` / `get_workspace_summary` | 全工作区关键词检索（只返回 100 字内片段）；只读汇总：数量、投递状态分布、到期跟进 / 面试 / 作业、待决 Offer、未处理风险 |
| Import / Export | `export_candidate_profile` / `import_candidate_profile` / `export_application_tracker` / `import_application_tracker` | 兼容 Skill 的 Markdown 档案与 CSV 投递表模板 |

写入类工具支持可选的 `idempotency_key`：相同 key 重试返回首次结果（`idempotent_replay: true`），不会重复创建记录。可预期的领域错误以 `{"ok": false, "error": {"code": ..., "message": ...}}` 返回，错误码：`WORKSPACE_NOT_INITIALIZED`、`WORKSPACE_BUSY`、`CONFLICT`、`NOT_FOUND`、`VALIDATION_ERROR`。

### Resume 组的边界

- **不生成、不改写内容**：正文由 Skill / Host 生成并先向用户展示；`save_resume_version` 必须传 `confirmed_by_user=true`，否则拒绝保存（校验的是真实布尔值，字符串 `"true"` 也会拒绝）。
- **追加式、不可变**：每次保存生成新 `resume_id`，同一 `title + job_id` 下 `version` 自动递增；旧版本与其快照文件保持不变。
- **可追溯**：`linked_experiences` 记录所依据的经历/项目，`linked_evidence_ids` 逐条校验必须已存在于 `evidence` 表；`job_id` 必须已存在；保存时记录正文 `sha256`。
- **最小暴露**：返回结果、列表与导出默认都不含正文；`get_resume_version` / `export_resume` 只有显式 `include_content=true` 才返回全文。
- **原样导出**：`export_resume` 把快照写到 `exports/resumes/<resume_id>.md|.txt`，字节数与 `sha256` 与保存时一致。

### 面试、作业、Offer、风险与汇总的边界

- **面试**：新建时 `round` 必填；更新传 `session_id`，未传（`None`）的字段保持原值。`questions` 接受对象数组或纯字符串，统一存为 `{question, answer, follow_up, improvement}`。每场面试最多一份复盘，重复保存按传入字段更新；`status` / `outcome` 限定在受控词表内。
- **作业**：`save_assignment` 只新建，`update_assignment` 做字段级局部更新（含 `status`）；均必须指向已存在的投递记录。
- **Offer**：金额为人民币元、税前；`fixed_months` 默认 12。`compare_offers` 只做确定性算术（`固定年薪 = base_monthly × fixed_months`，`年度现金 = 固定年薪 + 保守/中性/乐观浮动`），**不排名、不打分、不折算股权**，并返回 `missing_fields` 提示缺失项；分析结论由 Skill/Host 写入 `analysis_summary`。
- **风险**：只记录信号、证据、等级、核查状态与处置，不直接定性为诈骗或违法；`target_type` 为 `job` / `application` / `offer` 时 `target_id` 必须已存在。标记 `已处置` / `已忽略` 且未传日期时自动记当天，重新打开（`未处理` / `跟进中`）时清空 `resolved_at`。
- **检索与汇总**：`search_workspace` 覆盖 10 类对象，转义 `%` / `_` / `\`，只返回 100 字以内片段，不返回全文；`get_workspace_summary(days)` 为只读聚合，窗口 1–90 天，逾期项带 `overdue` / `reply_overdue` 标记，不做任何判断或建议。

## 工作区与数据模型

```
JobSeekerCopilotData/
├─ database/jobseeker.sqlite3     # WAL 模式、foreign_keys=ON、busy_timeout=5s
├─ artifacts/{resumes,interviews,assignments,offers}/  # resumes/ 存每个已确认版本的正文快照
├─ imports/                       # 导入工具的受限目录
├─ exports/                       # 导出文件（exports/resumes/<resume_id>.md|.txt）
├─ backups/                       # workspace_backup 产物
└─ workspace.json                 # workspace_id / schema_version / created_at
```

SQLite 表：`schema_migrations`、`candidate_profile`、`profile_versions`、`evidence`、`jobs`、`job_assessments`、`resume_versions`、`applications`（含 `resume_id`）、`application_events`、`interview_sessions`、`interview_reviews`、`assignments`、`offers`、`risk_records`、`audit_events`、`idempotency_keys`。schema 当前版本为 3；旧工作区在 `workspace_initialize` 时自动执行缺失的 v2 / v3 迁移（v2：`resume_versions` 表与 `applications.resume_id`；v3：`interview_sessions` / `interview_reviews` / `assignments` / `offers` / `risk_records` 五张表），不改动既有记录。

关键约束与设计取舍：

- **并发**：写入统一 `BEGIN IMMEDIATE` + 短事务；锁冲突返回 `WORKSPACE_BUSY`，唯一性冲突返回 `CONFLICT`，不静默覆盖。迁移在独占事务中执行，天然形成跨进程迁移互斥。
- **版本化**：档案每次更新生成 `profile_versions` 新版本；简历每个已确认版本是不可变快照，版本号按 `title + job_id` 递增；投递变更追加 `application_events`；面试 / 复盘 / 作业 / Offer 的新建与更新、风险处置与导入均写 `audit_events`（只记摘要，不记敏感全文）。
- **导入不覆盖**：Markdown / CSV 导入默认 `dry_run=true`，先报告新增 / 变更 / 冲突；CSV 冲突按 `on_conflict=skip|update` 显式处理。
- **不锁定**：导出始终按 Skill 原模板字段输出，`candidate-profile.md` 与 `application-tracker.csv` 可脱离数据库独立使用。
- **路径约束**：导入只读取工作区 `imports/` 下文件，或在参数里直接传文本；工具不接受任意绝对路径。

## 测试与验收

```bash
# 单元测试（66 项）
.venv/Scripts/python.exe -m pytest -q

# STDIO 端到端冒烟：真实子进程 + 官方 MCP 客户端，列出 42 个工具并跑通主要流程
.venv/Scripts/python.exe scripts/smoke_stdio.py

# 宿主配置级冒烟：按宿主 mcp.json 里的实际条目启动（从无关工作目录，验证不依赖 cwd），
# 检查工具发现、workspace_initialize 与只读汇总；不会写入示例数据
.venv/Scripts/python.exe scripts/smoke_host_config.py --config "C:/Users/<you>/.workbuddy/mcp.json" --server jobseeker-copilot
```

测试覆盖：工作区幂等初始化与备份、路径越界拒绝、档案补丁与版本、Markdown 往返、证据状态约束、岗位更新不清空 JD 快照、匹配分析、简历版本确认门槛与追加式版本号、证据/岗位关联校验、正文默认隐藏、原样导出校验、投递创建/更新/事件与简历关联、面试新建/局部更新/问题归一化与复盘 upsert、作业局部更新与状态约束、Offer 必填/范围校验与比较算术、风险对象存在性校验与处置日期自动维护、全库检索的类型过滤/排序/通配符转义与片段截断、汇总窗口与逾期标记、v1 工作区就地迁移到最新 schema、幂等键重放、CSV 导出与导入 dry-run / 冲突 skip|update、多线程并发写入不丢记录。

## 范围与 Roadmap

已实现（P1 + P2 + P3）：工作区、SQLite schema / 迁移 / 仓储、Pydantic 校验、默认脱敏的审计与错误、STDIO 启动，Candidate / Evidence / Jobs / Resume / Applications / Interviews / Assignments / Offers / Risk / Search & Summary 全部 42 个工具，Markdown 与 CSV 导入导出。

尚未实现（架构文档后续阶段）：

- P4：**WorkBuddy 实测通过**（2026-12-15）：`~/.workbuddy/mcp.json` 写入 `jobseeker-copilot`，Trust 后在真实新会话调用 `mcp__jobseeker-copilot__workspace_status`，返回 `initialized: true`、`schema_version: 3`、`app_version: 0.3.0`、`warnings: []`（全新工作区，所有表均为空）；此前已由 `smoke_host_config.py` 完成配置级冒烟。注意：`mcp-approvals.json` 的信任记录绑定服务配置指纹，修改 `mcp.json` 里该服务的 command / args / env（例如改工作区路径）后旧 Trust 失效，需在「连接器管理 → 自定义连接器」重新信任一次，新会话才会重新挂出 42 个工具。Claude Code / Codex / DeepSeek Harness 待逐个配置；多进程迁移锁与备份恢复演练待做。
- 可选只读 Resources（`jobseeker://...`）与 MCP Prompts 不进入核心路径。
- 数据库级加密（SQLCipher）不在范围内，建议依赖操作系统磁盘加密。

## License

MIT
