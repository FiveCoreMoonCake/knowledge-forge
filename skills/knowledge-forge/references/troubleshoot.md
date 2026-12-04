# 按错误码排错指南（Troubleshoot）

| 错误码 / 现象 | 原因 | 解决步骤 |
| :--- | :--- | :--- |
| `NOT_INITIALIZED` | 当前目录尚未创建 `.kb/` 工作区 | 先调用 `kb_init`，或在项目根目录（含 `.kb/` 的目录）执行命令 |
| `INVALID_STAGE` | 当前项目或产物状态不允许执行该操作 | 查看返回体 `error.hint` 与 `kb_status.next_suggested_tools`，严格按状态机下一步调用 |
| `PATH_NOT_ALLOWED` | 传入了项目根目录之外的路径、`.kb/` 内部路径，或守护进程令牌/Origin 校验未通过 | 请用户先将外部资料复制到项目内的 `raw_materials/` 目录，再用相对路径调用 `kb_ingest` |
| `VERSION_CONFLICT` | 知识树、蓝图或草稿已被工作台或其他操作更新，乐观锁失败 | 重新调用 `kb_get_tree` 或 `kb_get_artifact` 读取最新 `version` 后重试 |
| `LINT_REJECTED` | 原子或产物条目存在硬错误（如 `QUOTE_NOT_FOUND`、`ANSWER_NOT_IN_OPTIONS`、`EXPORT_INCOMPATIBLE`、修改了 `user_locked_fields`） | 仔细阅读 `data.findings` 中的逐条报错，回查原文切片修正引文或选项后重新提交 |
| `FIGURE_POLICY_REQUIRED` | 导出物含原书配图，而项目尚未设定图表版权处理策略 | 按 `export-and-figures.md` 向用户说明风险，由用户在 `original` / `omit` / `redraw` 中选择后调 `kb_set_figure_policy` |
| `JOB_RUNNING` | 同类后台异步任务仍在执行 | 调用 `kb_job_status` 轮询进度，或传 `cancel: true` 取消旧任务 |
| `SLOT_UNAVAILABLE` | 外部模型槽位超时、限流、认证失败或本机 Ollama 未启动 | 检查 `kb status` 槽位状态、用 `kb config set-key <slot>` 重设密钥，或切回 `mode: "fallback"` |
| `SCHEMA_VERSION_UNSUPPORTED` | 工作区 `.kb/` 版本与当前基座版本不兼容 | 执行 `uv tool upgrade knowledge-forge` 升级基座 |
| 守护进程无法连接 / 崩溃后任务卡死 | 上次进程异常退出 | 直接执行任意 `kb call kb_status`，CLI 会自动重启守护进程并将残留运行中任务标为可断点续跑的 `FAILED` |
| 模型下载失败（离线或受限网络） | 首次运行 `kb doctor` 无法访问默认模型源 | 使用 `kb doctor --mirror <镜像地址>` 或 `kb doctor --models-from <本地离线包路径>`；纯文本链路无需模型即可运行 |
| 浏览器工作台未自动弹出 | 当前处于无桌面环境或未启用前端静态包 | 在 `kb_open_review` 传入 `headless: true` 使用文字摘要审阅模式，用户口头确认后用 `force_confirm: true` 调 `kb_collect_feedback` |
