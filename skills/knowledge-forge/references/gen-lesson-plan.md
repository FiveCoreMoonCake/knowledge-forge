# 教学设计教案生产指南（Lesson Plan Generation）

## 1. 蓝图骨架设计（`kb_save_blueprint(kind="lesson_plan")`）

- `budget`: `{ "unit": "minutes", "total": 45 }`（或 90 分钟等，各段 `sections[].budget` 之和必须精确等于 `total`）。
- **必备三大核心环节**（草稿缺失任一将触发 `STRUCTURE_INVALID` 硬错误）：
  1. `objectives`（教学目标与重难点界定）
  2. `new_content`（核心新知讲授，时长按节点 `importance` 星级加权分配）
  3. `summary`（课堂总结与知识结构回扣）
- 推荐完整链路：`objectives` → `lead_in`（优先选用 `evidence_case` 真实案例导入）→ `new_content` → `key_difficulty`（优先选用 `contrast_conflict` 原子辨析易错点）→ `practice`（随堂测验联动）→ `summary` → `homework`。
- **随堂测验联动**：若项目中已有处于 `VERIFIED`（或 `EXPORTED`）状态的考题产物，可在蓝图设置 `linked_exam_artifact_id`，并在 `practice` 环节通过 `quiz_item_ids` 精确引用其中的题号。

## 2. 正文扩写与溯源约束

- 每个 `LessonSegment` 必须包含：`section_id`、`role`、`title`、`minutes`、`teacher_activity`、`student_activity`、`key_points` 及非空 `source_refs`（含 `<= 200` 字逐字引文 `quotes`）。
- 各段实际总时长与蓝图段预算偏差控制在 `10%` 以内（超差会触发 `TIME_BUDGET_MISMATCH` 警告）。
- 通过软质检后调用 `kb_mark_verified` → `kb_compile_export(formats=["docx", "md"])`。
