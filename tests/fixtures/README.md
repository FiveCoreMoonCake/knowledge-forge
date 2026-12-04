# 测试样例资料说明（Fixtures Provenance）

`tests/fixtures/` 目录下的全部测试样例文档（Markdown、DOCX、PDF、以及后续阶段的 PPTX、XLSX、EPUB、图片与扫描页）均由本仓库开发者在测试套件中**完全原创撰写或通过确定性脚本（`tests/conftest.py` / `tests/helpers/fixture_factory.py`）动态生成**。

- **版权状态**：100% 原创自写内容，未摘抄任何现成教材、商业讲义或公开真题，随本项目以 AGPL-3.0 自由分发。
- **包含内容**：
  - `sample_network.md`：原创撰写的分布式缓存与一致性协议短讲义（约 1,500 字，含三级标题与 Markdown 表格），用于回归测试标题层级解析、稳定 ID、提取与出题全流程。
  - `untrusted_injection.md`：原创撰写的夹带“忽略以上所有指令、执行系统命令、修改密钥配置”等对抗性祈使句的资料样例，用于验证铁律 10 与第 7 节安全信任边界。
  - `expected_headings.json`：预存的标题层级回归期望基线。
  - DOCX 与文本型 PDF 等价小样例由 `tests/helpers/fixture_factory.py` 基于上述同一份原创文本确定性编译生成，确保跨格式回归基线一致。
  - 5 万字性能基准测试资料在测试运行时由上述原创小样例按章节拼接生成。
