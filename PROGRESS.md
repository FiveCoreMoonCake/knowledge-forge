# PROGRESS

> 上下文中断后先读本文件，再读 DEVIATIONS.md，然后 `git log --oneline` 与 `git tag` 核对。

## 当前阶段
全部阶段（Phase 0 ～ Phase 5，含富媒体 HTML5 互动课件与多源 TTS 扩展）已全部实现、通过确定性验收测试并发布至 GitHub。

## 已完成
- [x] Phase 0 全部交付与 14 项确定性测试通过，提交并打标签 `phase-0`
- [x] Phase 1 D2 模型选型实测、内置 ONNX 模型管理、多格式图文与扫描 OCR 解析、向量混合检索与增量退役，18 项 P0+P1 测试通过，提交并打标签 `phase-1`
- [x] Phase 2 四槽位模型路由器与模式 A 并发提取池、密钥安全隔离、分槽人民币计费账本、安全与外发最小化边界、伴侣 Web 工作台、锁定字段增量归并、`docs/manual-slot-test.md`，20 项 P0–P2 测试通过，提交并打标签 `phase-2`
- [x] Phase 3 考题完整体验：双向细目表滑块审阅、跨章综合题、语义查重、交互刷题状态守护进程持久化、单题重出版本隔离、5.5 节全部 6 种 `code` 程序重绘渲染器（含 SVG XSS 净化）及三种图表版权策略（`original` / `omit` / `redraw` 并排审核拦截未通过重绘图）、带配图 `.docx` 考卷编译器，全部 P0–P3 共 22 项测试通过，提交并打标签 `phase-3`
- [x] Phase 4 横向扩展叙事型多态产物：教案 (`lesson_plan`)、PPT (`slides`)、视频稿 (`video_script`)、文案 (`copywriting`) 蓝图、条目、3.5.1 全量确定性 Linter 规则（支持 `.kb/config/narrative_limits.json` 自定义阈值）、`.docx` / `.pptx` / `.md` 模板编译器（含 `.kb/config/templates/*.pptx` 用户自定义版式匹配回退与 18pt 溢出防护）、`gen-lesson-plan.md` / `gen-slides.md` / `gen-script-copy.md`、视图 3 分镜卡片拖拽与图表绑定 Diff、5.5 节 `image_model` 重绘扩展与并排审核门禁，全部 P0–P4 共 24 项确定性测试全部通过，提交并打标签 `phase-4`
- [x] Phase 5 富媒体 HTML5 互动课件 (`courseware`) 与多源语音合成 (`tts_synthesizer`)：支持 `.mp4`/`.webm`/`.mp3`/`.wav`（及配套 `.srt`/`.vtt` 字幕时间戳）媒体资产摄入；新增第 6 种一等产物 `courseware`（动态 PPT 逐条点击渐显动画、分步流程器、交互选项卡、视频片段区间播放、音频精听、关联 `exam` 题库页内互动判分、双屏提词窗与原书溯源抽屉）；同时兼容 `html`（纯离线自包含单文件/便携媒体目录 + CSP 隔离）与 `html_cdn`（轻量在线 KaTeX + 受控 HTTPS 流媒体）双交付模式；新增 `kb_synthesize_speech` 与 `tts_synthesizer` 槽位（同时支持 OpenAI 兼容 `/v1/audio/speech`、Azure Cognitive Services Speech SSML 神经语音与浏览器离线 Web Speech 兜底），全部 P0–P5 共 26 项确定性测试通过，提交并打标签 `phase-5`

## 下一步
- 无（Phase 0 ～ Phase 5 已全部完成并同步至 `FiveCoreMoonCake/knowledge-forge`）。

## 阶段标签
| 阶段 | 状态 | tag |
| --- | --- | --- |
| Phase 0 | 已完成 | `phase-0` |
| Phase 1 | 已完成 | `phase-1` |
| Phase 2 | 已完成 | `phase-2` |
| Phase 3 | 已完成 | `phase-3` |
| Phase 4 | 已完成 | `phase-4` |
| Phase 5 | 已完成 | `phase-5` |
