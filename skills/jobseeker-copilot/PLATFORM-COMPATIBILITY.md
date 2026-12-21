# 平台兼容与安装说明

本文件仅说明安装位置和宿主能力边界，不包含任何平台专属求职逻辑。

| 平台 | 推荐接入方式 | 注意事项 |
|---|---|---|
| Claude Code | 项目 `.claude/skills/`；个人 `~/.claude/skills/` | 确保目录名与 frontmatter `name` 一致 |
| Codex | 项目 `.agents/skills/`；个人 `~/.agents/skills/` | 确保 Agent 能发现该 Skill 目录 |
| WorkBuddy | 技能中心上传本地技能包 | 导入前检查包结构和客户端安全提示 |
| DeepSeek Harness | 放入已配置的项目/用户/自定义 Skill 根目录 | 启用文件系统 Skill provider；`SKILL.md` 应位于技能目录直接下一级 |
| 其他 Agent | 原生 Agent Skills 搜索路径，或手动提供文件 | 手动提供上下文不等同于原生 Skill 安装 |

## 能力矩阵

| 能力 | Skill 自带 | 是否依赖宿主 |
|---|---:|---:|
| 职业定位和分析框架 | 是 | 否 |
| JD 与简历映射 | 是 | 读取用户材料 |
| 简历与沟通文案 | 是 | 否 |
| 面试题生成和复盘 | 是 | 否 |
| 岗位实时核验 | 否 | 联网搜索 |
| 读取本地简历/PDF | 否 | 文件读取能力 |
| 浏览器自动操作 | 否 | 浏览器工具与授权 |
| 跨会话长期记忆 | 否 | 宿主记忆或用户维护档案 |
| 定时跟进提醒 | 否 | 日程/自动化能力 |

## 安装后检查

1. Agent 能发现 `jobseeker-copilot`。
2. Agent 能读取 `SKILL.md`。
3. Agent 能按需读取一个 `workflows/` 文件。
4. 在无联网能力时，Agent 能明确降级，不伪称核验。
5. 在无持久化能力时，Agent 能输出可保存的档案/CSV。
6. 用 `tests/acceptance-tests.md` 抽测事实保护、隐私和工具边界。
