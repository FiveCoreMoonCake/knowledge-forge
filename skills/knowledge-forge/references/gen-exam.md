# 高质量考题生成与 Exameow 兼容规范（Exam Generation）

## 1. 双向细目表配额算法（蓝图阶段）

1. 调用 `kb_get_tree(only_included=true)` 获取纳入考试范围的节点及其 `importance`（1~5 星）与 `related` 关联边。
2. **按星级加权分配题量**：各章节基础题量正比于其 `importance` 星级及用户批注侧重，严禁按原文篇幅字数平均摊派。
3. **跨章综合题硬性预留**：当存在中等/困难配额且树上有 `related` 跨章边时，预留总题量的 **15%~25%** 填入 `cross_chapter: { count, node_pairs }`。
4. 若存在 `style_profile`，开启 `apply_style_profile: true` 对齐真题设问口气与难度比例。
5. 调用 `kb_save_blueprint(kind="exam")` 后，必须调用 `kb_open_review(stage="artifact_blueprint")` 请用户确认（除非用户明确说“不用看了直接出”，此时可在 `kb_open_review` 后以 `force_confirm: true` 调 `kb_collect_feedback`）。

## 2. 命题构造与 Exameow 导入硬约束（草稿阶段）

每批最多提交 20 题调用 `kb_lint_and_stage_artifact(mode="upsert")`，最后一批带 `final: true`：

- **高迷惑干扰项**：优先从 `contrast_conflict` 原子的 `distractor_hints` 与常见边界误区构造错误选项，避免一眼假。
- **跨章综合题**：对 `node_pairs` 调用 `kb_inspect_chunks` 同时拉取两章原文切片，设置 `node_ids: [nidA, nidB]`、`is_cross_chapter: true`。
- **脱离原书可独立作答**：严禁出现“根据本文”“材料中提到”“如上文所述”等模糊指代（会触发 `VAGUE_REFERENCE`）。
- **带图题双题干**：若题目引用 `asset_ids` 且图意可用文字/表格完整表达，同步填写 `stem_without_assets`，以便用户选择 `omit` 图表策略或导出 CSV 时保留该题。
- **Exameow 5.6 四条硬性兼容规则（违反将报 `EXPORT_INCOMPATIBLE` 不落盘）**：
  1. 选择题选项数 `2~8` 个，选项文本只写内容（不带 `A.` 前缀，不可为空，不可重复）；单选题答案 `'A'`，多选题按升序无分隔符 `'AC'`。
  2. 判断题内部答案写 `'True'` 或 `'False'`（导出 `.xlsx` 时编译器自动写为 `'√'` / `'×'`）。
  3. 填空题**只设一个空**，答案不得含 `|`；仅当确有多个等价答案且含中文时才用 `/` 分隔（如 `北京/Beijing`）。
  4. 简答题题干不得含 5 个及以上连续下划线 `_____`，答案不得恰好为 `对/错/√/×/正确/错误/true/false/是/否`。

## 3. 软质检与导出

收到 `review_samples` 后，逐题对照 `source_excerpts` 检查答案无误、数值未篡改；如有问题用 `kb_lint_and_stage_artifact(mode="upsert")` 单题修正，全部通过后调 `kb_mark_verified` → `kb_compile_export`。
