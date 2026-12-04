# 导出格式与图表版权使用策略（Export & Figures）

## 1. 图表版权风险告知与三种策略（收到 `FIGURE_POLICY_REQUIRED` 时必读）

首次导出含原书图表的产物时，**严禁 Agent 自行代选策略**。必须先向用户如实说明：

> “导出物将包含来自原书的图表。仅自己使用通常没有问题；对外分发或发布可能涉及版权。另外请注意：即使采用重绘策略，能明显降低风险但并不等于完全没有法律风险（事实与数据本身一般不受保护，但描摹独创性插图仍可能侵权）。请选择以下策略之一：”

1. **`original`（使用原图）**：内嵌原书裁切图，在首页或 `溯源` 表附上出处与“仅供个人学习 / 内部教学使用”声明。适合个人学习或内部自用。
2. **`omit`（避开原图）**：不输出任何原图；已有 `stem_without_assets` 无图题干的条目自动切换为文字版保留，其余纯看图条目跳过并在报告中列出。适合快速对外分发。
3. **`redraw`（重绘替换）**：先用 `kb_save_figure_spec` 生成结构化程序重绘图（或可选 `image_model` 概念示意图），**必须由用户在工作台资产墙与原图并排逐张审核通过（`approved`）后**才会进入导出物；未通过或无法重绘的图按用户指定的 `redraw_fallback`（`omit` 或 `original`）回退。

用户明确表态后，调用 `kb_set_figure_policy` 持久化选择，再调用 `kb_compile_export`。

## 2. 程序绘制规格（`kb_save_figure_spec` 的 `kind`）

**铁律**：数据图表的每个数值都必须能在原图或正文中找到依据，严禁补造缺失数据点！照片、实物图不可用程序重绘。

- `table`：`{ "headers": ["列1", "列2"], "rows": [["a", "b"]] }`
- `chart`：`{ "chart_type": "bar|line|pie|scatter", "title": "...", "x": [...], "series": [{ "name": "...", "values": [...] }], "x_label": "...", "y_label": "..." }`
- `diagram`：`{ "diagram_type": "flowchart|sequence|hierarchy", "nodes": [{"id": "A", "label": "..."}], "edges": [{"from": "A", "to": "B", "label": "..."}] }`
- `formula`：`{ "latex": "cwnd_{new} = cwnd + 1" }`
- `plot`：`{ "expression": "np.sin(x)", "domain": [-3.14, 3.14], "title": "..." }`
- `svg`：`{ "svg": "<svg ...>...</svg>" }`（守护进程自动净化，剥离一切脚本与外部引用）
