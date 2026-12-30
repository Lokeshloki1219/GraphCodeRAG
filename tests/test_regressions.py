"""
Regression tests. Fast and offline: a stand-in embedder replaces the model download.

    python -m pytest tests/test_regressions.py
"""
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from graphcoderag.app import api
from graphcoderag.evaluation.metrics import compute_ndcg_at_k
from graphcoderag.ingestion.ast_parser import CodeParser
from graphcoderag.ingestion.code_chunker import CodeChunk, CodeChunker
from graphcoderag.ingestion.dependency_extractor import extract_references
from graphcoderag.ingestion.file_scanner import scan_repository
from graphcoderag.ingestion.link_resolver import resolve_links
from graphcoderag.retrieval import graph_retriever
from graphcoderag.retrieval.query_analyzer import QueryAnalyzer
from graphcoderag.storage import embedding, faiss_store, graph_store
from tests.conftest import fake_embed

pytestmark = pytest.mark.usefixtures("sandbox")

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


@pytest.fixture
def ingested(tmp_path):
    """A repo ingested through the web API's own code."""
    repo = tmp_path / "MyRepo"
    repo.mkdir()
    (repo / "app.py").write_text(SOURCE, encoding="utf-8")

    wm = api._get_wm()
    assert api._ingest_and_create_workspace(wm, str(repo)) is None
    return wm, repo


def _graph(wm, **options):
    return graph_store.GraphStore(api._store(wm.get_active()).index_dir, **options)


def _parse(source=SOURCE):
    parser = CodeParser()
    tree = parser.parse_source(source)
    chunks = CodeChunker().chunk_file("app.py", parser.extract_functions_and_classes(tree, source), source)
    links, _ = resolve_links(["app.py"], chunks, extract_references(tree, source, "app.py"))
    return chunks, links


# ── Evaluation ──

def test_ndcg_counts_a_repeated_file_once():
    assert compute_ndcg_at_k(["a", "a", "a"], ["a"], k=3) == 1.0
    assert compute_ndcg_at_k(["a", "a", "b"], ["a", "b"], k=3) < 1.0


def test_baseline_reads_the_same_files_as_the_main_pipeline(tmp_path):
    from graphcoderag.evaluation.baseline_rag import BaselineRAG
    (tmp_path / "core.py").write_text("x = 1\n")
    (tmp_path / "test_core.py").write_text("x = 1\n")
    assert {c.file_path for c in BaselineRAG().scan_and_chunk(str(tmp_path))} == {"core.py"}


def test_evaluation_stops_without_a_graph():
    from graphcoderag.evaluation import swebench_runner_v2 as runner
    with pytest.raises(RuntimeError, match="No graph"):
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
    store.index.add(np.repeat(fake_embed(["same"]), 20, axis=0))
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


def test_links_join_functions_methods_and_classes():
    chunks, links = _parse()
    names = {c.chunk_id: c.display_name for c in chunks}
    calls = {(names[a], names[b]) for a, b, kind, _ in links if kind in ("CALLS", "INSTANTIATES")}
    contains = {(names[a], names[b]) for a, b, kind, _ in links if kind == "CONTAINS"}
    assert calls == {("Runner.run", "Runner.help"), ("Runner.run", "shared"), ("Fast.go", "Fast.stop"),
                     ("shared", "Runner")}
    assert contains == {("Runner", "Runner.help"), ("Runner", "Runner.run"),
                        ("Fast", "Fast.go"), ("Fast", "Fast.stop")}


def test_clones_of_different_owners_and_branches_do_not_share_a_folder():
    from graphcoderag.ingestion.file_scanner import clone_dir
    urls = [("https://github.com/a/tool", "main"), ("https://github.com/b/tool", "main"),
            ("https://github.com/a/tool", "dev/x")]
    folders = {clone_dir(*u) for u in urls}
    assert len(folders) == 3
    assert len({f.parent for f in folders}) == 1
    assert clone_dir("https://github.com/a/tool.git", "main") == clone_dir(*urls[0])


# ── Vectors of unchanged code ──

