# HTML5 富媒体互动课件生产指南（Interactive Courseware Generation）

## 1. 适用场景与核心能力
当用户希望生成**可在浏览器动态放映、含逐条点击动画（动态 PPT）、可播放音视频素材或 TTS 合成语音、且能在课件内直接做随堂互动练习**的富媒体课件时，使用产物类型 `kind: "courseware"`。

支持两种交付打包模式（可同时导出）：
- **`html`（纯离线自包含版，默认）**：零外网依赖、内置 CSP 隔离，图片与中小型音频直接 Base64 内联进单个 `.html` 文件（含大体积视频时自动在旁建立 `<artifact_id>_media/` 便携目录），没网的教室或平板双击即可全屏授课。
- **`html_cdn`（轻量在线版）**：按需加载在线 KaTeX 数学公式渲染资源并支持播放 `https://` 外链流媒体视频，HTML 文件体积极小。

---

## 2. 蓝图骨架设计（`kb_save_blueprint(kind="courseware")`）

- `budget`: `{ "unit": "pages", "total": N }`（每段 `role` 固定为 `"courseware_module"`，各模块 `budget` 页数之和必须精确等于 `total`）。
- `theme`（可选）：`"modern_light"`（默认明亮现代）、`"academic_slate"`（学术青灰）、`"cyber_dark"`（深色投影）。
- `linked_exam_artifact_id`（强烈推荐）：若需要插入页内互动练习（`quiz_checkpoint`），先确保项目中有一份已达 `VERIFIED`（或 `EXPORTED`）状态的 `exam` 题库，在此填入该题库 ID。

---

## 3. 多态动态页面版式（`page_type`）与字段规则

1. **结构导航页**（可传 `source_refs: []`，严禁夹带未溯源统计数据；**第 1 页必须为 `"cover"`**）：
   - `cover`（封面页，可带 `subtitle`、`bullets`）、`agenda`（可点击跳转的模块目录页）、`section`（章节过渡页）、`closing`（结课页）。
2. **动态 PPT 讲解页**（必须带 `node_ids` 与含逐字引文的 `source_refs`；默认启用 `animation: "step_click"` 逐条点击渐显动画）：
   - `reveal_bullets`：必填 `bullets: string[]`（可选配 `asset_ids` 图文并排）
   - `two_column`：必填恰好 2 栏 `columns: [{ heading?, bullets }, { heading?, bullets }]`
   - `stepper_process`：必填 `steps`（`>= 2` 步，支持字符串或 `{ title, detail }`，点击步骤胶囊或按方向键逐步高亮展开）
   - `interactive_tabs`：必填 `tabs: [{ label, content }]`（`>= 2` 个可切换探究卡片）
   - `figure_spotlight`：必填视觉图片 `asset_ids`（点击图片支持灯箱放大，可配 `bullets` 导读）
   - `table`：必填 `table: { headers, rows }`
   - `quote`：必填 `quote: string`
3. **富媒体音视频页**（必须带 `node_ids` 与 `source_refs`）：
   - `video_lesson`：绑定已摄入的本地视频 `media_asset_id`（或 `https://` `external_media_url`），支持 `start_sec` 与 `end_sec` 指定重点片段区间播放与自动暂停，搭配 `bullets` 看点提要。
   - `audio_story`：绑定已摄入的本地音频 `media_asset_id`（或 `https://` `external_media_url`），搭配 `bullets` 精听要点。
4. **嵌入式互动练习页**：
   - `quiz_checkpoint`：必填 `quiz_item_ids: string[]`（取自 `linked_exam_artifact_id`），无需重复传 `source_refs`（自动继承已验证考题的逐字引文）。支持单选、多选、判断、填空与简答自评，学生在幻灯片内直接作答即时判分。

---

## 4. 配音合成与编译导出流程

1. 每页均应撰写自然的 `speaker_notes`（供老师按 `S` 键打开提词窗，同时作为语音导学词）。
2. **可选 TTS 配音合成**：若项目已配置 `tts_synthesizer` 槽位（支持 OpenAI 兼容 `/v1/audio/speech` 或 **Azure Speech** `azure_speech` SSML 神经语音），在草稿进入 `STAGED` / `VERIFIED` 后调用 `kb_synthesize_speech(artifact_id=...)`，自动为各页生成配音音频并挂载到“自动微课连播”轨道；若未配置 TTS 槽位，导出的 HTML 课件会自动降级使用浏览器内置离线语音（Web Speech API）朗读。
3. **质检与导出**：复核 `review_samples` → `kb_mark_verified` → `kb_compile_export(artifact_id=..., formats=["html", "html_cdn", "md"])`（用户只想选其中一种时按用户偏好传 `["html"]` 或 `["html_cdn"]`）。
