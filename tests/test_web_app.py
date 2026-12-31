"""What the web page needs from the server. Offline: no model, no download."""
import subprocess

import pytest
from fastapi.testclient import TestClient

import run_ingestion
from graphcoderag.app import api
from graphcoderag.evaluation.git_versions import git
from graphcoderag.ingestion import file_scanner
from graphcoderag.ingestion.history import past_changes
from graphcoderag.retrieval.mix_retriever import LABELS
from graphcoderag.storage import faiss_store
from graphcoderag.storage.graph_store import GraphStore


@pytest.fixture
def loaded(sandbox, tmp_path):
    repo = tmp_path / "shop"
    (repo / "pkg").mkdir(parents=True)
    (repo / "pkg" / "cart.py").write_text("def total():\n    return 1\n", encoding="utf-8")
    (repo / "pkg" / "till.py").write_text(
        "from pkg.cart import total\n\nclass Till:\n    def pay(self):\n        return total()\n", encoding="utf-8")
    wm = api._get_wm()
    assert api._ingest_and_create_workspace(wm, str(repo)) is None
    return wm


def test_the_map_shows_files_then_what_is_inside_one(loaded):
    repo = api.get_map()
    assert {n["id"] for n in repo["nodes"]} == {"pkg/cart.py", "pkg/till.py"}
    assert {"source": "pkg/till.py", "target": "pkg/cart.py", "kind": "CALLS", "n": 1} in repo["links"]
    inside = api.get_map("pkg/till.py")
    assert {"Till", "Till.pay"} <= {n.get("name") for n in inside["nodes"]}


def test_the_map_is_cut_to_the_most_linked_and_says_so(loaded, monkeypatch):
    monkeypatch.setattr(api, "MAP_NODES", 1)
    assert (len(api.get_map()["nodes"]), api.get_map()["total"], api.get_map()["links"]) == (1, 2, [])


def test_a_repo_without_a_graph_still_shows_its_files(loaded):
    with GraphStore(api._store(loaded.get_active()).index_dir, create=True) as graph:
        graph.clear()
    old = api.get_map()
    assert old["graph"] is False and old["links"] == []
    assert {n["id"] for n in old["nodes"]} == {"pkg/cart.py", "pkg/till.py"}
    with pytest.raises(api.HTTPException):
        api.get_map("pkg/till.py")


def test_a_known_bug_report_names_the_fixed_files_whatever_its_line_endings(loaded, monkeypatch):
    monkeypatch.setattr(api, "_swebench_items", lambda: [
        {"problem_statement": "Wrong total\r\n\r\nIt is always 1", "relevant_files": ["pkg/cart.py"]}])
    monkeypatch.setattr(api, "_run_query", lambda *a, **k: {"role": "assistant", "content": "x", "trace": {}})
    ask = lambda text: api.chat(api.ChatRequest(message=text))["response"]
    assert ask("Wrong total\n\nIt is always 1")["fixed_files"] == ["pkg/cart.py"]
    assert "fixed_files" not in ask("Something else")


def test_the_results_page_shows_the_numbers_of_the_readme():
    results = api.get_evaluation()
    search, newer = results["search"], results["newer"]
    assert [search[k] for k in ("questions", "plain", "code", "graph")] == [148, 79, 100, 103]
    assert (search["better"], search["worse"], round(search["p"], 3)) == (7, 4, 0.549)
    assert len(search["projects"]) == 10
    for method in ("questions", "plain", "graph"):
        assert sum(p[method] for p in search["projects"]) == search[method]
    assert [newer[k] for k in ("questions", "graph", "new")] == [64, 44, 52]
    assert (newer["better"], newer["worse"], round(newer["p"], 3)) == (10, 2, 0.039)
    rest = newer["without_modin"]
    assert (rest["better"], rest["worse"], round(rest["p"], 3)) == (5, 2, 0.453)


def test_the_results_page_works_without_result_files(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "RESULTS_DIR", tmp_path)
    assert api.get_evaluation() == {"search": None, "newer": None}


def test_browsers_ask_for_newer_page_files():
    """An old style file with a new map script paints the whole map black."""
    page = TestClient(api.app)
    for path in ("/", "/static/styles/graph.css"):
        assert page.get(path).headers["cache-control"] == "no-cache"


def _load(folder, files):
    """Load a repo with these files through the website's own code."""
    folder.mkdir(exist_ok=True)
    for name, code in files.items():
        (folder / name).write_text(code, encoding="utf-8")
    return api._ingest_and_create_workspace(api._get_wm(), str(folder))


@pytest.fixture
def model(monkeypatch):
    """An answer model that only counts the pieces of code it gets."""
    from graphcoderag.generation.generator import LLMGenerator
    monkeypatch.setattr(LLMGenerator, "__init__", lambda self: None)
    monkeypatch.setattr(LLMGenerator, "generate", lambda self, question, results: f"{len(results)} pieces")
    return LLMGenerator