TWO = "def a():\n    pass\n\ndef b():\n    pass\n"


@pytest.fixture
def embedded(monkeypatch):
    """Every text that is embedded, in order."""
    texts = []

    def record(new, **options):
        texts.extend(new)
        return fake_embed(new)
    monkeypatch.setattr(faiss_store, "embed_texts", record)
    return texts


def _index(name="t"):
    return faiss_store.FaissVectorStore(name)


def _vectors(store):
    return store.index.reconstruct_n(0, store.count())


def _old_format(store):
    """Rewrite the details file as it was before fingerprints and the checksum."""
    saved = json.loads(store.meta_path.read_text())
    store.meta_path.write_text(json.dumps({k: saved[k] for k in ("chunk_ids", "metadata")}))


def _crash_between_the_files(monkeypatch, store, chunks):
    real, calls = faiss_store.os.replace, []

    def replace(*paths):
        calls.append(paths)
        if len(calls) == 2:
            raise OSError("power cut")
        real(*paths)
    with monkeypatch.context() as patch:
        patch.setattr(faiss_store.os, "replace", replace)
        with pytest.raises(OSError, match="power cut"):
            store.replace(chunks)


def test_loading_again_embeds_only_new_text(embedded):
    chunks, _ = _parse(TWO)
    assert _index().replace(chunks) == (2, 0)
    embedded.clear()
    assert _index().replace(chunks) == (0, 2) and embedded == []

    # b changed, a only moved down: its vector stays, its line number is new
    changed, _ = _parse("\n\ndef a():\n    pass\n\ndef b():\n    return 1\n")
    assert _index().replace(changed) == (1, 1)
    assert len(embedded) == 1 and "return 1" in embedded[0]
    again, fresh = _index(), _index("fresh")
    fresh.replace(changed)
    assert again.chunk_ids == fresh.chunk_ids and again.metadata == fresh.metadata
    assert np.allclose(_vectors(again), _vectors(fresh))


def test_a_renamed_file_is_embedded_again(embedded):
    chunks, _ = _parse(TWO)
    _index().replace(chunks)
    for chunk in chunks:
        chunk.file_path = "other.py"
    assert _index().replace(chunks) == (2, 0)


def test_another_model_embeds_everything(embedded, monkeypatch):
    chunks, _ = _parse(TWO)
    _index().replace(chunks)
    monkeypatch.setattr(faiss_store, "SFR_EMBEDDING_MODEL", "other")
    assert _index().replace(chunks) == (2, 0)


def test_removed_code_is_dropped(embedded):
    chunks, _ = _parse(TWO)
    _index().replace(chunks)
    assert _index().replace(chunks[:1]) == (0, 1)
    assert _index().count() == 1 and list(_index().metadata) == [chunks[0].chunk_id]
    assert _index().replace([]) == (0, 0) and _index().count() == 0


def test_an_old_index_can_be_searched_and_is_embedded_once(embedded):
    chunks, _ = _parse(TWO)
    _index().replace(chunks)
    _old_format(_index())
    assert _index().search("q") and not _index().damaged
    assert _index().replace(chunks) == (2, 0)
    assert _index().replace(chunks) == (0, 2)


def test_adding_to_an_old_index_does_not_mix_up_vectors(embedded):
    chunks, _ = _parse(TWO)
    _index().replace(chunks[:1])
    _old_format(_index())
    _index().add_chunks(chunks[1:])
    assert _index().replace(chunks) == (1, 1)
    fresh = _index("fresh")
    fresh.replace(chunks)
    assert np.allclose(_vectors(_index()), _vectors(fresh))


def test_a_failed_embedding_keeps_the_saved_index(embedded, monkeypatch):
    chunks, _ = _parse(TWO)
    store = _index()
    store.replace(chunks)
    saved = store.index_path.read_bytes(), store.meta_path.read_bytes()

    def broken(*_, **__):
        raise RuntimeError("no memory")
    monkeypatch.setattr(faiss_store, "embed_texts", broken)
    with pytest.raises(RuntimeError):
        store.replace(_parse("def c():\n    pass\n")[0])
    assert (store.index_path.read_bytes(), store.meta_path.read_bytes()) == saved
    assert store.count() == 2 and store.search("q")


