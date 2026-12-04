# 视频分镜口播稿与深度文案指南（Video Script & Copywriting）

## 1. 视频分镜口播稿（`kind: "video_script"`）

- **蓝图预算**：`budget: { "unit": "seconds", "total": T }`。
- **黄金前 3~5 秒钩子（硬性要求）**：第一个条目（`items[0]`）的 `role` **必须为 `"hook"`**（否则报 `STRUCTURE_INVALID` 硬错误）。优先从知识树的 `contrast_conflict`（反常识误区）或 `evidence_case`（鲜活数据/事故案例）原子取材制造悬念。
- **完整分镜角色流**：`hook` → `setup`（背景问题）→ `body`（核心原理拆解，可多段）→ `turn`（边界反转或高阶进阶）→ `recap`（一句话总结）→ `cta`（互动引导，仅纯结构性 `cta` 可省略 `source_refs`，且不得夹带未溯源数据）。
- **语速与时长匹配**：默认按每秒 **4.5 字** 计算，`narration` 字数折算秒数与 `seconds` 偏差不得超过 **20%**（否则触发 `TIME_BUDGET_MISMATCH` 警告）。每个分镜必填 `visual`（拍什么/放哪张原书图）与可选 `on_screen_text`（贴屏花字）。
- **导出格式**：`docx`（三列表格：时间 / 画面 / 口播）或 `md`。

## 2. 深度图文 / 新媒体文案（`kind: "copywriting"`）

- **蓝图预算**：`budget: { "unit": "chars", "total": C }`，可结合 `platform`（公众号长文 / 知乎深度回答 / 小红书干货图文）调整语气 `tone`。
- **首段标题硬性要求**：第一个条目（`items[0]`）的 `role` **必须为 `"headline"`**（否则报 `STRUCTURE_INVALID` 硬错误）。
- **段落角色流**：`headline` → `lead`（导语痛点）→ `body`（分层论点）→ `evidence`（实验数据与案例支撑）→ `closing`（收束升华）→ `cta`（纯结构性关注引导可省略 `source_refs`）。
- **篇幅控制**：全文总字符数与 `budget.total` 偏差以及各段字数与段预算偏差均控制在 **10%** 以内。所有知识论断与统计数字必须带逐字引文 `quotes`。
- **导出格式**：`md` 或 `docx`。
