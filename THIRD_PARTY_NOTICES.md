# Third-Party Notices

KnowledgeForge is licensed under **AGPL-3.0-only** (due to its dependency on PyMuPDF).

## Exameow (Apache License 2.0)

Portions of normalization rules, `.xlsx` export schema conventions, and Companion Web Studio Markdown/question rendering components are ported or adapted from **Exameow** (v1.7.8), licensed under the Apache License, Version 2.0:

- `src/knowledge_forge/core/normalize.py` (`normalize_compat_chars`) — ported from `packages/core/src/parser/pdf.rs`
- `src/knowledge_forge/linter/exameow_compat.py` — ported from `frontend/src/utils/trueFalseAnswer.ts`, `optionText.ts`, `fillBlankAnswer.ts`, `dataCompat.ts`
- `src/knowledge_forge/exporters/xlsx_exporter.py` — `.xlsx` column layout & `oneCellAnchor` media convention compatible with `frontend/src/utils/xlsxWriter.ts` and `importParser.ts`
- Companion Web Studio question/markdown rendering utilities (Phase 2–3) — adapted from `frontend/src/utils/markdown.ts`, `MarkdownText.vue`, and `QuestionCard.vue` (refactored to persist exclusively via the KnowledgeForge daemon)

Licensed under the Apache License, Version 2.0 (the "License"); you may not use those portions except in compliance with the License. Obtain a copy at <http://www.apache.org/licenses/LICENSE-2.0>.
