# KnowledgeForge

对你的 AI 编码 Agent 说一句话即可安装启用：

> 安装这个 Skill：`https://github.com/FiveCoreMoonCake/knowledge-forge`（或执行 `npx skills add FiveCoreMoonCake/knowledge-forge`）

安装 Skill 后，首次使用时 Agent 会按 `skills/knowledge-forge/references/bootstrap.md` 在征得你同意后自动安装 `uv` 与 `kb` 命令行基座，并按机器硬件档位完成内置 ONNX 模型自检。

---

## 三步工作流

1. **放资料、对齐意图（握手 1）**：将教材、课件、研报或真题放入项目的 `raw_materials/`，Agent 调用 `kb_ingest` 读取章节目录（不把全文塞进上下文），与你一句话确认【场景模式 + 资料主次角色 + 目标受众】。
2. **审阅《中心知识树》（握手 2）**：提取知识原子并归并为带多书共现徽章与口径冲突提示的《中心知识树》，你在伴侣工作台（或无界面摘要模式）勾选范围、调整 1~5 星重要度、裁决分歧后回复“继续”。
3. **确认蓝图并导出多态产物（握手 3）**：基于同一棵知识树按星级权重生成考题（兼容 Exameow 直接导入 `.xlsx`）、**富媒体 HTML5 互动课件（`courseware`，支持动态 PPT 渐显、音视频片段播放、OpenAI / Azure Speech TTS 自动配音微课连播与页内互动练习，兼容纯离线单文件 `html` 与轻量在线 `html_cdn`）**、教案、PPT 课件、视频分镜稿或深度文案，每条内容均附逐字引文溯源校验。

---

## 常见问题

- **需要填写第三方 API Key 吗？** 不需要。零配置下解析在本地完成，抽取与编排复用当前宿主 Agent。
- **需要预装 Python 或 PyTorch / CUDA 吗？** 不需要。`uv` 会自动准备所需 Python 环境，内置模型均基于 ONNX Runtime 运行。
- **遇到报错怎么办？** 查看 `skills/knowledge-forge/references/troubleshoot.md` 或运行 `kb doctor`。

---

## 手动安装（不想让 Agent 代装时）

```bash
# 1. 安装 uv（若尚未安装）
# Windows: winget install astral-sh.uv
# macOS:   brew install uv

# 2. 直接从 GitHub 安装 knowledge-forge CLI 基座
uv tool install git+https://github.com/FiveCoreMoonCake/knowledge-forge.git

# 3. 环境与模型自检（国内可加 --mirror https://hf-mirror.com）
kb doctor

# 4. 生成占位示例项目体验全流程
kb demo
```