@pytest.mark.parametrize("old_format", [False, True])
def test_a_crash_between_the_two_files_is_noticed(embedded, monkeypatch, old_format):
    chunks, _ = _parse(TWO)
    _index().replace(chunks)
    if old_format:
        _old_format(_index())
    changed, _ = _parse("def a():\n    return 1\n\ndef b():\n    return 2\n")
    _crash_between_the_files(monkeypatch, _index(), changed)

    store = _index()
    assert store.damaged and store.count() == 0 and store.search("q") == []
    assert store.replace(changed) == (2, 0) and not store.damaged
    assert not _index().damaged and _index().count() == 2


@pytest.mark.parametrize("damage", ["cut off", "no vectors"])
def test_other_damaged_files_can_be_loaded_again(embedded, damage):
    chunks, _ = _parse(TWO)
    store = _index()
    store.replace(chunks)
    if damage == "cut off":
        store.meta_path.write_bytes(store.meta_path.read_bytes()[:50])
    else:
        store.index_path.unlink()
    assert _index().damaged and _index().search("q") == []
    assert _index().replace(chunks) == (2, 0) and not _index().damaged


def test_evaluation_embeds_changed_code_with_the_same_lines(embedded):
    from graphcoderag.evaluation.swebench_runner_v2 import _sync_store
    before, after = _parse(TWO)[0], _parse(TWO.replace("pass", "quit"))[0]
    assert [c.chunk_id for c in before] == [c.chunk_id for c in after]
    _sync_store("t", before)
    embedded.clear()
    _sync_store("t", after)
    assert len(embedded) == 2 and all("quit" in text for text in embedded)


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
    store.get_embedding_by_id = lambda cid: fake_embed(["q"])[0]
    hybrid.graph_retriever.expand_from_chunk_ids = lambda *a, **k: [
        neighbour(last["chunk_id"]), neighbour("from-another-repo")]

    graph = [r for r in hybrid.retrieve("q") if r.source == "graph"]
    assert [r.chunk_id for r in graph] == [last["chunk_id"]]
    assert graph[0].source_code and graph[0].start_line


def test_a_large_graph_result_is_scored_by_its_best_part(monkeypatch):
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever
    chunks, _ = _parse("def near():\n    pass\n\ndef big():\n" + "    pass\n" * 400)
    store = faiss_store.FaissVectorStore("t")
    store.add_chunks(chunks)
    ids = {c.display_name: c.chunk_id for c in chunks}
    parts = store.part_ids(ids["big"])
    assert parts == [c.chunk_id for c in chunks if c.is_child] and len(parts) > 1
    assert store.part_ids(ids["near"]) == []

    query = fake_embed(["q"])[0]
    vectors = {ids["near"]: query, **{part: -query for part in parts}, parts[1]: query * 0.6}
    store.get_embedding_by_id = vectors.get
    monkeypatch.setattr(embedding, "embed_texts", lambda *a, **k: pytest.fail("embedded a name"))
    hybrid = HybridRetriever(vector_store=store, graph_store=SimpleNamespace())
    seed = SimpleNamespace(chunk_id=ids["near"], file_path="app.py", score=1.0, source="")
    big = graph_retriever.GraphRetrievalResult(ids["big"], "big", "app.py", "function", "", 1, 0.5)
    found = {r.chunk_id: r.score for r in hybrid._merge_and_score([seed], [big], query="q")}
    # similarity 0.6 is scaled to 0.8; one hop away counts 0.5
    assert found[ids["big"]] == pytest.approx(0.75 * 0.8 + 0.25 * 0.5)


