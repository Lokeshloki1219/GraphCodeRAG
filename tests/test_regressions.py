"""
Regression tests. Fast and offline: a stand-in embedder replaces the model download.

    python -m pytest tests/test_regressions.py

The Neo4j test ERASES the database it is pointed at, so it only runs when
NEO4J_TEST_URI names a throwaway one.
"""
import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from graphcoderag.app import api, workspace_manager
from graphcoderag.evaluation.metrics import compute_ndcg_at_k
from graphcoderag.ingestion.ast_parser import PythonASTParser
from graphcoderag.ingestion.code_chunker import CodeChunk, CodeChunker
from graphcoderag.ingestion.dependency_extractor import DependencyExtractor
from graphcoderag.ingestion.file_scanner import scan_repository
from graphcoderag.retrieval import graph_retriever
from graphcoderag.retrieval.query_analyzer import QueryAnalyzer
from graphcoderag.storage import embedding, faiss_store, graph_store

SOURCE = '''import os

class Runner:
    def help(self):
        return os.name

    def run(self):
        self.help()
        return shared()

@decorated
class Fast(Runner):
    def go(self):
        self.stop()

    def stop(self):
        return 1

def shared():
    return Runner()
'''


def _fake_embed(texts, **_):
    rows = [np.random.default_rng(int(hashlib.md5(t.encode()).hexdigest()[:8], 16)).normal(size=768)
            for t in texts]
    return np.array([r / np.linalg.norm(r) for r in rows], dtype=np.float32)


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Keep every test away from the user's indexes, workspaces and clones."""
    for module in (embedding, faiss_store):
        monkeypatch.setattr(module, "embed_texts", _fake_embed)
        monkeypatch.setattr(module, "embed_query", lambda q: _fake_embed([q]))
    monkeypatch.setattr(faiss_store, "FAISS_INDEX_DIR", str(tmp_path / "faiss"))
    monkeypatch.setattr(workspace_manager, "WORKSPACES_DIR", tmp_path / "workspaces")
    monkeypatch.setattr(api, "_wm", None)


class RecordingGraph:
    calls = []

    def clear(self):
        self.calls.append("clear")

    def store_chunks(self, chunks):
        self.calls.append("chunks")

    def store_edges(self, edges):
        self.calls.append("edges")

    def close(self):
        pass


@pytest.fixture
def ingested(tmp_path, monkeypatch):
    """A repo ingested through the web API's own code, with Neo4j replaced."""
    repo = tmp_path / "MyRepo"
    repo.mkdir()
    (repo / "app.py").write_text(SOURCE, encoding="utf-8")
    RecordingGraph.calls = []
    monkeypatch.setattr(graph_store, "GraphStore", RecordingGraph)

    def offline(*_):
        raise ConnectionError("Neo4j is off")
    monkeypatch.setattr(graph_retriever, "GraphStore", offline)

    wm = api._get_wm()
    assert api._ingest_and_create_workspace(wm, str(repo)) is None
    return wm, repo


def _parse(source=SOURCE):
    parser = PythonASTParser()
    tree = parser.parse_source(source)
    chunks = CodeChunker().chunk_file("app.py", parser.extract_functions_and_classes(tree, source), source)
    return chunks, DependencyExtractor().extract_from_file(tree, source, "app.py")


# ── Evaluation ──

def test_ndcg_counts_a_repeated_file_once():
    assert compute_ndcg_at_k(["a", "a", "a"], ["a"], k=3) == 1.0
    assert compute_ndcg_at_k(["a", "a", "b"], ["a", "b"], k=3) < 1.0


def test_baseline_reads_the_same_files_as_the_main_pipeline(tmp_path):
    from graphcoderag.evaluation.baseline_rag import BaselineRAG
    (tmp_path / "core.py").write_text("x = 1\n")
    (tmp_path / "test_core.py").write_text("x = 1\n")
    assert {c.file_path for c in BaselineRAG().scan_and_chunk(str(tmp_path))} == {"core.py"}


def test_evaluation_stops_when_the_graph_is_offline(monkeypatch):
    from graphcoderag.evaluation import swebench_runner_v2 as runner

    def offline(*_):
        raise ConnectionError("Neo4j is off")
    monkeypatch.setattr(graph_retriever, "GraphStore", offline)
    with pytest.raises(RuntimeError, match="Neo4j"):
        runner.retrieve_all_pipelines("q", "a", "b")


def test_a_failed_openai_judge_call_is_reported_not_parsed():
    from graphcoderag.evaluation.llm_judge import GeminiJudge
    judge = GeminiJudge.__new__(GeminiJudge)
    raw = '[OpenAI Error] {"accuracy": 5}'
    assert judge._parse_scores(raw)["reasoning"] == raw
    assert judge._parse_pairwise(raw)["reasoning"] == raw


# ── Ingestion ──

