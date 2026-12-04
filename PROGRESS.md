# PROGRESS

> 上下文中断后先读本文件，再读 DEVIATIONS.md，然后 `git log --oneline` 与 `git tag` 核对。

## 当前阶段
Phase 1（解析广度与本地模型）— 准备开始

## 已完成
- [x] 通读规范 v2.3；核对 Exameow 参考仓库中 2.2 / 5.6 列出的文件
- [x] git 仓库初始化（本地，不推送）；.venv（uv，Python 3.12）
- [x] Phase 0 核心与基座：稳定 ID、归一化、原子写、SQLite FTS5（CJK 二元组分词）、5.0 统一信封/分页/幂等/异步任务/崩溃恢复、6.1/6.2 双状态机、第 7 节回环令牌/Host/Origin/路径边界
- [x] Phase 0 解析、Linter 与导出：Markdown / DOCX / PDF 标题层级解析、原子与考题确定性 Linter、Exameow 答案归一化规则移植、Exameow v1.7.8 兼容 `.xlsx` / `.csv` / `.md` 导出
- [x] Phase 0 CLI / MCP / Skill Pack：`kb` 与 `knowledge-forge` 双入口、`kb doctor`、`kb demo`、`kb feedback`、`kb mcp`、`skills/knowledge-forge/`
- [x] Phase 0 全部 14 项确定性测试套件通过（含本地 wheel 隔离环境 `uv tool install`、5 万字性能基准、20 题 Exameow 100% 导入一致性校验），提交并打标签 `phase-0`

## 下一步
- Phase 1：按 10.2 五条准入条件实测 D2 候选模型（OCR / 公式 / 向量），写入 `model_recommendations.json` 与 `DEVIATIONS.md` → 实现 `kb doctor` 自动下载/校验/回退与 `kb models` → 实现 PPTX / XLSX / EPUB / 图片解析、PDF 图表裁切与图注绑定、跨块表头补偿、向量混合检索与增量摄入退役检测 → 通过 P0 + P1 全部测试并打标签 `phase-1`

## 阶段标签
| 阶段 | 状态 | tag |
| --- | --- | --- |
| Phase 0 | 已完成 | `phase-0` |
| Phase 1 | 进行中 | |
| Phase 2 | 未开始 | |
| Phase 3 | 未开始 | |
| Phase 4 | 未开始 | |
