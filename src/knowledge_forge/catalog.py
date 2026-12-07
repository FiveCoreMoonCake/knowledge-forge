"""Single source of truth for KnowledgeForge tool names, descriptions, and JSON Schemas (spec 2.2, 5)."""

from __future__ import annotations

from typing import Any

TOOLS_CATALOG: list[dict[str, Any]] = [
    {
        "name": "kb_init",
        "description": "初始化项目 .kb/ 工作区、执行硬件分档自检并写入默认四槽位配置。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "项目标题"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_status",
        "description": "读取基座版本、降级能力、项目级与产物级状态、四槽位就绪情况及下一步建议工具。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kb_configure_slot",
        "description": "配置四大模型槽位或可选生图槽位（只接受密钥引用名 api_key_ref，绝不接受明文密钥）。",
        "inputSchema": {
            "type": "object",
            "required": ["slot_id", "mode"],
            "properties": {
                "slot_id": {
                    "type": "string",
                    "enum": [
                        "orchestrator",
                        "batch_extractor",
                        "vision_reader",
                        "embedding",
                        "image_generator",
                        "tts_synthesizer",
                    ],
                },
                "mode": {"type": "string", "enum": ["fallback", "openai_compatible", "local_ollama", "azure_speech"]},
                "base_url": {"type": "string"},
                "model": {"type": "string"},
                "voice": {"type": "string"},
                "azure_region": {"type": "string"},
                "output_format": {"type": "string"},
                "api_key_ref": {"type": "string"},
                "concurrency": {"type": "integer"},
                "price_per_mtok_cny": {"type": "object"},
                "price_per_image_cny": {"type": "number"},
                "price_per_1k_chars_cny": {"type": "number"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_ingest",
        "description": "本地确定性摄入一份或多份项目内资料，生成结构化切片、2 级章节目录与检索索引。",
        "inputSchema": {
            "type": "object",
            "required": ["files"],
            "properties": {
                "files": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["path"],
                        "properties": {
                            "path": {"type": "string"},
                            "role": {"type": "string", "enum": ["primary_backbone", "detail_reference", "style_sample"]},
                        },
                    },
                },
                "scenario_mode": {"type": "string", "enum": ["teaching_exam", "research_creation", "hybrid"]},
                "cursor": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_get_toc",
        "description": "按需分页查看单份已摄入文档的章节目录树与字数统计。",
        "inputSchema": {
            "type": "object",
            "required": ["doc_id"],
            "properties": {
                "doc_id": {"type": "string"},
                "max_depth": {"type": "integer"},
                "cursor": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_job_status",
        "description": "查询或取消异步长任务（ingest / extraction / tree_draft / export / reindex / figure_render）。",
        "inputSchema": {
            "type": "object",
            "required": ["job_id"],
            "properties": {
                "job_id": {"type": "string"},
                "cancel": {"type": "boolean"},
            },
        },
    },
    {
        "name": "kb_confirm_plan",
        "description": "【握手 1 后调用】持久化用户确认的场景模式、资料主次角色、受众与原子提取侧重计划。",
        "inputSchema": {
            "type": "object",
            "required": ["user_intent_summary", "scenario_mode", "target_audience", "planned_artifacts", "plan"],
            "properties": {
                "user_intent_summary": {"type": "string"},
                "scenario_mode": {"type": "string", "enum": ["teaching_exam", "research_creation", "hybrid"]},
                "target_audience": {"type": "string"},
                "planned_artifacts": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["exam", "lesson_plan", "slides", "video_script", "copywriting", "courseware"],
                    },
                },
                "plan": {"type": "object"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_run_extraction",
        "description": "生成提取批次并启动模式 A 并发抽取，或在模式 B (host_delegated) 下返回批次清单与派工说明。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "doc_ids": {"type": "array", "items": {"type": "string"}},
                "cursor": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_get_batch",
        "description": "【供子 Agent 调用】租用并读取单个提取批次的原文切片（上限 12,000 字符，15 分钟租约）。",
        "inputSchema": {
            "type": "object",
            "required": ["batch_id"],
            "properties": {
                "batch_id": {"type": "string"},
                "cursor": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_save_atoms",
        "description": "【供子 Agent 调用】校验逐字引文与溯源指针后保存单批次抽取出的知识原子。",
        "inputSchema": {
            "type": "object",
            "required": ["batch_id", "atoms"],
            "properties": {
                "batch_id": {"type": "string"},
                "atoms": {"type": "array", "items": {"type": "object"}},
                "style_observations": {"type": "object"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_build_tree_draft",
        "description": "确定性归并单书原子，构建《中心知识树》初稿并产出多书冲突候选与跨章关联候选。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cursor": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_get_tree",
        "description": "分页浏览《中心知识树》节点骨架及可选的直属知识原子。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string"},
                "depth": {"type": "integer"},
                "include_atoms": {"type": "boolean"},
                "only_included": {"type": "boolean"},
                "cursor": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_patch_tree",
        "description": "以乐观锁批量提交《中心知识树》修订补丁（单次 <= 50 条，保护用户锁定字段）。",
        "inputSchema": {
            "type": "object",
            "required": ["base_version", "ops"],
            "properties": {
                "base_version": {"type": "integer"},
                "ops": {"type": "array", "items": {"type": "object"}},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_inspect_chunks",
        "description": "按关键词混合检索、节点 ID 或切片 ID 精准调阅局部原文切片与图注（上限 12,000 字符）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "chunk_ids": {"type": "array", "items": {"type": "string"}},
                "node_id": {"type": "string"},
                "max_chars": {"type": "integer"},
                "cursor": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_open_review",
        "description": "非阻塞打开双轨审阅检查点（保存基线快照并立即返回 WAITING_USER_REVIEW 或无界面摘要）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "stage": {"type": "string", "enum": ["assets", "knowledge_tree", "artifact_blueprint", "artifact_draft"]},
                "artifact_id": {"type": "string"},
                "headless": {"type": "boolean"},
                "cancel_review_id": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_collect_feedback",
        "description": "收集用户在审阅检查点确认后的确定性差异摘要 ReviewDiff 与待办局部指令 PinnedRequest。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "review_id": {"type": "string"},
                "force_confirm": {"type": "boolean"},
                "cursor": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_resolve_pinned",
        "description": "回填主 Agent 对单条用户局部修改指令 PinnedRequest 的处理说明。",
        "inputSchema": {
            "type": "object",
            "required": ["request_id", "status", "resolution_note"],
            "properties": {
                "request_id": {"type": "string"},
                "status": {"type": "string", "enum": ["resolved", "dismissed"]},
                "resolution_note": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_save_blueprint",
        "description": "校验并保存多态产物生成前蓝图（考题双向细目表或教案/PPT/视频稿/文案分段骨架）。",
        "inputSchema": {
            "type": "object",
            "required": ["kind", "blueprint"],
            "properties": {
                "artifact_id": {"type": "string"},
                "kind": {
                    "type": "string",
                    "enum": ["exam", "lesson_plan", "slides", "video_script", "copywriting", "courseware"],
                },
                "base_version": {"type": "integer"},
                "blueprint": {"type": "object"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_lint_and_stage_artifact",
        "description": "分批提交产物草稿条目（单次 <= 20 条），执行第一层确定性代码 Linter 与归一化并返回软质检抽样。",
        "inputSchema": {
            "type": "object",
            "required": ["artifact_id"],
            "properties": {
                "artifact_id": {"type": "string"},
                "mode": {"type": "string", "enum": ["upsert", "replace"]},
                "items": {"type": "array", "items": {"type": "object"}},
                "delete_item_ids": {"type": "array", "items": {"type": "string"}},
                "final": {"type": "boolean"},
                "cursor": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_get_artifact",
        "description": "分页读取产物的元数据、蓝图、草稿条目或质检报告。",
        "inputSchema": {
            "type": "object",
            "required": ["artifact_id", "part"],
            "properties": {
                "artifact_id": {"type": "string"},
                "part": {"type": "string", "enum": ["meta", "blueprint", "draft", "lint_report"]},
                "item_ids": {"type": "array", "items": {"type": "string"}},
                "cursor": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_mark_verified",
        "description": "主 Agent 完成抽样溯源软质检后，将无硬错误的 STAGED 产物标记为 VERIFIED。",
        "inputSchema": {
            "type": "object",
            "required": ["artifact_id", "draft_version", "reviewed_item_ids"],
            "properties": {
                "artifact_id": {"type": "string"},
                "draft_version": {"type": "integer"},
                "reviewed_item_ids": {"type": "array", "items": {"type": "string"}},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_compile_export",
        "description": "将 VERIFIED 产物编译导出为 .xlsx（兼容 Exameow 导入）、.csv、.docx、.pptx、.md 或交互刷题页。",
        "inputSchema": {
            "type": "object",
            "required": ["artifact_id", "formats"],
            "properties": {
                "artifact_id": {"type": "string"},
                "formats": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["xlsx", "csv", "docx", "pptx", "md", "interactive_quiz", "html", "html_cdn"],
                    },
                },
                "figure_policy": {"type": "string", "enum": ["original", "omit", "redraw"]},
                "html_mode": {"type": "string", "enum": ["offline", "cdn"]},
                "bundle_media": {"type": "boolean"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_set_figure_policy",
        "description": "在用户明确选定后持久化图表使用策略（original / omit / redraw）及回退策略。",
        "inputSchema": {
            "type": "object",
            "required": ["policy"],
            "properties": {
                "policy": {"type": "string", "enum": ["original", "omit", "redraw"]},
                "redraw_fallback": {"type": "string", "enum": ["omit", "original"]},
                "scope": {"type": "object"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_save_figure_spec",
        "description": "校验结构化图形规格并确定性渲染为待用户并排审核的重绘派生资产。",
        "inputSchema": {
            "type": "object",
            "required": ["asset_id", "kind", "spec"],
            "properties": {
                "asset_id": {"type": "string"},
                "kind": {"type": "string", "enum": ["table", "chart", "diagram", "formula", "plot", "svg", "image_model"]},
                "spec": {"type": "object"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
    {
        "name": "kb_synthesize_speech",
        "description": "通过 tts_synthesizer 槽位（OpenAI 兼容或 Azure Speech SSML）为互动课件或课件草稿页面合成语音导学音频。",
        "inputSchema": {
            "type": "object",
            "required": ["artifact_id"],
            "properties": {
                "artifact_id": {"type": "string"},
                "item_ids": {"type": "array", "items": {"type": "string"}},
                "text_override": {"type": "string"},
                "voice": {"type": "string"},
                "rate": {"type": "number"},
                "force": {"type": "boolean"},
                "idempotency_key": {"type": "string"},
            },
        },
    },
]

TOOL_NAMES = {t["name"] for t in TOOLS_CATALOG}