def test_a_name_shared_by_several_entities_matches_all_of_them():
    """Keeping one made results depend on set order, which changes at every start."""
    found = QueryAnalyzer().extract_entities(
        "mark raises an error in raises.py",
        known_classes={"Mark", "MARK"},
        known_files={"src/raises.py", "testing\\raises.py", "src/other.py"},
        known_functions={"raises", "Raises"},
    )
    assert found.classes == ["MARK", "Mark"]
    assert set(found.files) == {"src/raises.py", "testing\\raises.py"}
    assert found.functions == ["Raises", "raises"]


def test_equal_scores_are_ordered_the_same_way_every_time():
    store = faiss_store.FaissVectorStore("ties")
    store.chunk_ids = [f"c{i}" for i in range(20)]
    store.index.add(np.repeat(_fake_embed(["same"]), 20, axis=0))
    store.metadata = {cid: {} for cid in store.chunk_ids}
    store._rebuild_cache()
    ids = [r["chunk_id"] for r in store.search_filtered("q", 5, set(store.chunk_ids[:10]))]
    assert ids == ["c9", "c8", "c7", "c6", "c5"]


def test_scanner_ignores_folder_names_above_the_repo(tmp_path):
    repo = tmp_path / "build" / "repo"
    for name in ("pkg", "build", "pkg.egg-info"):
        (repo / name).mkdir(parents=True)
        (repo / name / "a.py").write_text("x = 1\n")
    assert [Path(f.rel_path).as_posix() for f in scan_repository(str(repo))] == ["pkg/a.py"]


def test_edges_use_the_same_names_as_nodes():
    chunks, edges = _parse()
    names = {c.display_name for c in chunks}
    calls = {(e.source_name, e.target_name) for e in edges if e.edge_type == "CALLS"}
    contains = {(e.source_name, e.target_name) for e in edges if e.edge_type == "CONTAINS"}
    assert {("Runner.run", "Runner.help"), ("Runner.run", "shared"), ("Fast.go", "Fast.stop"),
            ("shared", "Runner")} <= calls
    assert ("Runner", "Runner.run") in contains
    assert {name for pair in contains for name in pair} <= names


def test_clones_of_different_owners_and_branches_do_not_share_a_folder():
    from graphcoderag.ingestion.file_scanner import clone_dir
    urls = [("https://github.com/a/tool", "main"), ("https://github.com/b/tool", "main"),
            ("https://github.com/a/tool", "dev/x")]
    folders = {clone_dir(*u) for u in urls}
    assert len(folders) == 3
    assert len({f.parent for f in folders}) == 1
    assert clone_dir("https://github.com/a/tool.git", "main") == clone_dir(*urls[0])


# ── Retrieval ──

def test_graph_results_carry_their_code_and_foreign_ones_are_dropped():
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever
    chunks, _ = _parse()
    store = faiss_store.FaissVectorStore("t")
    store.add_chunks(chunks)
    hybrid = HybridRetriever(vector_store=store, graph_store=SimpleNamespace())
    found = store.search("q", top_k=99)
    first, last = found[0], found[-1]
    hybrid.vector_retriever.retrieve = lambda q, top_k: [
        r for r in type(hybrid.vector_retriever).retrieve(hybrid.vector_retriever, q, 99)
        if r.chunk_id == first["chunk_id"]]

    def neighbour(chunk_id):
        return graph_retriever.GraphRetrievalResult(chunk_id, "n", "app.py", "function", "", 1, 1.0)
    # Same embedding as the query, so the relevance cut-off keeps it.
    store.get_embedding_by_id = lambda cid: _fake_embed(["q"])[0]
    hybrid.graph_retriever.expand_from_chunk_ids = lambda *a, **k: [
        neighbour(last["chunk_id"]), neighbour("from-another-repo")]

    graph = [r for r in hybrid.retrieve("q") if r.source == "graph"]
    assert [r.chunk_id for r in graph] == [last["chunk_id"]]
    assert graph[0].source_code and graph[0].start_line


# ── Web API ──

def test_ingest_fills_the_index_that_chat_reads(ingested, monkeypatch):
    from graphcoderag.generation.generator import LLMGenerator
    wm, _ = ingested
    monkeypatch.setattr(LLMGenerator, "__init__", lambda self: None)
    monkeypatch.setattr(LLMGenerator, "generate", lambda self, q, results: f"{len(results)} chunks")
    answer = api._run_query("Runner", wm.get_active())
    assert answer["trace"]["merged_count"] > 0


def test_ingesting_again_replaces_old_code(ingested):
    wm, repo = ingested
    (repo / "app.py").write_text("def only():\n    pass\n", encoding="utf-8")
    assert api._ingest_and_create_workspace(wm, str(repo)) is None
    names = {m["name"] for m in api._store(wm.get_active()).metadata.values()}
    assert names == {"only"}
    assert RecordingGraph.calls == ["clear", "chunks", "edges"] * 2


