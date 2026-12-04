# 多源资料角色判定、5 类原子标准与知识树审校（Ingest & Tree）

## 1. 多源资料角色启发式判定（握手 1 对齐依据）

- `primary_backbone`（主干大纲源）：课程大纲、串讲 PPT、目录清晰的考纲。决定《中心知识树》的章节骨架与基础权重。
- `detail_reference`（血肉参考源）：厚教材、技术白皮书、长篇行业研报。挂靠在主干节点下提供推导细节、案例数据与原书图表。
- `style_sample`（风格样板源）：往年真题、模拟卷、爆款文案样稿。**绝不混入知识原子库**，仅提取题型口气、难度分布或行文腔调写入 `style_profile`。

## 2. 五类知识原子（`AtomType`）提炼标准

1. `concept_rule`：严格定义、定理、公式适用边界、制度红线（必须保留精确数值、限定词与 LaTeX 公式）。
2. `mechanism_process`：因果机理、状态转换条件、标准操作步骤 SOP。
3. `evidence_case`：权威统计数据、实验结论、经典例题或真实行业案例。
4. `contrast_conflict`：易混概念对比、常见错误直觉、多份资料间的定义/分类口径差异（同步提炼 `distractor_hints` 供选择题高迷惑干扰项使用）。
5. `media_formula`：关键原书插图、数据图或核心公式块封装。

## 3. 《中心知识树》初稿总控审校清单（`TREE_DRAFTED` 阶段）

`kb_build_tree_draft` 完成后，主 Agent 必须先审校再发起握手 2：

1. 调用 `kb_get_tree` 检查一级/二级章节结构及 `unassigned_atom_ids`。
2. 对 `conflict_candidates`（跨书相似原子对或 `contrast_conflict` 原子），调用 `kb_inspect_chunks` 调阅双方原文核实：
   - 确属多书口径差异（如五层协议 vs 七层模型）：用 `kb_patch_tree` 的 `add_conflict` 挂载到对应节点，供用户在工作台裁决。
   - 实为同一事实的不同表述：无需建冲突，必要时合并或润色摘要。
3. 对 `relation_candidates`：核实确有前置依赖（`prerequisite`）、前后呼应（`echo`）或对比辨析（`contrast`）关系的跨章节点，用 `set_relation` 建立关联边（后续跨章综合题的数据基础）。
4. 将有价值的 `unassigned_atom_ids` 通过 `assign_atoms` 归入恰当节点，或新建补充小节承接。
5. 注意：**严禁修改节点 `user_locked_fields` 中的字段**，严禁覆盖或删除 `origin` 为 `user_edited` / `user_created` 的原子。