def test_an_answer_shows_every_piece_it_is_based_on_and_how_sure_the_search_is(sandbox, tmp_path, model):
    assert _load(tmp_path / "big", {f"m{i}.py": f"def job{i}():\n    return {i}\n" for i in range(12)}) is None
    answer = api._run_query("what does job3 do?", api._get_wm().get_active())
    assert (answer["content"], len(answer["trace"]["sources"])) == ("10 pieces", 10)
    assert {s["source"] for s in answer["trace"]["sources"]} == {"mix"}
    assert answer["trace"]["label"] in LABELS.values()


def test_a_small_project_gets_no_label(loaded, model):
    assert api._run_query("total", loaded.get_active())["trace"]["label"] == ""


def test_an_older_load_without_a_word_index_asks_to_load_again(loaded, model):
    (api._store(loaded.get_active()).index_dir / "clues.sqlite").unlink()
    answer = api._run_query("total", loaded.get_active())
    assert answer["content"].startswith("Error: ") and "Load it again" in answer["content"] and answer["load_again"]


def test_a_repo_can_be_loaded_again_while_an_answer_is_written(loaded, model, tmp_path, monkeypatch):
    monkeypatch.setattr(model, "generate", lambda *_: str(_load(tmp_path / "shop", {})))
    assert api._run_query("total", loaded.get_active())["content"] == "None"


def test_two_loads_of_one_repo_do_not_mix(loaded, tmp_path):
    from run_ingestion import _only_load
    with _only_load(api._store(loaded.get_active()).index_dir):
        assert "being loaded right now" in _load(tmp_path / "shop", {})


def test_a_failed_load_leaves_no_older_word_index(loaded, tmp_path, monkeypatch):
    clues = api._store(loaded.get_active()).index_dir / "clues.sqlite"
    assert clues.exists()

    def broken(*_):
        raise RuntimeError("no memory")
    monkeypatch.setattr(faiss_store.FaissVectorStore, "replace", broken)
    assert "Unexpected error" in _load(tmp_path / "shop", {})
    assert not clues.exists()


def test_the_page_can_say_why_past_changes_are_not_used(loaded):
    assert api.get_stats()["stats"]["past_note"].startswith("Search will not use past changes: ")


def test_what_a_change_to_a_file_can_reach(sandbox, tmp_path):
    assert _load(tmp_path / "chain", {
        "a.py": "def one():\n    return 1\n",
        "b.py": "from a import one\n\ndef two():\n    return one()\n",
        "c.py": "from b import two\n\ndef three():\n    return two()\n",
        "d.py": "def alone():\n    return 4\n"}) is None
    assert api.get_impact("a.py") == {"files": [{"id": "b.py", "steps": 1}, {"id": "c.py", "steps": 2}]}
    assert api.get_impact("c.py") == {"files": []}
    with GraphStore(api._store(api._get_wm().get_active()).index_dir, create=True) as graph:
        graph.clear()
    with pytest.raises(api.HTTPException) as error:
        api.get_impact("a.py")
    assert error.value.status_code == 409


def test_the_page_shows_the_setup_command_of_the_readme():
    readme = (api.PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    command = next(line for line in readme.splitlines() if line.startswith("claude mcp add"))
    assert command in (api.STATIC_DIR / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("clone", [lambda url: api._clone(url, ""), lambda url: run_ingestion.clone_repo(url)],
                         ids=["website", "command line"])
def test_a_repo_from_an_address_comes_with_its_past_changes(sandbox, tmp_path, monkeypatch, clone):
    source = tmp_path / "source"
    git(tmp_path, "init", "-q", "-b", "main", "source")
    git(source, "config", "uploadpack.allowFilter", "true")
    lines = [f"commit refs/heads/main\ncommitter A <a@example.com> {1700000000 + n} +0000\ndata 6\nfix {n:02}\n"
             f"M 100644 inline app.py\ndata 7\nx = {n:02}\n\n" for n in range(25)]
    subprocess.run(["git", "-C", str(source), "fast-import", "--quiet"], input="".join(lines).encode(), check=True)
    for module in (file_scanner, run_ingestion):
        monkeypatch.setattr(module, "REPOS_DIR", tmp_path / "repos")
    clone(source.as_uri())
    copy, = {path.parent for path in (tmp_path / "repos").rglob(".git")}
    assert (copy / "app.py").read_text() == "x = 24\n"
    commits, note = past_changes(copy)
    assert (len(commits), note) == (25, "")
    # Without the old contents of the files
    assert "\n?" in git(copy, "rev-list", "--objects", "--all", "--missing=print")


def test_a_model_that_is_not_installed_is_named(monkeypatch):
    import requests
    from graphcoderag.generation.generator import LLMGenerator
    missing = requests.Response()
    missing.status_code = 404
    monkeypatch.setattr(requests, "post", lambda *_, **__: missing)
    answer = LLMGenerator(use_local=True, model="some-model:7b").generate_raw("question")
    assert answer.startswith("[LLM Error]") and "some-model:7b is not installed in Ollama" in answer
