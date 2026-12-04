"""KnowledgeForge — Agent-native knowledge tree & content production scaffold."""

__version__ = "0.1.0"
# Lowest SKILL.md version this daemon accepts (SKILL.md declares requires_kb).
MIN_SKILL_VERSION = "0.1.0"
# Spec 3: every JSON top-level / JSONL first line carries this schema version.
SCHEMA_VERSION = "2.2"
# Parser version: bump whenever parsing / chunking output may change.
PARSER_VERSION = "kfparse-1"
