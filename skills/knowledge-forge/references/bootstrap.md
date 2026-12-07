# 基座自举安装指南（Bootstrap）

> 默认安装来源（直接从 GitHub 公开仓库拉取构建，无需 PyPI）：
> `KF_INSTALL_SOURCE="git+https://github.com/FiveCoreMoonCake/knowledge-forge.git"`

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
   - 全新安装：`uv tool install "git+https://github.com/FiveCoreMoonCake/knowledge-forge.git"`
   - 升级版本：`uv tool install --force "git+https://github.com/FiveCoreMoonCake/knowledge-forge.git"`

5. **执行环境与模型自检**
   - 运行 `kb doctor --yes`（或 `knowledge-forge doctor --yes`；若国内直连 Hugging Face 较慢，追加 `--mirror https://hf-mirror.com`）。
   - 向用户简要汇报激活的硬件档位（`lite_cpu` / `pro_local`）、内置模型总大小及能力就绪情况。