def test_search_uses_the_graph_beside_its_index():
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever
    chunks, links = _parse()
    for name in ("with", "without"):
        faiss_store.FaissVectorStore(name).add_chunks(chunks)
    folder = faiss_store.FaissVectorStore("with").index_dir
    with graph_store.GraphStore(folder, create=True) as graph:
        graph.replace(chunks, links, {})

    found = HybridRetriever(collection_name="with")
    ids = {c.display_name: c.chunk_id for c in chunks}
    near = found.graph_retriever.expand_from_chunk_ids([ids["Runner.run"]], hops=1, edge_types=["CALLS"])
    found.close()
    assert {n.name for n in near} == {"Runner.help", "shared"}
    assert HybridRetriever(collection_name="without").graph_retriever is None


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
    with _graph(wm) as graph:
        assert graph.find("only") and not graph.find("Runner")


def test_an_empty_repo_does_not_erase_the_loaded_graph(ingested, tmp_path):
    (tmp_path / "empty").mkdir()
    assert "No Python" in api._ingest_and_create_workspace(ingested[0], str(tmp_path / "empty"))
    with _graph(ingested[0]) as graph:
        assert graph.find("Runner")


def test_a_failed_ingest_leaves_no_older_graph(ingested, monkeypatch):
    wm, repo = ingested

    def broken(*_):
        raise RuntimeError("no memory")
    monkeypatch.setattr(faiss_store.FaissVectorStore, "replace", broken)
    assert "Unexpected error" in api._ingest_and_create_workspace(wm, str(repo))
    with pytest.raises(graph_store.GraphNotLoaded):
        _graph(wm)


def test_status_and_graph_view_use_the_active_repos_graph(ingested):
    assert api.get_stats()["graph"] is True
    inside = api.get_map("app.py")
    ids = {n["name"]: n["id"] for n in inside["nodes"]}
    assert {"source": ids["Runner.run"], "target": ids["Runner.help"], "kind": "CALLS", "n": 1} in inside["links"]
    _graph(ingested[0], create=True).clear()
    assert api.get_stats()["graph"] is False
    assert api.get_map()["graph"] is False


def test_a_damaged_graph_does_not_stop_search_or_loading(ingested):
    from graphcoderag.retrieval.hybrid_retriever import HybridRetriever
    wm, repo = ingested
    index = api._store(wm.get_active())
    (index.index_dir / "graph.sqlite").write_bytes(b"garbage" * 1000)
    assert api.get_stats()["graph"] is False
    assert HybridRetriever(collection_name=index.collection_name).retrieve("Runner")
    assert api._ingest_and_create_workspace(wm, str(repo)) is None
    assert api.get_stats()["graph"] is True


def test_a_damaged_index_asks_to_load_again(ingested, monkeypatch):
    from fastapi import HTTPException
    from graphcoderag.generation.generator import LLMGenerator
    wm, repo = ingested
    store = api._store(wm.get_active())
    store.index_path.write_bytes(store.index_path.read_bytes()[:-1] + b"x")
    monkeypatch.setattr(LLMGenerator, "generate", lambda *_: pytest.fail("answered without code"))
    assert "Load this repository again" in api._run_query("Runner", wm.get_active())["content"]
    with pytest.raises(HTTPException) as error:
        api.global_search(api.SearchRequest(query="Runner"))
    assert error.value.status_code == 409 and "Load this repository again" in error.value.detail
    assert api._ingest_and_create_workspace(wm, str(repo)) is None
    assert api.global_search(api.SearchRequest(query="Runner"))["results"]


def test_status_without_a_repo():
    assert api.get_stats()["graph"] is False and api.get_stats()["workspace"] is None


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
    assert [f["id"] for f in api.get_map()["nodes"]] == ["app.py"]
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
    env.write_text("OTHER=1\n")
    monkeypatch.setattr(api, "ENV_PATH", env)
    local = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))

    api.update_settings(api.SettingsUpdate(use_local_llm=True, local_llm_model="qwen2.5-coder:7b"), local)
    assert env.read_text().split() == ["OTHER=1", "USE_LOCAL_LLM=true", "LOCAL_LLM_MODEL=qwen2.5-coder:7b"]
    assert LLMGenerator().model == "qwen2.5-coder:7b"

    with pytest.raises(HTTPException):
        api.update_settings(api.SettingsUpdate(use_local_llm=True, local_llm_model="x\nOTHER=evil"), local)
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

