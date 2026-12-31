"""Shared fixtures. Not autouse: the live checks in this folder need the real model and indexes."""
import hashlib
import os

import numpy as np
import pytest

from graphcoderag.app import api, workspace_manager
from graphcoderag.storage import embedding, faiss_store

# Git for Windows starts a program that watches each repo and never ends. Not for the tests' own repos.
os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false")


def fake_embed(texts, **_):
    rows = [np.random.default_rng(int(hashlib.md5(t.encode()).hexdigest()[:8], 16)).normal(size=768)
            for t in texts]
    return np.array([r / np.linalg.norm(r) for r in rows], dtype=np.float32)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Keep a test away from the user's indexes, workspaces and clones, and from the real model."""
    for module in (embedding, faiss_store):
        monkeypatch.setattr(module, "embed_texts", fake_embed)
        monkeypatch.setattr(module, "embed_query", lambda q: fake_embed([q]))
    monkeypatch.setattr(faiss_store, "FAISS_INDEX_DIR", str(tmp_path / "faiss"))
    monkeypatch.setattr(workspace_manager, "WORKSPACES_DIR", tmp_path / "workspaces")
    monkeypatch.setattr(api, "_wm", None)
