# PROGRESS

> 上下文中断后先读本文件，再读 DEVIATIONS.md，然后 `git log --oneline` 与 `git tag` 核对。

## 当前阶段
Phase 2（四槽位提取池与可视化工作台）— 进行中

## 已完成
- [x] Phase 0 全部交付与 14 项确定性测试通过，提交并打标签 `phase-0`
- [x] Phase 1 D2 模型选型实测、内置 ONNX 模型自动下载/续传/校验/自检回退、PPTX/XLSX/EPUB/图片与扫描件 OCR、图注绑定、跨块表头补偿、向量索引与增量退役，全部 18 项 P0+P1 确定性测试通过，提交并打标签 `phase-1`

## 下一步
- Phase 2：实现密钥隔离存储 (`secrets_store.py`)、四槽位路由器与模式 A 并发提取池及计费账本 (`slots.py`)、全部第 7 节安全边界、伴侣 Web 工作台 API + Vue 3 SPA 视图 1 & 视图 2 (`studio_api.py` + `frontend/`)、`docs/manual-slot-test.md`、本地 OpenAI 兼容模拟服务与 P2 确定性测试，通过后打标签 `phase-2`

## 阶段标签
| 阶段 | 状态 | tag |
| --- | --- | --- |
| Phase 0 | 已完成 | `phase-0` |
| Phase 1 | 已完成 | `phase-1` |
| Phase 2 | 进行中 | |
| Phase 3 | 未开始 | |
| Phase 4 | 未开始 | |
