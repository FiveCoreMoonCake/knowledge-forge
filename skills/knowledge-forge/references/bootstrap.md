# 基座自举安装指南（Bootstrap）

> 安装来源变量（公开发布前指向本地源码目录或本地 wheel，公开发布后替换为 `knowledge-forge`）：
> `KF_INSTALL_SOURCE="<LOCAL_WHEEL_OR_REPO_PATH>"`（发布后：`KF_INSTALL_SOURCE="knowledge-forge"`）

## 触发条件
当执行 `kb --version` 出现命令不存在，或版本号低于 `SKILL.md` 声明的 `requires_kb` 时执行本流程。

## 步骤（必须严格按顺序）

1. **检查重名冲突**
   - 若 `kb --version` 有输出但**不以 `knowledge-forge ` 开头**，说明用户机器上的 `kb` 是其他软件。
   - **严禁覆盖或卸载用户的原有工具**。在本次会话中统一改用长命令名 `knowledge-forge`（如 `knowledge-forge call kb_status --json '{}'`），并告知用户。

2. **征得用户明确同意**
   - 向用户说明：将把 `uv`（若尚未安装）与 `knowledge-forge` 安装在当前用户目录工具环境中，不需要管理员权限，也不会污染系统 Python。
   - **等待用户同意后再执行安装命令**。

3. **准备 `uv`**
   - 执行 `uv --version`。
   - 若不存在，优先使用系统包管理器：
     - Windows: `winget install --id=astral-sh.uv -e`
     - macOS: `brew install uv`
   - 若包管理器不可用，再使用 uv 官方安装脚本。

4. **安装或升级 `knowledge-forge`**
   - 全新安装：`uv tool install "$KF_INSTALL_SOURCE"`（例如本地 wheel：`uv tool install ./dist/knowledge_forge-0.1.0-py3-none-any.whl`）
   - 升级版本：`uv tool upgrade knowledge-forge`（或 `uv tool install --force "$KF_INSTALL_SOURCE"`）

5. **执行环境与模型自检**
   - 运行 `kb doctor --yes`（或 `knowledge-forge doctor --yes`）。
   - 向用户简要汇报激活的硬件档位（`lite_cpu` / `pro_local`）、内置模型总大小及能力就绪情况。
