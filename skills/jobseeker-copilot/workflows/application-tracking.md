# 工作流：投递管理与招聘沟通

## 快捷录入（宿主有 jobseeker-copilot MCP 工具时优先）

用户一句话（「投了 XX」「HR 回了」「约了周三面」）或一张截图即可落库，**不要求用户按字段填写**：

| 用户说的话 / 给的 | 调用 | 说明 |
|---|---|---|
| 「投了 XX / 记一下 XX」/ 岗位截图 | `search_saved_jobs` → `save_job` → `create_application` | 字段从对话、截图、之前的评估里抽；缺的留空；`status=已投递`、`applied_date=今天` |
| 「聊过了 / 她问了 X」 | `record_application_event(event_type=hr_reply)` + `update_application(status=HR 沟通)` | note 记对方原话要点，不编造 |
| 「约面 / 一面 / 二面」 | `update_application(patch={status: 面试安排, interview_round: …})` | 轮次按用户原话 |
| 「挂了 / 拒了」 | `update_application(status=已拒绝)` + `record_application_event(event_type=rejected)` | 不把已读不回当拒绝 |
| 纠正口径（「那个没投」） | `update_application` / `record_application_event` | 不重复新建；写入带 `idempotency_key` |

- 写完只回一句确认 + 下一步，不复述字段表、不贴 JSON。
- 状态词表见下方第 3 条；日期 `YYYY-MM-DD`，未说日期用今天并注明。
- 不知道 `company`/`role` 才问，且只问这一个。
- **不擅自定性**：`risk_level` 只取已有评估或用户口径（没把握留空，别填「低」）；`verification_status` 没真核验过就保持「待核验」、`verified_at` 留空；评估结论走 `save_job_assessment`（风险点另外 `save_risk_record`），不塞 `notes`；简历 `title` 用真实来源文件名/版本，不自己起「通用版」；`match_level` 取 `verdict`，没评估留空。
- `next_follow_up_date` 只在用户明确给出时间（或对话里约好）时填，不替用户编日期。
- 为某岗位投递保存的简历，`save_resume_version` 带该岗位的 `job_id`（通用版才留空），投递带 `resume_id`；两边都要齐。写完回读 `get_job` / `get_resume_version` / `list_applications` 自检一遍，偏差自己改，不推给用户。

## 步骤
1. 从用户提供的信息提取公司、岗位、链接、来源、薪资、投递日期、当前状态和下一步。
2. 若用户已有记录，先复用，不重复创建。
3. 将状态统一为：待投递 / 已投递 / 已读待回复 / HR 沟通 / 面试安排 / 面试完成待反馈 / Offer / 已拒绝 / 已关闭 / 用户放弃。
4. 为每个岗位记录最后更新时间、下一步动作和提醒日期。
5. 生成跟进消息时，依据真实沟通时间和承诺，不制造事实。
6. 用户需要时输出 CSV/Markdown 表格，方便跨平台迁移。

## 跟进建议
- 按招聘方给出的时间窗口跟进。
- 对方未承诺时间时，建议合理间隔后礼貌询问。
- 不将已读不回自动标记为拒绝。
- 对长期无回应岗位，建议设置“待确认/低优先级”，而非无限等待。

## 未经授权
不得自动投递、发送消息或更新第三方平台状态。

## 沟通文案
- **首次联系**（打招呼、直聊、求内推）：用 `templates/opening-messages.md`，按对象（技术负责人 / HR / 内推人）分别选版本，不要三类共用一段。
- **投递后跟进**（问进度、面试感谢、问结果）：用 `templates/follow-up-messages.md`。
- 两个模板都不得编造事实或筹码；开场文案发送前先过 `opening-messages.md` 末尾的自检清单。
