# DEVIATIONS

记录规范（`knowledge_forge_agent_spec.md` v2.3）中自相矛盾、无法实现或实现时偏离规范的每一处。格式：位置 / 问题 / 做法 / 理由。

| # | 位置 | 问题 | 做法 | 理由 |
| --- | --- | --- | --- | --- |
| 1 | 标题行 (`v2.3`) vs 第 3 节第 180 行 (`"2.2"`) | 文档头部版本为 `v2.3`，但第 3 节写“携带 `schema_version`（本规范对应 `"2.2"`，与规范版本号一致）”，两者字面不一致。 | 统一使用第 3 节明确指定的字面字符串 `"2.2"` 作为 `SCHEMA_VERSION` 写入所有 JSON 顶层与 JSONL 首行。 | 保守遵循数据协议章节给出的精确常量值，确保 Schema 门禁确定一致。 |
| 2 | 第 5.3 节第 996 行 vs 第 6.1 节第 1168 行 | 5.3 写取消审阅“退回进入审阅前的状态”，而 6.1 状态转移表写 `AWAITING_TREE_REVIEW` 取消后固定进入 `TREE_DRAFTED`（当从 `TREE_APPROVED` 进入知识树审阅后取消时有差异）。 | `AWAITING_TREE_REVIEW` 取消时严格按 6.1 表回到 `TREE_DRAFTED`；`AWAITING_DRAFT_REVIEW` 取消时按 6.2 表回到进入审阅前的状态（`STAGED` 或 `VERIFIED`）。 | 审阅期间工作台可能已落盘局部改动，回到 `TREE_DRAFTED` 要求重新确认更保守安全，且严格满足 6.1/6.2 状态表。 |
| 3 | 第 3.0 节 `doc_id` 规则 vs 第 3.0 节第 242 行 & 9.2 节 P1 | `chunk_id` 前缀含 `<doc_id>#c_...`。若同一路径文件局部修改后重算 `doc_id`，则所有未变切片的 `chunk_id` 也会改变，无法满足“文件改动后未变切片 ID 不变、被删切片进入该文档 `retired_chunk_ids`”。 | 新路径文件首次摄入时严格按 `d_ + SHA-256[:8]` 生成 `doc_id`；同一相对路径文件修改后重新摄入时保留原 `doc_id` 并更新 `content_hash` 与 `retired_chunk_ids`。 | 首次与未变重摄 100% 符合哈希规则，同时满足增量修改后未变切片 ID 保持不变与退役追踪。 |
| 4 | 第 3.5 节 `LintCode` vs 第 5.4 节第 1031-1032 行 | 3.5 节未逐一列出 `VAGUE_REFERENCE` 与 `DUPLICATE_STEM` 是 `hard_error` 还是 `warning`。 | 溯源/引文/选项答案越界/重复选项/排除资产/未纳入节点/5.6 导入兼容定为 `hard_error`（不落盘）；`VAGUE_REFERENCE`、`DUPLICATE_STEM`、`BLUEPRINT_MISMATCH` 定为 `warning`（标记 `flagged` 并必进 `review_samples`）。 | 与 5.4 节“`review_samples` 包含报警项供主 Agent 复核”及第 8 节纪律 6 完全一致。 |
| 5 | 第 5.6 节第 1149 行（两项待实测确认项） | 规范要求在 Phase 0 实测 Python 绘图锚点与 CSV BOM 在 Exameow v1.7.8 中的兼容性（为保持规范原文干净未直接改写规范文件，结论记入此处）。 | 经调用只读 `C:\workspace\exameow` 的 `importParser.ts` + `xlsxMediaParser.ts` 实测：① 标准 OOXML `xdr:oneCellAnchor`（P 列 `col=15` + `rowOff` 多图堆叠 + 全 `t="s"` 字符串单元格）在 Exameow 与 `openpyxl` 中均 100% 正确识别；② CSV 保持 UTF-8 无 BOM（带引号首格若加 BOM 会干扰 Exameow 手写 CSV 状态机的引号识别，故无 BOM 最稳妥）。 | 完全符合 5.6 规范正文要求并通过自动化一致性回归验证。 |
