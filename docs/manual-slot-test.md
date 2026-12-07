# 四槽位外部与本地模型手动联调清单（Manual Slot Test Checklist）

> **说明**：自动化回归测试仅对接仓库内自带的本地模拟服务（`tests/helpers/mock_openai_server.py`），无需任何真实 API Key。产品负责人在公开发布前，可按本清单使用真实服务商或本机 Ollama 逐项手动验证 4 个语义槽位与可选生图槽位。

---

## 前置准备

1. 初始化测试项目并摄入一份含图表的讲义：
   ```bash
   kb demo --dir ./slot_manual_test
   cd ./slot_manual_test
   kb call kb_status --json "{}"
   ```
2. 确认 `.kb/config/model_slots.json` 中不包含任何明文密钥。

---

## 1. 密钥安全录入验证（`secrets_store`）

- [ ] 执行交互式录入（终端不回显输入字符）：
  ```bash
  kb config set-key batch_extractor
  ```
- [ ] 检查项目目录 `.kb/` 下所有 JSON / JSONL 文件，确认**未出现**刚才输入的密钥明文（仅记录引用名 `kf_batch_extractor`）。
- [ ] 打开伴侣工作台右上角 `⚙️ 四槽位模型配置`，在密码框录入新密钥并点击保存，刷新页面后确认密码框不回显旧密钥。

---

## 2. 槽位 2 · `batch_extractor`（模式 A 并发提取池）

### 2.1 对接真实 OpenAI 兼容 API（如 DeepSeek / 通义千问 / OpenAI）
- [ ] 配置槽位：
  ```bash
  kb call kb_configure_slot --json "{\"slot_id\":\"batch_extractor\",\"mode\":\"openai_compatible\",\"base_url\":\"https://api.deepseek.com/v1\",\"model\":\"deepseek-chat\",\"api_key_ref\":\"kf_batch_extractor\",\"concurrency\":8,\"price_per_mtok_cny\":{\"input\":1.0,\"output\":2.0}}"
  ```
- [ ] 调用 `kb_status`，确认返回 `external_data_notice` 明确提示 `"资料内容将发送至 https://api.deepseek.com/v1"`。
- [ ] 完成 `kb_ingest` → `kb_confirm_plan` → `kb_run_extraction`，确认：
  - 提取以并发模式 A 自动完成并自动触发 `kb_build_tree_draft`，项目状态直接进入 `TREE_DRAFTED`；
  - `.kb/ledger/usage.jsonl` 中新增 `slot_id="batch_extractor"`、`metered=true` 的调用记录，且 `prompt_tokens`、`completion_tokens` 与 `estimated_cost_cny` 非空；
  - 工作台顶部状态栏准确展示累计人民币估算费用。

### 2.2 对接本机 Ollama（零费用本地模式 A）
- [ ] 本机启动 `ollama serve` 并拉取任一推荐模型（如 `ollama pull qwen2.5:7b`）。
- [ ] 配置 `mode="local_ollama"`、`base_url="http://127.0.0.1:11434"`、`model="qwen2.5:7b"`，重跑提取，确认无需 API Key 即可跑通并发提取。

---

## 3. 槽位 3 · `vision_reader`（疑难图表按需视觉重读）

- [ ] 录入视觉模型密钥（`kb config set-key vision_reader`）并配置支持 `image_url` 的多模态端点（如 `qwen-vl-max` 或 `gpt-4o-mini`）。
- [ ] 摄入一份含无图注插图或复杂多折线图的 PDF，打开伴侣工作台 **视图 1 · 资料角色与图表资产墙**。
- [ ] 点击目标卡片右上角 `👁 视觉重读`，确认：
  - 卡片下方实时显示 `VLM:` 结构与数据描述；
  - `.kb/sources/<doc_id>/assets/assets_meta.json` 对应条目的 `vlm_description` 已持久化；
  - `ledger/usage.jsonl` 记录了 `images_count=1` 的调用流水。

---

## 4. 槽位 4 · `embedding`（外部向量与索引自动重建）

- [ ] 录入向量模型密钥（`kb config set-key embedding`）并调用 `kb_configure_slot` 指向外部 `/v1/embeddings` 端点（如 `text-embedding-3-small`）。
- [ ] 确认返回体包含 `reindex_job_id`，通过 `kb_job_status` 轮询至 `SUCCEEDED`。
- [ ] 调用 `kb_inspect_chunks` 进行跨语种或同义词检索，确认混合检索命中准确，且 `ledger/usage.jsonl` 记录了 `slot_id="embedding"` 消耗。

---

## 5. 槽位 1 · `orchestrator` 与宿主兜底显示核验

- [ ] 保持 `orchestrator` 为默认 `mode="fallback"`（复用当前对话宿主旗舰模型）。
- [ ] 走完一次软质检（`kb_mark_verified`）或模式 B 子 Agent 提取后，查看工作台顶部账本栏：
  - 确认未计量部分明确显示为 **`宿主套餐内 · N 个批次（无法计量）`**，**绝不显示为 `¥0`**。

---

## 6. 可选扩展 · `image_generator`（5.5 概念示意图重绘）

- [ ] 配置 `slot_id="image_generator"` 指向兼容 `/v1/images/generations`（返回 `b64_json`）的生图服务。
- [ ] 调用 `kb_save_figure_spec`（`kind="image_model"`）生成派生图，在工作台视图 1 与原书图并排审核点击 `通过`，确认导出物使用审核通过后的重绘图且账本记录 `slot_id="image_generator"`。

---

## 7. 可选扩展 · `tts_synthesizer`（互动课件语音合成：OpenAI TTS / Azure Speech）

### 7.1 对接 Azure Cognitive Services Speech（神经语音 SSML）
- [ ] 安全录入 Azure 语音订阅密钥：`kb config set-key tts_synthesizer`
- [ ] 配置 Azure 区域与中文神经音色：
  ```bash
  kb call kb_configure_slot --json "{\"slot_id\":\"tts_synthesizer\",\"mode\":\"azure_speech\",\"azure_region\":\"eastasia\",\"voice\":\"zh-CN-XiaoxiaoNeural\",\"api_key_ref\":\"kf_tts_synthesizer\",\"price_per_1k_chars_cny\":0.11}"
  ```
- [ ] 对已生成的 `courseware` 草稿执行 `kb call kb_synthesize_speech --json "{\"artifact_id\":\"cw_01\"}"`，确认生成 `.mp3` 配音并在导出的 HTML5 课件中可点击 `▶ 自动微课连播` 自动播报翻页，且 `ledger/usage.jsonl` 记录字符数与估算费用。

### 7.2 对接 OpenAI 兼容 `/v1/audio/speech` 或零配置浏览器朗读兜底
- [ ] 切换 `mode="openai_compatible"`、`base_url`、`model="tts-1"`、`voice="alloy"` 验证兼容语音合成；
- [ ] 切换回 `mode="fallback"` 导出 HTML5 课件，在浏览器打开点击 `🔊 朗读本页`，确认无需任何 API Key 即可通过浏览器 Web Speech API 朗读 `speaker_notes`。
