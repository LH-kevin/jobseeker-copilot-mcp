# JobSeeker Copilot MCP Server

[JobSeeker Copilot](https://github.com/LH-kevin) Skill 的本地工具层与持久化组件：把「候选人档案 / 证据 / 岗位 / 匹配分析 / 简历版本 / 投递记录」暴露为标准 MCP 工具，让 Codex、Claude Code、WorkBuddy、DeepSeek Harness 等支持 MCP 的宿主读写**同一份由用户控制的本地数据**。

- **本地优先**：数据只存在用户指定的工作区（SQLite + 私有文件），不依赖云端账号，不含任何自动上传。
- **只做工具，不做判断**：意图识别、工作流编排、求职判断仍由 Skill 完成；本服务只负责校验、读写、导入导出。
- **不代替用户行动**：没有登录招聘网站、自动投递、自动私信、自动提交测评或接受 Offer 的工具。
- **不提供通用能力**：没有任意文件读写、Shell、任意 SQL、通用网络抓取工具。

> 实现状态：Phase 0 设计稿 (`JobSeeker_Copilot_MCP_Phase0_Architecture_v0.2`) 的 P1 + P2 MVP，加 P3 的 Resume 组。已通过 43 个单元测试与官方 MCP 客户端的 STDIO 端到端冒烟测试；四个目标 Host 的逐个冒烟（文档 P4）与 P3 其余四组尚未进行，见「Roadmap」。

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

## 工具清单（27 个）

| 分组 | 工具 | 说明 |
|---|---|---|
| Workspace | `workspace_status` / `workspace_initialize` / `workspace_backup` | 状态、初始化（幂等）、一致性备份 |
| Candidate | `get_candidate_profile` / `update_candidate_profile` / `list_profile_versions` | 档案读写、局部更新、版本历史（不返回全文） |
| Evidence | `add_evidence` / `get_evidence` / `search_evidence` | 证据与来源，五类状态：已确认 / 外部核验 / 合理推断 / 待确认 / 风险信号 |
| Jobs | `save_job` / `get_job` / `search_saved_jobs` / `save_job_assessment` / `get_job_assessment` | 岗位与 JD 快照、核验状态、风险等级、匹配分析 |
| Resume | `save_resume_version` / `get_resume_version` / `list_resume_versions` / `export_resume` | 经用户确认的简历版本（追加式快照、自动版本号、可关联岗位与证据），默认不返回正文 |
| Applications | `create_application` / `update_application` / `list_applications` / `record_application_event` / `list_application_events` | 投递记录与追加式事件历史，可经 `resume_id` 关联所用简历版本 |
| Import / Export | `export_candidate_profile` / `import_candidate_profile` / `export_application_tracker` / `import_application_tracker` | 兼容 Skill 的 Markdown 档案与 CSV 投递表模板 |

写入类工具支持可选的 `idempotency_key`：相同 key 重试返回首次结果（`idempotent_replay: true`），不会重复创建记录。可预期的领域错误以 `{"ok": false, "error": {"code": ..., "message": ...}}` 返回，错误码：`WORKSPACE_NOT_INITIALIZED`、`WORKSPACE_BUSY`、`CONFLICT`、`NOT_FOUND`、`VALIDATION_ERROR`。

### Resume 组的边界

- **不生成、不改写内容**：正文由 Skill / Host 生成并先向用户展示；`save_resume_version` 必须传 `confirmed_by_user=true`，否则拒绝保存（校验的是真实布尔值，字符串 `"true"` 也会拒绝）。
- **追加式、不可变**：每次保存生成新 `resume_id`，同一 `title + job_id` 下 `version` 自动递增；旧版本与其快照文件保持不变。
- **可追溯**：`linked_experiences` 记录所依据的经历/项目，`linked_evidence_ids` 逐条校验必须已存在于 `evidence` 表；`job_id` 必须已存在；保存时记录正文 `sha256`。
- **最小暴露**：返回结果、列表与导出默认都不含正文；`get_resume_version` / `export_resume` 只有显式 `include_content=true` 才返回全文。
- **原样导出**：`export_resume` 把快照写到 `exports/resumes/<resume_id>.md|.txt`，字节数与 `sha256` 与保存时一致。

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

SQLite 表：`schema_migrations`、`candidate_profile`、`profile_versions`、`evidence`、`jobs`、`job_assessments`、`resume_versions`、`applications`（含 `resume_id`）、`application_events`、`audit_events`、`idempotency_keys`。schema 当前版本为 2，旧工作区在 `workspace_initialize` 时自动执行 v2 迁移（新增 `resume_versions` 表与 `applications.resume_id` 列，不改动既有记录）。

关键约束与设计取舍：

- **并发**：写入统一 `BEGIN IMMEDIATE` + 短事务；锁冲突返回 `WORKSPACE_BUSY`，唯一性冲突返回 `CONFLICT`，不静默覆盖。迁移在独占事务中执行，天然形成跨进程迁移互斥。
- **版本化**：档案每次更新生成 `profile_versions` 新版本；简历每个已确认版本是不可变快照，版本号按 `title + job_id` 递增；投递变更追加 `application_events`；重要变更写 `audit_events`（只记摘要，不记敏感全文）。
- **导入不覆盖**：Markdown / CSV 导入默认 `dry_run=true`，先报告新增 / 变更 / 冲突；CSV 冲突按 `on_conflict=skip|update` 显式处理。
- **不锁定**：导出始终按 Skill 原模板字段输出，`candidate-profile.md` 与 `application-tracker.csv` 可脱离数据库独立使用。
- **路径约束**：导入只读取工作区 `imports/` 下文件，或在参数里直接传文本；工具不接受任意绝对路径。

## 测试与验收

```bash
# 单元测试（43 项）
.venv/Scripts/python.exe -m pytest -q

# STDIO 端到端冒烟：真实子进程 + 官方 MCP 客户端，列出 27 个工具并跑通主要流程
.venv/Scripts/python.exe scripts/smoke_stdio.py
```

测试覆盖：工作区幂等初始化与备份、路径越界拒绝、档案补丁与版本、Markdown 往返、证据状态约束、岗位更新不清空 JD 快照、匹配分析、简历版本确认门槛与追加式版本号、证据/岗位关联校验、正文默认隐藏、原样导出校验、投递创建/更新/事件与简历关联、幂等键重放、CSV 导出与导入 dry-run / 冲突 skip|update、多线程并发写入不丢记录。

## 范围与 Roadmap

已实现（P1 + P2 MVP + P3 Resume）：工作区、SQLite schema / 迁移 / 仓储、Pydantic 校验、默认脱敏的审计与错误、STDIO 启动、Candidate / Evidence / Jobs / Resume / Applications、Markdown 与 CSV 导入导出。

尚未实现（架构文档后续阶段）：

- P3 其余：Interview Session / Review、Take-home Assignment、Offer 对比、Risk Records、本地检索汇总工具。
- P4：Codex / Claude Code / WorkBuddy / DeepSeek Harness 逐个真实配置与冒烟；多进程迁移锁与备份恢复演练。
- 可选只读 Resources（`jobseeker://...`）与 MCP Prompts 不进入核心路径。
- 数据库级加密（SQLCipher）不在范围内，建议依赖操作系统磁盘加密。

## License

MIT
