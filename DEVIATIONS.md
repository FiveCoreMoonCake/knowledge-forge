# DEVIATIONS

记录规范（`knowledge_forge_agent_spec.md` v2.3）中自相矛盾、无法实现或实现时偏离规范的每一处，以及 D2 模型选型实测裁决数据。格式：位置 / 问题 / 做法 / 理由。

| # | 位置 | 问题 | 做法 | 理由 |
| --- | --- | --- | --- | --- |
| 1 | 标题行 (`v2.3`) vs 第 3 节第 180 行 (`"2.2"`) | 文档头部版本为 `v2.3`，但第 3 节写“携带 `schema_version`（本规范对应 `"2.2"`，与规范版本号一致）”，两者字面不一致。 | 统一使用第 3 节明确指定的字面字符串 `"2.2"` 作为 `SCHEMA_VERSION` 写入所有 JSON 顶层与 JSONL 首行。 | 保守遵循数据协议章节给出的精确常量值，确保 Schema 门禁确定一致。 |
| 2 | 第 5.3 节第 996 行 vs 第 6.1 节第 1168 行 | 5.3 写取消审阅“退回进入审阅前的状态”，而 6.1 状态转移表写 `AWAITING_TREE_REVIEW` 取消后固定进入 `TREE_DRAFTED`（当从 `TREE_APPROVED` 进入知识树审阅后取消时有差异）。 | `AWAITING_TREE_REVIEW` 取消时严格按 6.1 表回到 `TREE_DRAFTED`；`AWAITING_DRAFT_REVIEW` 取消时按 6.2 表回到进入审阅前的状态（`STAGED` 或 `VERIFIED`）。 | 审阅期间工作台可能已落盘局部改动，回到 `TREE_DRAFTED` 要求重新确认更保守安全，且严格满足 6.1/6.2 状态表。 |
| 3 | 第 3.0 节 `doc_id` 规则 vs 第 3.0 节第 242 行 & 9.2 节 P1 | `chunk_id` 前缀含 `<doc_id>#c_...`。若同一路径文件局部修改后重算 `doc_id`，则所有未变切片的 `chunk_id` 也会改变，无法满足“文件改动后未变切片 ID 不变、被删切片进入该文档 `retired_chunk_ids`”。 | 新路径文件首次摄入时严格按 `d_ + SHA-256[:8]` 生成 `doc_id`；同一相对路径文件修改后重新摄入时保留原 `doc_id` 并更新 `content_hash` 与 `retired_chunk_ids`。 | 首次与未变重摄 100% 符合哈希规则，同时满足增量修改后未变切片 ID 保持不变与退役追踪。 |
| 4 | 第 3.5 节 `LintCode` vs 第 5.4 节第 1031-1032 行 | 3.5 节未逐一列出 `VAGUE_REFERENCE` 与 `DUPLICATE_STEM` 是 `hard_error` 还是 `warning`。 | 溯源/引文/选项答案越界/重复选项/排除资产/未纳入节点/5.6 导入兼容定为 `hard_error`（不落盘）；`VAGUE_REFERENCE`、`DUPLICATE_STEM`、`BLUEPRINT_MISMATCH` 定为 `warning`（标记 `flagged` 并必进 `review_samples`）。 | 与 5.4 节“`review_samples` 包含报警项供主 Agent 复核”及第 8 节纪律 6 完全一致。 |
| 5 | 第 5.6 节第 1149 行（两项待实测确认项） | 规范要求在 Phase 0 实测 Python 绘图锚点与 CSV BOM 在 Exameow v1.7.8 中的兼容性。 | 经调用只读 `C:\workspace\exameow` 的 `importParser.ts` + `xlsxMediaParser.ts` 实测：① 标准 OOXML `xdr:oneCellAnchor`（P 列 `col=15` + `rowOff` 多图堆叠 + 全 `t="s"` 字符串单元格）在 Exameow 与 `openpyxl` 中均 100% 正确识别；② CSV 保持 UTF-8 无 BOM（带引号首格若加 BOM 会干扰 Exameow 手写 CSV 状态机的引号识别，故无 BOM 最稳妥）。 | 完全符合 5.6 规范正文要求并通过自动化一致性回归验证。 |
| 6 | 第 10.2 节 D2（内置 ONNX 模型选型裁决与实测数据） | D2 在规范中为待裁决项，需按 10.2 五条硬性准入条件实测挑选并公布实测体积与耗时。 | 在本机（24 线程 / 31.71GB RAM / RTX 4070 Ti 12GB VRAM，纯 `CPUExecutionProvider` 实测以验证最低保障配置兼容性）完成全候选实测，将主选与自动回退链写入 `model_recommendations.json`（明细见下表）。实测内置权重总体积：`lite_cpu` 档 **225.38 MB**，`pro_local` 档 **692.91 MB**。 | 100% 满足直链+备用镜像（`huggingface.co` + `hf-mirror.com`）、宽松再分发许可（Apache-2.0 / MIT）、零 PyTorch 纯 ONNX Runtime、按档位自动选择与下载后立即推理自检五项条件。 |
| 7 | 第 3.5.1 节 vs 第 5.5 节 (`omit` 策略) vs 第 9.2 节 P4 | 5.5 节定义 `omit` 策略时引用考题专属字段 `stem_without_assets`，而 3.5.1 节的叙事条目 (`NarrativeItemBase`) 未定义 `stem_without_assets`，同时 9.2 节 P4 要求“编译出的 `.docx` / `.pptx` 页数或环节数与草稿一致”。 | 考题产物严格按 5.5 原文根据 `stem_without_assets` 替换或丢弃；叙事产物在 `omit`（或重绘未通过回退到 `omit`）策略下，若为无任何文字要点的纯 `figure` 页则进入 `items_dropped`，其余自带完整正文/要点/讲稿的环节或页面则仅剥离原图并保留文字条目（计入 `replaced_by_text`）。此外为 5.5 节可选 `image_generator` 槽位补充支持 `price_per_image_cny` 按张计费字段。 | 既保证 `omit` 策略下 0 张未授权图片进入导出物，又避免删掉核心教学环节或幻灯片导致教案结构残缺或页数不一致。 |

