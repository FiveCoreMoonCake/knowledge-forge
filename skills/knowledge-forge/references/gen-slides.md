# PPT 课件分镜与版式密度规范（Slides Generation）

## 1. 蓝图骨架设计（`kb_save_blueprint(kind="slides")`）

- `budget`: `{ "unit": "slides", "total": N }`（每段 `role` 固定写 `"slide_group"`，各段页数预算之和等于 `total`）。
- 先在工作台视图 3 引导用户审阅分镜大纲卡片流（用户可拖拽调序或从左侧原书高价值图表抽屉将图表拖入分镜完成 `asset_ids` 绑定），确认骨架后再分批提交单页 `Slide`。

## 2. 页面版式（`SlideLayout`）与字段硬性对应

1. **结构性版式**（可传空 `source_refs: []`，但严禁出现未经溯源的数值、统计比例或定义结论；**第 1 页必须为 `cover`**）：
   - `cover`（封面页）、`agenda`（目录页）、`section`（章节过渡页）、`closing`（结束致谢页）。
2. **内容型版式**（必须携带非空 `source_refs` 与逐字引文 `quotes`，且 `speaker_notes` 讲稿中的事实同样必须源自已引用切片）：
   - `bullets` / `summary`：必填 `bullets: string[]`
   - `two_column` / `comparison`：必填 `columns` 且**恰好 2 栏** `[{ heading?, bullets }, { heading?, bullets }]`
   - `process`：必填 `steps: string[]`（优先选用 `mechanism_process` 原子）
   - `figure`：必填非空 `asset_ids`（搭配 `bullets` 图旁提要）
   - `table`：必填 `table: { headers, rows }`
   - `quote`：必填 `quote: string`

## 3. 单页字数密度红线（超过将报 `DENSITY_EXCEEDED`）

- 标题不超过 **30 字**；
- 单页要点不超过 **6 条**，每条不超过 **40 字**（内容过多时主动拆分为两页，严禁把整段教材原文堆上幻灯片，详细口述放入 `speaker_notes`）；
- 表格不超过 **6 行 × 5 列**。
- 导出：调用 `kb_compile_export(formats=["pptx", "md"])`（优先读取 `.kb/config/templates/*.pptx` 用户模板同名版式，缺失版式自动回退内置中性模板）。