def test_an_empty_repo_does_not_erase_the_loaded_graph(ingested, tmp_path):
    (tmp_path / "empty").mkdir()
    RecordingGraph.calls.clear()
    assert "No Python" in api._ingest_and_create_workspace(ingested[0], str(tmp_path / "empty"))
    assert RecordingGraph.calls == []


def test_file_viewer_stays_inside_the_active_repo(ingested, tmp_path):
    from fastapi import HTTPException
    (tmp_path / "MyRepo-private").mkdir()
    (tmp_path / "MyRepo-private" / "secret.py").write_text("x")
    assert api.get_file_content("app.py")["content"] == SOURCE
    for path in ("../MyRepo-private/secret.py", str(tmp_path / "MyRepo-private" / "secret.py"), "none.py"):
        with pytest.raises(HTTPException) as error:
            api.get_file_content(path)
        assert error.value.status_code == 404


def test_files_and_nodes_come_from_the_active_workspace(ingested):
    assert [f["path"] for f in api.get_files()["files"]] == ["app.py"]
    node = api.get_graph_node("Runner.run")
    assert "self.help()" in node["source_code"] and node["line_start"] == 7


def test_errors_do_not_leak_details(ingested, monkeypatch):
    from graphcoderag.generation.generator import LLMGenerator

    def broken(self):
        raise RuntimeError("secret-path")
    monkeypatch.setattr(LLMGenerator, "__init__", broken)
    assert "secret-path" not in api._run_query("q", ingested[0].get_active())["content"]


def test_reply_is_saved_to_the_workspace_that_asked(ingested, monkeypatch):
    wm, _ = ingested
    asked = wm.get_active()

    def switch_while_answering(query, workspace, mode):
        wm.create_workspace("other")
        return {"role": "assistant", "content": "answer"}
    monkeypatch.setattr(api, "_run_query", switch_while_answering)
    api.chat(api.ChatRequest(message="question"))
    assert [m["content"] for m in asked.chat_history] == ["question", "answer"]
    assert wm.get_active().chat_history == []


def test_settings_are_saved_applied_and_checked(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from graphcoderag import config
    from graphcoderag.generation.generator import LLMGenerator
    monkeypatch.setattr(config, "USE_LOCAL_LLM", False)
    monkeypatch.setattr(config, "LOCAL_LLM_MODEL", "old")
    env = tmp_path / ".env"
    env.write_text("NEO4J_USER=neo4j\n")
    monkeypatch.setattr(api, "ENV_PATH", env)
    local = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))

    api.update_settings(api.SettingsUpdate(use_local_llm=True, local_llm_model="qwen2.5-coder:7b"), local)
    assert env.read_text().split() == ["NEO4J_USER=neo4j", "USE_LOCAL_LLM=true", "LOCAL_LLM_MODEL=qwen2.5-coder:7b"]
    assert LLMGenerator().model == "qwen2.5-coder:7b"

    with pytest.raises(HTTPException):
        api.update_settings(api.SettingsUpdate(use_local_llm=True, local_llm_model="x\nNEO4J_USER=evil"), local)
    assert "evil" not in env.read_text()


def test_evaluation_panel_counts_the_cases():
    assert all(r["instances"] == 15 for r in api.get_evaluation()["per_repo"])


# ── Frontend ──

@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_highlighter_does_not_break_its_own_html():
    viewer = Path(api.__file__).parent / "static" / "scripts" / "code-viewer.js"
    script = viewer.read_text(encoding="utf-8") + """
console.log(CodeViewer._highlightPython('class A: # if "x" <b>'));
console.log(CodeViewer._highlightPython('return self.f("# no", x)'));"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out == [
        '<span class="kw">class</span> A: <span class="cm"># if "x" &lt;b&gt;</span>',
        '<span class="kw">return</span> <span class="pr">self</span>.f(<span class="st">"# no"</span>, x)',
    ]


# ── Neo4j ──

@pytest.mark.skipif(not os.getenv("NEO4J_TEST_URI"), reason="set NEO4J_TEST_URI to a throwaway database")
def test_graph_links_methods_in_neo4j():
    chunks, edges = _parse()
    store = graph_store.GraphStore(uri=os.environ["NEO4J_TEST_URI"])
    try:
        store.clear()
        store.store_chunks(chunks)
        store.store_edges(edges)
        stats = store.get_graph_stats()
        ids = {c.display_name: c.chunk_id for c in chunks}
        near = store.get_neighbors_by_chunk_ids_batch([ids["Runner.run"]], hops=1, edge_types=["CALLS"])
    finally:
        store.clear()
        store.close()
    assert stats["nodes_Function"] == sum(c.chunk_type == "function" for c in chunks)
    assert {n["name"] for n in near} == {"Runner.help", "shared"}