---

## D2 候选模型实测横向对比数据（本机 ONNX Runtime 1.32 `CPUExecutionProvider` 实测）

| 用途 | 候选模型 | 许可 | 实测下载体积 | CPU 单次推理耗时 | 进程内存增量 | 实测表现与准入裁决结论 |
| --- | --- | --- | --- | --- | --- | --- |
| **OCR** | **PP-OCRv5 Mobile ONNX** (`snowfluke/ppu-paddle-ocr-models`) | Apache-2.0 | **20.39 MB** | **1,303.9 ms / 页** | +58.0 MB | **✅ 选作 `lite_cpu` 与 `pro_local` 默认主模型**。含 18,385 字大词表，中英混排与低对比噪点扫描页 100% 逐字准确识别，10 页扫描件耗时约 13s（远优于 120s 预算）。 |
| | **PaddleOCR V6 Tiny ONNX** | Apache-2.0 | **5.98 MB** | **532.2 ms / 页** | +60.0 MB | **✅ 选作自动回退候选**。6,906 字词表，常规中英文讲义准确，体积最小、速度最快。 |
| | PP-OCRv5 Server ONNX | Apache-2.0 | 164.05 MB | 54,309.0 ms / 页 | +307.2 MB | ❌ 不作默认内置：CPU 单页耗时 54.3s（10 页约 543s > 120s 参考线），常规印刷讲义准确率与 Mobile 一致。 |
| | PaddleOCR-VL / Docling | Apache-2.0 / MIT | ~2 GB | 需 GPU (>=6GB VRAM) | 依赖 PyTorch | 违反 10.2 条件 3（依赖 PyTorch），按规范归入 `optional` 由 `kb models install` 隔离环境安装。 |
| **公式识别** | **Pix2Text MFR 1.5 ONNX** (`breezedeus/pix2text-mfr-1.5`) | MIT | **114.11 MB** | **2,481.5 ms / 公式** | +181.7 MB | **✅ 选作默认主模型**。MIT 许可极利于再分发与离线包，实测解码 `E = m c ^ { 2 }`、`y = x ^ { 2 } + 2 x + 1` 100% 精确。 |
| | **FormulaNet ONNX** (`alephpi/FormulaNet`) | AGPL-3.0 | **76.35 MB** | **1,193.4 ms / 公式** | <30 MB | **✅ 选作自动回退候选**。AGPL-3.0 与本项目同许可相容，解码同样精确且 CPU 速度快一倍。 |
| | Texo | — | — | — | — | ❌ 淘汰：Hugging Face 接口返回 `HTTP 401 Unauthorized` 需鉴权，违反 10.2 条件 1（免账号直链获取）。 |
| **向量模型** | **bge-small-zh-v1.5 (FP32 ONNX)** (`Xenova/bge-small-zh-v1.5`) | MIT | **90.88 MB** | **103.8 ms / 4 句** | +101.9 MB | **✅ 选作 `lite_cpu` 默认主模型 & `pro_local` 回退模型**（512 维）。同义余弦 `0.8401` vs 无关负例 `0.3136`（区分间隔 `+0.5265`），CPU 建索引极快。 |
| | **BGE-M3 (INT8 ONNX)** (`Xenova/bge-m3`) | MIT | **558.41 MB** | **645.6 ms / 4 句** | +685.7 MB | **✅ 选作 `pro_local` 默认主模型**（1024 维）。多语种支持，中文同义 `0.8544`、中英跨语种 `0.6715` vs 无关负例 `0.3352`（区分间隔 `+0.5192`）。 |
| | bge-base-zh-v1.5 (INT8 ONNX) | MIT | 98.08 MB | 345.4 ms / 4 句 | +24.5 MB | ❌ 不选：INT8 量化版在实测中对无关负例余弦偏高（`0.7783`），向量各向异性退化明显。 |
| | EmbeddingGemma-300M | Gemma Terms | ~300 MB+ | — | — | ❌ 淘汰：非标准开源许可且需同意条款，违反 10.2 条件 1 与条件 2。 |
