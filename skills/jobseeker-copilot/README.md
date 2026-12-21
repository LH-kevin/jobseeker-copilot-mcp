# JobSeeker Copilot

**面向个人求职者的跨平台 AI 求职 Skill**  
版本：0.3.3  
格式：Agent Skills Open Standard  
语言：简体中文（可跟随用户语言切换）

## 目标

帮助求职者完成职业定位、岗位搜索与核验、JD 匹配、简历定制、投递管理、招聘沟通、面试准备与复盘、测评/面试作业分析、薪资与 Offer 评估，以及求职风险和隐私保护。

它不是自动投递机器人，也不保证找到工作。它提供证据驱动的分析和可执行的求职支持，所有关键决定由用户掌握。

## 兼容性设计

本包只使用：
- `SKILL.md` + YAML frontmatter
- Markdown 参考资料、工作流和模板
- 可选 CSV 模板

不依赖特定模型、MCP、API Key、浏览器插件、数据库或某个 Agent 的专有工具名称。

**兼容前提：** 宿主 Agent 必须支持 Agent Skills 格式或允许读取整个 Skill 目录。联网搜索、浏览器、文件系统、持久化和自动化能力由宿主提供，Skill 不会凭空增加这些工具。

## 目录

```text
jobseeker-copilot/
├── SKILL.md
├── README.md
├── references/
├── workflows/
├── templates/
└── tests/
```

关键文件：

- `workflows/resume-tailoring.md` — 简历**写什么**（内容与事实边界）
- `workflows/resume-production.md` — 简历**怎么交**（篇幅、版式、导出、九项硬校验、文件命名）
- `references/resume-principles.md` — 「改前/改后」表达对照，无数字时的四种合法写法
- `tests/acceptance-tests.md` — 安全红线：不编造、不越权、不假装有工具
- `tests/quality-tests.md` — 质量基线：三类产出的必含项与评分校准锚

测试分两类：`acceptance-tests.md` 验证 Skill 不作恶，`quality-tests.md` 验证它做得好。全过前者只能说明输出诚实，不能说明输出有用，两者需同时通过。

## 安装

### Claude Code

项目级：
```text
<project>/.claude/skills/jobseeker-copilot/SKILL.md
```

个人级：
```text
~/.claude/skills/jobseeker-copilot/SKILL.md
```

### OpenAI Codex

项目级：
```text
<project>/.agents/skills/jobseeker-copilot/SKILL.md
```

个人级：
```text
~/.agents/skills/jobseeker-copilot/SKILL.md
```

### WorkBuddy

进入「专家 → 技能 → 添加技能 → 上传技能」，选择本技能包。不同客户端版本可能对压缩包结构有额外要求；若导入失败，按客户端提示调整包结构，不要修改核心 `SKILL.md` 的行为规则。

### DeepSeek Harness

确保当前 Harness 已启用 Skill 文件系统发现能力。将整个 `jobseeker-copilot` 目录放到已配置的项目级、用户级或自定义 Skill 根目录中，并确保 `SKILL.md` 是该目录的直接子文件。不要把技能目录再嵌套一层。

### 其他 Agent

若支持 Agent Skills 标准，将目录放入该 Agent 的 Skill 搜索路径。若不支持原生 Skill 加载，可将 `SKILL.md` 和相关参考文件提供给 Agent 作为上下文；这种方式属于手动兼容，不等于原生安装。

## 首次使用

直接说：
- “帮我判断这个岗位值不值得投。”
- “根据这份 JD 和我的简历做匹配分析。”
- “帮我把这段项目经历改成简历表达，但不要编造。”
- “模拟这个岗位的技术面试。”
- “帮我分析这个 Offer 的真实收入和风险。”
- “我怀疑这个招聘是骗局，帮我核验。”

首次使用不强制填写完整档案。只有任务确实需要时才询问必要信息。

## 隐私说明

求职档案、简历和面试材料可能包含敏感个人信息。上传前建议脱敏；不要把身份证号、银行卡号、验证码、密码、家庭成员隐私或前雇主机密交给不可信的第三方服务。安装前检查 Skill 文件和脚本。本版本不包含可执行脚本，不会自行联网、上传或发送数据。

## 已知限制

- 不保证所有 Agent 都支持相同的目录发现机制。
- 不保证所有宿主都提供联网、浏览器、文件读写和长期记忆。
- 不保证能确认招聘岗位绝对真实；只能基于可访问证据评估风险。
- 不提供法律结论，不代替劳动法律师或当地主管部门。
