from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from knowledge_forge.engine import KBEngine
from knowledge_forge.workspace import Workspace

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path_factory):
    # Prevent slow localhost Ollama network probe during deterministic unit tests unless explicitly enabled
    monkeypatch.setenv("KB_DISABLE_OLLAMA_PROBE", "1")
    uhome = tmp_path_factory.mktemp("kb_user_home")
    monkeypatch.setenv("KB_USER_HOME", str(uhome))


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    (p / "raw_materials").mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURES_DIR / "sample_network.md", p / "raw_materials" / "sample_network.md")
    shutil.copy2(FIXTURES_DIR / "untrusted_injection.md", p / "raw_materials" / "untrusted_injection.md")
    return p


@pytest.fixture
def engine(project_dir: Path) -> KBEngine:
    ws = Workspace(project_dir)
    return KBEngine(ws, studio_enabled=False)
